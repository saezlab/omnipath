#!/usr/bin/env python
# -*- coding: utf-8 -*-

#
#  This file is part of the `omnipath_resources` Python module
#
#  Copyright 2014-2024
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

"""
MEBOCOST metabolite-sensor interactions (human and mouse).

MEBOCOST DB is a curated resource of metabolite-sensor interactions
collected through computational text-mining and manual curation from PubMed
abstracts and databases like HMDB, Recon2, and GPCRdb. A sensor is either a
transporter or a receptor of the metabolite, distinguished by the
``Annotation`` column.

Lightweight counterpart of
:mod:`omnipath_resources.inputs_v2.mebocost` for the COSMOS PKN builder:
no biolink/omnipath_core schema machinery, just the metabolite (HMDB) and
sensor (gene symbol) ids plus the transporter/receptor flag and evidence.
"""

from __future__ import annotations

__all__ = ['mebocost_interactions', 'MebocostInteraction']

import re
import csv
import collections

import omnipath_resources.share.curl as curl
import omnipath_resources.resources.urls as urls
import omnipath_resources.share.session as session

_log = session.Logger(name = 'mebocost_input')._log

ORGANISMS = {9606: 'human', 10090: 'mouse'}
EVIDENCE_SOURCES = {
    'hmdb': 'HMDB', 'recon2': 'Recon2', 'cellinker': 'Cellinker',
    'cellphonedb': 'CellPhoneDB', 'cellchat': 'CellChat',
}
_HMDB_RE = re.compile(r'(HMDB\d+)')

MebocostInteraction = collections.namedtuple(
    'MebocostInteraction',
    (
        'metabolite_hmdb',
        'metabolite_name',
        'gene_symbol',
        'protein_name',
        'is_transporter',
        'annotation',
        'pubmeds',
        'sources',
    )
)


def _hmdb(value):

    m = _HMDB_RE.search(str(value or ''))

    return m.group(1) if m else None


def _is_transporter(row):

    annotation = str(row.get('Annotation') or '')

    return 'transporter' in {v.strip().lower() for v in annotation.split(';')}


def _evidence(row):
    """PubMed IDs and named source databases from the Evidence column."""

    pubmeds = []
    sources = []

    for item in re.split(r'[;,]\s*', str(row.get('Evidence') or '')):

        item = item.strip()

        if not item:

            continue

        if item.isdigit():

            pubmeds.append(item)

        elif item.lower() in EVIDENCE_SOURCES:

            sources.append(EVIDENCE_SOURCES[item.lower()])

    return tuple(pubmeds), tuple(sources)


def mebocost_interactions(organism = 9606):
    """
    Metabolite-sensor interactions from MEBOCOST DB.

    Args
        organism (int): NCBI taxonomy ID. Only human (9606) and mouse
            (10090) are available.

    Returns
        (list): A list of `MebocostInteraction` named tuples. Metabolites
            are identified by HMDB accessions, sensors by gene symbols. The
            `is_transporter` flag tells a transporter from a receptor.
    """

    if organism not in ORGANISMS:

        _log(
            'MEBOCOST: only human (9606) and mouse (10090) are available, '
            'not `%s`.' % str(organism)
        )

        return []

    url = urls.urls['mebocost'][ORGANISMS[organism]]
    c = curl.Curl(url, large = True, silent = False)

    if c.result is None:

        _log('MEBOCOST: failed to download the metabolite-sensor table.')

        return []

    result = []

    for row in csv.DictReader(c.result, delimiter = '\t'):

        hmdb = _hmdb(row.get('HMDB_ID'))
        gene_symbol = (row.get('Gene_name') or '').strip()

        if not hmdb or not gene_symbol:

            continue

        pubmeds, sources = _evidence(row)

        result.append(
            MebocostInteraction(
                metabolite_hmdb = hmdb,
                metabolite_name = (row.get('standard_metName') or '').strip(),
                gene_symbol = gene_symbol,
                protein_name = (row.get('Protein_name') or '').strip(),
                is_transporter = _is_transporter(row),
                annotation = (row.get('Annotation') or '').strip(),
                pubmeds = pubmeds,
                sources = sources,
            )
        )

    return result
