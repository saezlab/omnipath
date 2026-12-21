#!/usr/bin/env python
# -*- coding: utf-8 -*-

#
#  This file is part of the `omnipath_resources` Python module
#
#  Copyright 2014-2023
#  EMBL, EMBL-EBI, Uniklinik RWTH Aachen, Heidelberg University
#
#  Authors: see the file `README.rst`
#  Contact: Dénes Türei (turei.denes@gmail.com)
#
#  Distributed under the GPLv3 License.
#  See accompanying file LICENSE.txt or copy at
#      https://www.gnu.org/licenses/gpl-3.0.html
#
#  Website: https://docs.omnipathdb.org/resources/
#

from future.utils import iteritems
from past.builtins import xrange, range

import re
import csv
import collections
import itertools

import importlib as _importlib

import omnipath_resources.share.curl as curl
import omnipath_resources.resources.urls as urls
import omnipath_resources.share.common as common
import omnipath_resources.share.session as session


class _LazyModule:
    """Defer a heavy import until first attribute access.

    Importing `omnipath_resources.utils.mapping` / `inputs.uniprot_db` at
    module load pulls in `omnipath_resources.utils.taxonomy`, which runs
    fragile live downloads at import time. The metabolite-interaction
    functions below need none of these; the legacy annotation/complex
    functions trigger the real import on first use.
    """

    def __init__(self, name):
        self.__dict__['_name'] = name
        self.__dict__['_module'] = None

    def __getattr__(self, attr):
        if self.__dict__['_module'] is None:
            self.__dict__['_module'] = _importlib.import_module(self.__dict__['_name'])
        return getattr(self.__dict__['_module'], attr)


mapping = _LazyModule('omnipath_resources.utils.mapping')
intera = _LazyModule('omnipath_resources.internals.intera')
uniprot_db = _LazyModule('omnipath_resources.inputs.uniprot_db')

_logger = session.Logger(name = 'cellphonedb_input')
_log = _logger._log

CellPhoneDBAnnotation = collections.namedtuple(
    'CellPhoneDBAnnotation',
    (
        'receptor',
        'receptor_class',
        'peripheral',
        'secreted',
        'secreted_class',
        'transmembrane',
        'integrin',
    )
)


def cellphonedb_ligands_receptors():
    """
    Retrieves the set of ligands and receptors from CellPhoneDB.
    Returns tuple of sets.
    """

    receptors = set()
    ligands   = set()

    proteins = cellphonedb_protein_annotations()
    complexes = cellphonedb_complex_annotations()

    for _id, annot in itertools.chain(
        iteritems(proteins),
        iteritems(complexes)
    ):
        if annot.receptor:
            receptors.add(_id)

        if annot.secreted or (
            not annot.receptor and (
                annot.transmembrane or
                annot.peripheral
            )
        ):
            ligands.add(_id)

    return ligands, receptors


def _cellphonedb_annotations(url, name_method):

    replacements = {
        '_add': '',
        ' | ': ',',
        ' ': '_',
    }

    def get_bool(rec, attr):

        return attr in rec and rec[attr].upper() == 'TRUE'

    def get_desc(rec, attr):

        desc = '%s_desc' % attr

        value = (
            ''
                if (
                    attr in rec and rec[attr].upper() == 'FALSE' or
                    attr not in rec and not rec[desc]
                ) else
            rec[desc]
                if rec[desc] else
            attr
        )

        for pattern, repl in iteritems(replacements):

            value = value.replace(pattern, repl)

        value = value.lower().split(',') if value else None

        return tuple(sorted(common.to_set(value)))

    record = CellPhoneDBAnnotation

    annot = {}

    c = curl.Curl(url, large = True, silent = False)
    tab = list(csv.DictReader(c.result))

    for rec in tab:

        names = name_method(rec)

        if isinstance(names, (str, intera.Complex)):

            names = (names,)

        for name in names:

            annot[name] = record(
                receptor = get_bool(rec, 'receptor'),
                receptor_class = get_desc(rec, 'receptor'),
                peripheral = get_bool(rec, 'peripheral'),
                secreted = get_bool(rec, 'secreted'),
                secreted_class = get_desc(rec, 'secreted'),
                transmembrane = get_bool(rec, 'transmembrane'),
                integrin = get_bool(rec, 'integrin'),
            )

    return annot


