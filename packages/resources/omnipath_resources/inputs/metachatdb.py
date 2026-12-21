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
MetaChatDB metabolite-sensor interactions (human and mouse).

MetaChatDB is the literature-supported metabolite-sensor table of MetaChat.
A sensor is a receptor, a nuclear receptor or a transporter of the
metabolite. The files also carry the pairs MetaChat imported from MEBOCOST,
MRClinksDB and MetalinksDB; only the pairs MetaChatDB itself reports are
imported here, the others come from those resources' own modules.

Lightweight counterpart of
:mod:`omnipath_resources.inputs_v2.metachatdb` for the COSMOS PKN builder:
no biolink/omnipath_core schema machinery, just the metabolite (HMDB) and
sensor (gene symbol) ids plus the sensor type and evidence.
"""

from __future__ import annotations

__all__ = ['metachatdb_interactions', 'MetaChatDBInteraction']

import re
import csv
import collections

import omnipath_resources.share.curl as curl
import omnipath_resources.resources.urls as urls
import omnipath_resources.share.session as session

_log = session.Logger(name = 'metachatdb_input')._log

ORGANISMS = {9606: 'human', 10090: 'mouse'}
OWN_SOURCE = 'MetaChatDB'
TRANSPORTER = 'transporter'
# The values of `Sensor.Type`, one or two of them comma-separated.
SENSOR_TYPES = {'receptor', 'nuclear receptor', TRANSPORTER}
_PMID_RE = re.compile(r'(?:PMID:?\s*)?(\d+)$', re.IGNORECASE)

MetaChatDBInteraction = collections.namedtuple(
    'MetaChatDBInteraction',
    (
        'metabolite_hmdb',
        'metabolite_name',
        'gene_symbol',
        'sensor_type',
        'is_transporter',
        'pubmeds',
        'sources',
    )
)


def _values(value, delimiter):
    """Items of a delimited cell; the source writes an empty list as NA."""

    items = (item.strip() for item in str(value or '').split(delimiter))

    return [item for item in items if item and item != 'NA']


def _evidence(row):
    """`Evidences`: PubMed IDs and named source databases (Recon2)."""

    pubmeds = []
    sources = []

    for item in _values(row.get('Evidences'), ';'):

        m = _PMID_RE.fullmatch(item)

        if m:

            pubmeds.append(m.group(1))

        elif not item.startswith(('http://', 'https://')):

            sources.append(item)

    return tuple(pubmeds), tuple(sources)


def _supporting_sources(row):
    """The other databases `Sources` names, then those `Evidences` names."""

    sources = [s for s in _values(row.get('Sources'), ';') if s != OWN_SOURCE]
    _, evidence_sources = _evidence(row)

    return tuple(sources + [s for s in evidence_sources if s not in sources])


def metachatdb_interactions(organism = 9606):
    """
    Metabolite-sensor interactions MetaChatDB itself reports.

    `Sensor.Type` names one or two types per sensor (CD36 is a receptor and
    a transporter of fatty acids); each is yielded as a record of its own.

    Args
        organism (int): NCBI taxonomy ID. Only human (9606) and mouse
            (10090) are available.

    Returns
        (list): A list of `MetaChatDBInteraction` named tuples. Metabolites
            are identified by HMDB accessions, sensors by gene symbols. The
            `is_transporter` flag tells a transporter from a receptor.
    """

    if organism not in ORGANISMS:

        _log(
            'MetaChatDB: only human (9606) and mouse (10090) are available, '
            'not `%s`.' % str(organism)
        )

        return []

    url = urls.urls['metachatdb']['tsv'] % ORGANISMS[organism]
    c = curl.Curl(url, large = True, silent = False)

    if c.result is None:

        _log('MetaChatDB: failed to download the metabolite-sensor table.')

        return []

    result = []

    for row in csv.DictReader(c.result, delimiter = '\t'):

        if OWN_SOURCE not in _values(row.get('Sources'), ';'):

            continue

        hmdb = (row.get('HMDB.ID') or '').strip()
        gene_symbol = (row.get('Sensor.Gene') or '').strip()

        if not hmdb or hmdb == 'NA' or not gene_symbol:

            continue

        pubmeds, _ = _evidence(row)
        sources = _supporting_sources(row)

        for sensor_type in _values(row.get('Sensor.Type'), ','):

            if sensor_type not in SENSOR_TYPES:

                _log('MetaChatDB: unknown sensor type `%s`.' % sensor_type)

                continue

            result.append(
                MetaChatDBInteraction(
                    metabolite_hmdb = hmdb,
                    metabolite_name = (row.get('Metabolite.Name') or '').strip(),
                    gene_symbol = gene_symbol,
                    sensor_type = sensor_type,
                    is_transporter = sensor_type == TRANSPORTER,
                    pubmeds = pubmeds,
                    sources = sources,
                )
            )

    return result
