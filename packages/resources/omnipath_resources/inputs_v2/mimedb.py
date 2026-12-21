"""
Configuration and download of MiMeDB (Microbiome Metabolome Database).

MiMeDB sent us this database as a private MariaDB dump, which has no public
URL at MiMeDB. The date in the file name pins its version. The raw parsers are
in ``parsers/mimedb.py``; this module has no ``Dataset`` yet, so builds do not
include MiMeDB.

Licence: CC BY-NC 4.0. MiMeDB states: "All data and metadata in the MiMeDB are
released under the Creative Commons (CC) 4.0 License Suite according to the
Attribution (BY) and Non-commercial (NC) licensing conditions."
"""

from __future__ import annotations

import os

from typing import Any

from omnipath_core.resource_metadata import Content, KnowledgeOrigin, Topic

from omnipath_resources.inputs_v2.base import Download, ResourceConfig
from omnipath_resources.inputs_v2.parsers.mimedb import DUMP_ENV
from omnipath_resources.internals.cv_terms import (
    LicenseCV,
    ResourceCv,
    UpdateCategoryCV,
)


config = ResourceConfig(
    id = ResourceCv.MIMEDB,
    name = 'MiMeDB',
    full = 'Microbiome Metabolome Database',
    short = 'MiMeDB',
    url = 'https://mimedb.org/',
    license = LicenseCV.CC_BY_NC_4_0,
    update_category = UpdateCategoryCV.IRREGULAR,
    pubmed = '41273085',
    topics = (Topic.METABOLISM,),
    content = (
        Content.MICROBE_METABOLITE,
        Content.BIOCHEMICAL_REACTIONS,
    ),
    knowledge_origin = (
        KnowledgeOrigin.LITERATURE_CURATED,
        KnowledgeOrigin.EXPERIMENTAL,
        KnowledgeOrigin.COMPUTATIONALLY_PREDICTED,
    ),
    summary = (
        'Microbe-metabolite links and microbial biochemical reactions '
        'with their enzymes.'
    ),
    description = (
        'The Microbiome Metabolome Database (MiMeDB) is a curated resource '
        'on the metabolites produced, consumed or transformed by the '
        'microbes of the human microbiome, and on the reactions and enzymes '
        'behind them. It links microbial species and strains to the '
        'metabolites they make or use.'
    ),
)


class DumpDownload(Download):
    """
    Download of the dump, skipped when a local copy is configured.
    """

    def open(self, *, force_refresh: bool = False, **kwargs: Any):
        """
        Opens the dump, downloading it first if necessary.

        Args:
            force_refresh: Download again even if the file exists. Has no
                effect with a local copy.
            **kwargs: Passed to ``Download.open``.

        Returns:
            An opener whose ``path`` is the downloaded ``.sql.gz``, or
            ``None`` if the environment variable ``DUMP_ENV`` gives the path
            of a local copy, which the raw parsers then read themselves.
        """

        if os.environ.get(DUMP_ENV):

            return None

        return super().open(force_refresh = force_refresh, **kwargs)


# The parsers read the file by its path. ``ext`` is required, because the
# opener fails to guess it. With 'gz' and ``large`` nothing is decompressed
# until the opener's ``result`` is iterated.
download = DumpDownload(
    url = 'https://rescued.omnipathdb.org/mimedb_2026-11-06.sql.gz',
    filename = 'mimedb_2026-11-06.sql.gz',
    subfolder = 'mimedb',
    large = True,
    ext = 'gz',
    default_mode = 'rb',
)