def cellphonedb_protein_annotations(add_complex_annotations = False):
    """
    :arg bool add_complex_annotations:
        Deprecated because results wrong annotations.
        Copy the annotations of complexes to each of their member proteins.
    """

    def name_method(rec):
        uniprot = rec['uniprot']
        uniprot = _cellphonedb_hla(uniprot)
        uniprot = mapping.map_names(uniprot, 'uniprot', 'uniprot')

        return uniprot

    protein_annotations = _cellphonedb_annotations(
        url = urls.urls['cellphonedb_git']['proteins'],
        name_method = name_method,
    )

    return protein_annotations


def _cellphonedb_hla(uniprot):
    """
    Returns *set*.
    """

    uniprots = None

    # for HLA genes in the uniprot column we have "HLA..." gene symbols
    # but not always in the standard format (with dash)
    if uniprot.startswith('HLA') and '-' not in uniprot:
        genesymbol = 'HLA-%s' % uniprot[3:]
        uniprots = mapping.map_name(genesymbol, 'genesymbol', 'uniprot')

    return uniprots or {uniprot}


def cellphonedb_complex_annotations():

    def get_uniprots(rec):

        return tuple(
            uniprot
            for uniprot in
            (rec['uniprot_%u' % i] for i in xrange(1, 5))
            if uniprot
        )

    def get_stoichiometry(rec):

        if not rec['stoichiometry']:
            return get_uniprots(rec)

        return tuple(
            mapping.map_name0(genesymbol, 'genesymbol', 'uniprot')
            for genesymbol in rec['stoichiometry'].split(';')
        )

    def name_method(rec):
        comp = get_stoichiometry(rec)

        cplex = intera.Complex(
            name = rec['complex_name'],
            components = comp,
            sources = 'CellPhoneDB',
            ids = rec['complex_name'],
        )

        return cplex

    return _cellphonedb_annotations(
        url = urls.urls['cellphonedb_git']['complexes'],
        name_method = name_method,
    )


def _cellphonedb_get_entity(name, complexes):

    if name in complexes:
        return (complexes[name],)

    if '_by' in name:
        _log(f'Ignoring entity: `{name}`.')
        return ()

    if ':' in name:
        name = name.split(':')[1]

    if '_' in name:
        name = mapping.map_name0(name, 'name-entry', 'name')

    if not uniprot_db.is_uniprot(name):
        uniprot = mapping.map_name0(name, 'genesymbol', 'uniprot')
        name = uniprot or name

    name = _cellphonedb_hla(name)

    return (name,) if isinstance(name, str) else name


def cellphonedb_interactions():
    """
    Interactions between ligands and receptors from CellPhoneDB.

    Yields:
        Named tuples representing interactions.
    """

    def get_type(entity):

        return (
            'ligand'
                if entity in ligands else
            'receptor'
                if entity in receptors else
            'unknown'
        )

    def get_bool(rec, attr):

        return attr in rec and rec[attr].upper() == 'TRUE'

    CellphonedbInteraction = collections.namedtuple(
        'CellphonedbInteraction',
        [
            'id_a',
            'id_b',
            'sources',
            'references',
            'interaction_type',
            'type_a',
            'type_b',
            'is_ppi',
        ]
    )

    repmid = re.compile(r'PMID: ([0-9]+)')
    recomma = re.compile(r'[,;]')

    ligands, receptors = cellphonedb_ligands_receptors()
    complexes = dict(
        (
            _id,
            cplex
        )
        for cplex in cellphonedb_complexes().values()
        for _id in cplex.ids['CellPhoneDB']
    )

    url = urls.urls['cellphonedb_git']['interactions']
    c = curl.Curl(url, silent = False, large = True)
    reader = csv.DictReader(c.result)

    for rec in reader:

        _partner_a = _cellphonedb_get_entity(
            rec['partner_a'],
            complexes = complexes,
        )
        _partner_b = _cellphonedb_get_entity(
            rec['partner_b'],
            complexes = complexes,
        )
        _is_ppi = get_bool(rec, 'is_ppi')

        for partner_a, partner_b in itertools.product(_partner_a, _partner_b):

            type_a = get_type(partner_a)
            type_b = get_type(partner_b)
            rev = type_b == 'ligand' and type_a == 'receptor'
            _type_a = type_b if rev else type_a
            _type_b = type_a if rev else type_b

            sources = (
                'CellPhoneDB'
                    if rec['annotation_strategy'] == 'curated' else
                '%s;CellPhoneDB' % (
                    ';'.join(
                        recomma.split(
                            rec['annotation_strategy'].replace(
                                'guidetopharmacology.org',
                                'Guide2Pharma'
                            )
                        )
                    )
                )
            )
            refs   = ';'.join(repmid.findall(rec['source']))

            yield (
                CellphonedbInteraction(
                    id_a = partner_b if rev else partner_a,
                    id_b = partner_a if rev else partner_b,
                    sources = sources,
                    references = refs,
                    interaction_type = '%s-%s' % (_type_a, _type_b),
                    type_a = _type_a,
                    type_b = _type_b,
                    is_ppi = _is_ppi,
                )
            )


def cellphonedb_complexes():

    annot = cellphonedb_complex_annotations()

    complexes = {}

    for cplex in annot.keys():
        key = cplex.__str__()

        if key in annot:
            cplex.add_attr('CellPhoneDB', annot[key])

        complexes[key] = cplex

    return complexes


# ---------------------------------------------------------------------------
# Non-peptidic (metabolite) ligand interactions
#
# The curated ventolab/cellphonedb-data distribution encodes metabolite
# ligands as synthetic "systems" in `partner_a`, e.g.
# `Adenosine_byNT5E_and_SLC29A1`: the metabolite (`Adenosine`) and the
# producing-cell machinery (`NT5E`, `SLC29A1`). Lightweight port of the
# metabolite half of `omnipath_resources.inputs_v2.cellphonedb` -- no
# biolink/omnipath_core schema machinery. Receptor vs. transporter is taken
# from CellPhoneDB's own `protein_input.csv` curation.
# ---------------------------------------------------------------------------

_CPDB_SYNTHETIC_RE = re.compile(r'^(.+?)_by([A-Za-z0-9_]+)$')
_CPDB_CHEBI_RE = re.compile(r'^CHEBI:\d+$')
_CPDB_UNIPROT_RE = re.compile(
    r'^(?:[OPQ][0-9][A-Z0-9]{3}[0-9]|'
    r'[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2})(?:-\d+)?(?:-PRO_\d+)?$'
)
# ChEBI terms of metabolite systems whose `secreted_desc` carries no term,
# resolved by name/synonym in ChEBI (ported from inputs_v2.cellphonedb).
_CPDB_METABOLITE_CHEBI = {
    '5-HT': 'CHEBI:28790',
    'Acetylcholine': 'CHEBI:15355',
    'Adenosine': 'CHEBI:16335',
    'Adrenaline': 'CHEBI:28918',
    'b-PEA': 'CHEBI:18397',
    'DHEAsulfate': 'CHEBI:16814',
    'Dehydroepiandrosterone': 'CHEBI:28689',
    'Desmosterol': 'CHEBI:17737',
    'Desoxycorticosterone': 'CHEBI:16973',
    'Dihydrotestosterone': 'CHEBI:16330',
    'Dopamine': 'CHEBI:18243',
    'GABA': 'CHEBI:16865',
    'Glutamate': 'CHEBI:16015',
    'Glycine': 'CHEBI:15428',
    'LTC4': 'CHEBI:16978',
    'LTD4': 'CHEBI:28666',
    'Noradrenaline': 'CHEBI:18357',
    'PGD2': 'CHEBI:15555',
    'Testosterone': 'CHEBI:17347',
}
# Systems of two metabolites, with no single ChEBI term.
_CPDB_MIXED_METABOLITES = {'AldosteroneCorticosterone', 'SerotoninDopamin'}

CellPhoneDBMetaboliteInteraction = collections.namedtuple(
    'CellPhoneDBMetaboliteInteraction',
    (
        'metabolite_name',
        'metabolite_chebi',
        'protein',
        'protein_type',
        'machinery',
    )
)


def _cpdb_synthetic_metabolite_name(value):
    """The metabolite name of a synthetic system, e.g. `Adenosine`."""

    m = _CPDB_SYNTHETIC_RE.match(value or '')

    return m.group(1) if m else None


def cellphonedb_metabolite_chebi(name, secreted_desc = ''):
    """The ChEBI term of a metabolite system, if it has a single one."""

    metabolite = _cpdb_synthetic_metabolite_name(name)

    if not metabolite or metabolite in _CPDB_MIXED_METABOLITES:

        return None

    terms = [
        t for t in re.split(r'[;,\s]+', secreted_desc or '')
        if _CPDB_CHEBI_RE.match(t)
    ]

    if terms:

        return terms[0] if len(terms) == 1 else None

    return _CPDB_METABOLITE_CHEBI.get(metabolite)


def _cpdb_read_data_csv(key):
    """Read one ventolab cellphonedb-data CSV as a list of dicts."""

    c = curl.Curl(urls.urls['cellphonedb_data'][key], large = True, silent = False)

    return list(csv.DictReader(c.result)) if c.result is not None else []


def _cpdb_complex_map(complex_rows):
    """`{complex_name: [uniprot, ...]}`, excluding synthetic systems."""

    result = {}

    for row in complex_rows:

        name = row.get('complex_name') or ''

        if not name or '_by' in name:

            continue

        members = [
            row[f'uniprot_{i}'] for i in range(1, 6) if row.get(f'uniprot_{i}')
        ]

        if members:

            result[name] = members

    return result


def _cpdb_protein_type_map(protein_rows):
    """`{uniprot: 'receptor'|'transporter'}` from CellPhoneDB's own curation."""

    result = {}

    for row in protein_rows:

        uniprot = row.get('uniprot') or ''

        if not uniprot:

            continue

        if row.get('receptor') == 'TRUE':

            result[uniprot] = 'receptor'

        elif 'Transporter' in (row.get('tags') or ''):

            result[uniprot] = 'transporter'

    return result


def cellphonedb_metabolite_interactions(organism = 9606):
    """
    Metabolite (non-peptidic) ligand interactions from CellPhoneDB.

    Metabolite ligands are encoded as synthetic `partner_a` systems
    (`Adenosine_byNT5E_and_SLC29A1`); `partner_b` is the receiving-cell
    protein or complex (expanded to its UniProt members). Receptor vs.
    transporter comes from CellPhoneDB's own `protein_input.csv`.

    Args
        organism (int): NCBI taxonomy ID. CellPhoneDB is human-curated
            only; any organism other than 9606 yields nothing.

    Returns
        (list): A list of `CellPhoneDBMetaboliteInteraction` named tuples.
            Metabolites carry a name and, where resolvable, a ChEBI id;
            proteins are UniProt accessions with a `protein_type` of
            `receptor`, `transporter` or `other`.
    """

    if organism != 9606:

        _log('CellPhoneDB: metabolite interactions are human (9606) only.')

        return []

    interaction_rows = _cpdb_read_data_csv('interactions')
    complex_rows = _cpdb_read_data_csv('complexes')
    protein_rows = _cpdb_read_data_csv('proteins')

    complex_map = _cpdb_complex_map(complex_rows)
    protein_types = _cpdb_protein_type_map(protein_rows)
    chebi_map = {
        (row.get('complex_name') or ''):
            cellphonedb_metabolite_chebi(
                row.get('complex_name') or '', row.get('secreted_desc') or '',
            )
        for row in complex_rows
    }

    result = []

    for row in interaction_rows:

        if row.get('is_ppi') != 'False':

            continue

        partner_a = row.get('partner_a') or ''
        metabolite = _cpdb_synthetic_metabolite_name(partner_a)

        if not metabolite:

            continue

        chebi = chebi_map.get(partner_a) or cellphonedb_metabolite_chebi(partner_a)

        partner_b = row.get('partner_b') or ''

        if partner_b in complex_map:

            targets = complex_map[partner_b]

        elif _CPDB_UNIPROT_RE.match(partner_b):

            targets = [partner_b]

        else:

            continue

        machinery = tuple(_CPDB_SYNTHETIC_RE.match(partner_a).group(2).split('_and_'))

        for target in targets:

            result.append(
                CellPhoneDBMetaboliteInteraction(
                    metabolite_name = metabolite,
                    metabolite_chebi = chebi,
                    protein = target,
                    protein_type = protein_types.get(target, 'other'),
                    machinery = machinery,
                )
            )

    return result
