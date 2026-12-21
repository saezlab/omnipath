"""
MiMeDB-specific data parsers.

MiMeDB is distributed as a MariaDB dump, which is converted to SQLite once and
then read with plain SQL. Each parser runs one query for its main records, and
one query for each kind of nested record. All of them are sorted by the id of
the main record and merged in Python, so only the rows of one main record are
in memory at a time, and the nested records never multiply each other.
"""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable
import itertools
from operator import itemgetter
import os
from pathlib import Path
import re
from typing import Any

from omnipath_resources.inputs_v2.parsers._mariadb_dump import mariadb_to_sqlite
from omnipath_resources.inputs_v2.parsers.base import iter_sqlite
from omnipath_resources.share.downloads import get_data_dir


# Path of a local dump to use in place of the downloaded one.
DUMP_ENV = 'OMNIPATH_MIMEDB_SQL'

# Sources that `reviewed_only` leaves out. The VMH relationships only say that a
# metabolite is in the genome-scale model of a microbe. Many RHEA reactions
# lack participants, and the RHEA relationships look derived from them.
_EXCLUDED_SOURCES = frozenset({'VMH', 'RHEA'})

# Mark of some activities, such as `Production (export) (-)`. MiMeDB doesn't
# explain it. It may mean that the activity was not observed.
_ACTIVITY_MARK = '(-)'


# The `*_export` columns are for filtering, they are not part of the output.
_RELATIONSHIPS = """
    SELECT
        r.id AS relationship_id,
        r.link_type,
        r.metabolism,
        r.source,
        r.original_origin,
        r.compartment,
        cl.name AS cellular_location,
        mt.name AS metabolism_type,
        r.carbon_source,
        r.carbon_source_reference,
        m.mime_id AS metabolite_mime_id,
        m.name AS metabolite_name,
        m.moldb_inchikey AS metabolite_inchikey,
        m.moldb_inchi AS metabolite_inchi,
        m.moldb_smiles AS metabolite_smiles,
        m.hmdb_id AS metabolite_hmdb_id,
        m.vmh_id AS metabolite_vmh_id,
        b.microbe_id AS microbe_mime_id,
        b.name AS microbe_name,
        b.strain AS microbe_strain,
        b.species AS microbe_species,
        b.genus AS microbe_genus,
        b.ncbi_tax_id AS microbe_ncbi_tax_id,
        m.export AS metabolite_export,
        b.export AS microbe_export
    FROM microbe_metabolite_relationships r
    LEFT JOIN metabolites m ON m.id = r.metabolite_id
    LEFT JOIN microbes b ON b.id = r.microbe_id
    LEFT JOIN cellular_locations cl ON cl.id = r.cellular_location_id
    LEFT JOIN metabolism_types mt ON mt.id = r.metabolism_type_id
    ORDER BY r.id
"""

_METABOLISMS = """
    SELECT
        microbe_metabolite_link_id AS relationship_id,
        id,
        metabolism_activity,
        comment
    FROM metabolisms
    WHERE microbe_metabolite_link_id IS NOT NULL
    ORDER BY microbe_metabolite_link_id, id
"""

# The two ways from a citation to a relationship.
_CITATION_ROUTES = {
    'relationship': """
        SELECT
            f.referencer_id AS relationship_id,
            NULL AS metabolism_id,
            {columns}
        FROM {referencings} f
        JOIN {cited} c ON c.id = f.{cited_id}
        WHERE f.referencer_type = 'MicrobeMetaboliteRelationship'
        ORDER BY f.referencer_id, c.id
    """,
    'metabolism': """
        SELECT
            s.microbe_metabolite_link_id AS relationship_id,
            s.id AS metabolism_id,
            {columns}
        FROM {referencings} f
        JOIN metabolisms s ON s.id = f.referencer_id
        JOIN {cited} c ON c.id = f.{cited_id}
        WHERE
            f.referencer_type = 'Metabolism' AND
            s.microbe_metabolite_link_id IS NOT NULL
        ORDER BY s.microbe_metabolite_link_id, c.id
    """,
}

_CITED = {
    'articles': {
        'referencings': 'cite_this_article_referencings',
        'cited': 'cite_this_articles',
        'cited_id': 'article_id',
        'columns': (
            'c.pubmed_id, c.doi, '
            'c.citation, c.title, c.authors, c.journal, c.year'
        ),
    },
    'textbooks': {
        'referencings': 'cite_this_textbook_referencings',
        'cited': 'cite_this_textbooks',
        'cited_id': 'textbook_id',
        'columns': (
            'c.title, c.authors, c.edition, c.publisher, c.year, c.isbn'
        ),
    },
    'external_links': {
        'referencings': 'cite_this_external_link_referencings',
        'cited': 'cite_this_external_links',
        'cited_id': 'external_link_id',
        'columns': 'c.name, c.url',
    },
}

_REACTIONS = """
    SELECT
        id AS reaction_id,
        mime_reaction_id,
        reaction_ids AS reaction_xref,
        reaction_type,
        source,
        reference,
        direction,
        reversible,
        subsystem,
        vmh_description,
        module_id,
        pathway_id,
        comment,
        export AS reaction_export
    FROM reactions
    ORDER BY id
"""

_PARTICIPANTS = """
    SELECT
        rm.reaction_id,
        rm.metabolite_role AS role,
        rm.number_of_metabolite AS stoichiometry,
        rm.compartment,
        rm.main_metabolite,
        m.mime_id,
        m.name,
        m.moldb_inchikey AS inchikey,
        m.moldb_inchi AS inchi,
        m.moldb_smiles AS smiles,
        m.moldb_formula AS formula,
        m.cas,
        m.hmdb_id,
        m.vmh_id,
        m.export AS metabolite_export
    FROM reaction_metabolites rm
    LEFT JOIN metabolites m ON m.id = rm.metabolite_id
    WHERE rm.reaction_id IS NOT NULL
    ORDER BY rm.reaction_id, rm.id
"""

_ENZYMES = """
    SELECT
        e.reaction_id,
        e.species_type,
        p.uniprot_id,
        p.uniprot_name,
        p.name AS protein_name,
        p.gene_name,
        p.organism,
        p.ec_number,
        e.enzyme_id,
        e.enzyme_name,
        b.microbe_id AS microbe_mime_id,
        b.name AS microbe_name,
        b.ncbi_tax_id AS microbe_ncbi_tax_id,
        p.id AS protein_key,
        b.export AS microbe_export
    FROM reaction_enzymes e
    LEFT JOIN proteins p ON p.id = e.protein_id
    LEFT JOIN microbes b ON b.id = e.microbe_id
    WHERE e.reaction_id IS NOT NULL
    ORDER BY e.reaction_id, e.id
"""


def _raw_microbe_metabolite(
    opener: Any,
    force_refresh: bool = False,
    exported_only: bool = True,
    reviewed_only: bool = True,
    max_records: int | None = None,
    **_kwargs: Any
) -> Generator[dict[str, Any], None, None]:
    """
    Microbe-metabolite relationships from MiMeDB, one record for each.

    Values are passed through as they are in the database, except for the
    activities that `reviewed_only` removes.

    `metabolism_ids`, `metabolism_activities` and `metabolism_comments` are
    aligned: they have the same length, with `None` where a value is missing.

    Citations made directly by the relationship are in the `relationship_*`
    fields, and those made by its metabolisms in the `metabolism_*` fields.
    Each cited article is in exactly one of three fields, by the best
    identifier it has:

    - `*_pmids`: the PubMed ID, as an integer. If the article also has a DOI,
      that is left out, so one article isn't counted as two.
    - `*_dois`: the DOI, for articles without a PubMed ID.
    - `*_articles`: for articles with neither, a dict with `citation`,
      `title`, `authors`, `journal` and `year`.

    Textbooks and external links are dicts. All citation lists are without
    duplicates, in the order of the database ids, and empty if there are none.
    Citations by `MicrobeMetaboliteRelationshipInfo` are ignored, because it's
    not known what these refer to.

    Args:
        opener: The opened dump; only its path is used. It can be `None` if
            the path is in the `OMNIPATH_MIMEDB_SQL` environment variable.
        force_refresh: Convert the dump again, even if it's already converted.
        exported_only: Keep only the relationships where MiMeDB exports both
            the metabolite and the microbe.
        reviewed_only: Leave out the relationships from VMH and RHEA, and the
            activities with the mark "(-)", together with their ids, comments
            and citations. A relationship is dropped if it had only such
            activities. `metabolism` becomes `None` if it repeats a removed
            activity, because it doesn't show the mark. MiMeDB does export
            all of these, leaving them out is our choice.
        max_records: Stop after this many records.

    Yields:
        Relationships as dicts, in the order of their ids.
    """

    yield from itertools.islice(
        _relationships(
            _sqlite_path(opener, force_refresh),
            exported_only,
            reviewed_only,
        ),
        max_records,
    )


def _raw_reactions(
    opener: Any,
    force_refresh: bool = False,
    exported_only: bool = True,
    reviewed_only: bool = True,
    max_records: int | None = None,
    **_kwargs: Any
) -> Generator[dict[str, Any], None, None]:
    """
    Reactions from MiMeDB with their participants and enzymes.

    Values are passed through as they are in the database. `reference` is the
    paper of the source database, not evidence for the reaction.

    An enzyme entry is usable if it has a protein, an `enzyme_id` or an
    `enzyme_name`. Other entries are removed, and reactions without any usable
    enzyme are dropped, whether or not `exported_only` is set.

    Args:
        opener: The opened dump; only its path is used. It can be `None` if
            the path is in the `OMNIPATH_MIMEDB_SQL` environment variable.
        force_refresh: Convert the dump again, even if it's already converted.
        exported_only: Keep only the reactions that MiMeDB exports, and only
            if it exports all of their participants too. Enzymes of microbes
            that it doesn't export are kept, but their `microbe_*` fields are
            `None`.
        reviewed_only: Leave out the reactions from VMH and RHEA, and those
            from PathBank that clearly lack participants: all of them are on
            one side, or an element other than hydrogen is. MiMeDB does
            export all of these, leaving them out is our choice.
        max_records: Stop after this many records.

    Yields:
        Reactions as dicts, in the order of their ids.
    """

    yield from itertools.islice(
        _reactions(
            _sqlite_path(opener, force_refresh),
            exported_only,
            reviewed_only,
        ),
        max_records,
    )


def _sqlite_path(opener: Any, force_refresh: bool = False) -> Path:
    """
    Path of the SQLite version of the dump, which is created if necessary.
    """

    dump = os.environ.get(DUMP_ENV) or getattr(opener, 'path', None)

    if not dump:

        raise ValueError(
            f'No MiMeDB dump: nothing was downloaded and {DUMP_ENV} is not set.'
        )

    stem = Path(dump).name.removesuffix('.gz').removesuffix('.sql')

    return mariadb_to_sqlite(
        dump,
        get_data_dir() / 'mimedb' / f'{stem}.sqlite',
        force = force_refresh,
    )


def _relationships(
    sqlite_path: Path,
    exported_only: bool = True,
    reviewed_only: bool = True,
) -> Generator[dict[str, Any], None, None]:
    """
    Relationships from the SQLite database, see `_raw_microbe_metabolite`.
    """

    citations = {
        (route, kind): query.format(**tables)
        for route, query in _CITATION_ROUTES.items()
        for kind, tables in _CITED.items()
    }

    records = _merged(
        sqlite_path,
        'relationship_id',
        _RELATIONSHIPS,
        {'metabolisms': _METABOLISMS, **citations},
    )

    for record, nested in records:

        exported = (
            _exported(record, 'metabolite_export'),
            _exported(record, 'microbe_export'),
        )

        if exported_only and not all(exported):

            continue

        if reviewed_only and record['source'] in _EXCLUDED_SOURCES:

            continue

        metabolisms = nested['metabolisms']
        removed = set()

        if reviewed_only:

            metabolisms, marked = _split_marked(metabolisms)

            if marked and not any(
                _has_text(m['metabolism_activity'])
                for m in metabolisms
            ):

                continue

            removed = {m['id'] for m in marked}
            _remove_marked_activity(record, metabolisms, marked)

        record['metabolism_ids'] = [m['id'] for m in metabolisms]
        record['metabolism_activities'] = [
            m['metabolism_activity']
            for m in metabolisms
        ]
        record['metabolism_comments'] = [m['comment'] for m in metabolisms]

        for route in _CITATION_ROUTES:

            cited = {
                kind: [
                    row
                    for row in nested[route, kind]
                    if row.pop('metabolism_id') not in removed
                ]
                for kind in _CITED
            }
            articles = _article_fields(cited['articles'])

            for field, values in articles.items():

                record[f'{route}_{field}'] = values

            for kind in ('textbooks', 'external_links'):

                record[f'{route}_{kind}'] = _unique(cited[kind])

        yield record


def _reactions(
    sqlite_path: Path,
    exported_only: bool = True,
    reviewed_only: bool = True,
) -> Generator[dict[str, Any], None, None]:
    """
    Reactions from the SQLite database, see `_raw_reactions`.

    No participant is lost if its metabolite is not in the database: it counts
    as not exported, and has only its own fields if `exported_only` is off.
    """

    records = _merged(
        sqlite_path,
        'reaction_id',
        _REACTIONS,
        {'participants': _PARTICIPANTS, 'enzymes': _ENZYMES},
    )

    for record, nested in records:

        participants = nested['participants']

        exported = [
            _exported(record, 'reaction_export'),
            *(_exported(p, 'metabolite_export') for p in participants),
        ]

        if exported_only and not all(exported):

            continue

        if reviewed_only and not _keep_reaction(record, participants):

            continue

        enzymes = _usable_enzymes(nested['enzymes'], exported_only)

        if not enzymes:

            continue

        record['participants'] = participants
        record['enzymes'] = enzymes

        yield record


def _split_marked(
    metabolisms: Iterable[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Metabolisms without and with the mark "(-)" in their activity.
    """

    result = ([], [])

    for metabolism in metabolisms:

        activity = metabolism['metabolism_activity'] or ''
        result[_ACTIVITY_MARK in activity].append(metabolism)

    return result


def _remove_marked_activity(
    record: dict[str, Any],
    kept: Iterable[dict[str, Any]],
    marked: Iterable[dict[str, Any]],
) -> None:
    """
    Removes the activity of a relationship if only a marked one supports it.

    The `metabolism` of a relationship repeats one of its activities, but
    without the mark, so it can say the opposite of the marked activity.
    """

    unmarked = {
        m['metabolism_activity'].replace(_ACTIVITY_MARK, '').strip()
        for m in marked
    }
    unmarked -= {m['metabolism_activity'] for m in kept}

    if record['metabolism'] in unmarked:

        record['metabolism'] = None


def _keep_reaction(
    record: dict[str, Any],
    participants: Iterable[dict[str, Any]],
) -> bool:
    """
    Whether `reviewed_only` keeps a reaction, see `_raw_reactions`.
    """

    if record['source'] in _EXCLUDED_SOURCES:

        return False

    return record['source'] != 'PathBank' or _same_elements(participants)


def _same_elements(participants: Iterable[dict[str, Any]]) -> bool:
    """
    Whether both sides of a reaction exist and have the same elements.

    Without stoichiometry this is all that can be compared, so a missing
    participant is not always found. Hydrogen is ignored, because protons are
    often left out. If a formula is missing, the elements are not compared.
    """

    sides = [
        [p['formula'] for p in participants if role in (p['role'] or '')]
        for role in ('precursor', 'product')
    ]

    if not all(sides):

        return False

    if not all(_has_text(formula) for side in sides for formula in side):

        return True

    left, right = (
        {
            element
            for formula in side
            for element in re.findall('[A-Z][a-z]?', formula)
        }
        for side in sides
    )

    return left - {'H'} == right - {'H'}


def _usable_enzymes(
    enzymes: Iterable[dict[str, Any]],
    exported_only: bool = True,
) -> list[dict[str, Any]]:
    """
    The distinct usable enzymes of one reaction.

    Enzymes are the same if both their protein and their microbe are. Without
    a protein, their `enzyme_id` and `enzyme_name` also have to be the same.
    The first one is kept.

    Microbes that are not exported are removed before comparing the enzymes.
    In the other order, one protein with two such microbes would result in two
    identical entries.
    """

    result = {}

    for enzyme in enzymes:

        protein = enzyme.pop('protein_key')
        microbe_exported = _exported(enzyme, 'microbe_export')
        names = (enzyme['enzyme_id'], enzyme['enzyme_name'])

        if protein is None and not any(_has_text(name) for name in names):

            continue

        if exported_only and not microbe_exported:

            enzyme.update(
                microbe_mime_id = None,
                microbe_name = None,
                microbe_ncbi_tax_id = None,
            )

        key = (
            protein,
            enzyme['microbe_mime_id'],
            names if protein is None else None,
        )
        result.setdefault(key, enzyme)

    return list(result.values())


def _article_fields(articles: Iterable[dict[str, Any]]) -> dict[str, list]:
    """
    Articles sorted into fields by the best identifier they have.

    Every article is in exactly one of the fields, so none of them is lost. A
    PubMed ID that isn't a positive number is a placeholder.
    """

    fields = {'pmids': [], 'dois': [], 'articles': []}

    for article in articles:

        pmid = article.pop('pubmed_id')
        doi = article.pop('doi')

        if pmid and pmid > 0:

            fields['pmids'].append(pmid)

        elif _has_text(doi):

            fields['dois'].append(doi)

        else:

            fields['articles'].append(article)

    return {field: _unique(values) for field, values in fields.items()}


def _merged(
    sqlite_path: Path,
    key: str,
    query: str,
    nested: dict[Any, str],
) -> Generator[tuple[dict[str, Any], dict[Any, list[dict]]], None, None]:
    """
    Records of one query, each with the matching rows of other queries.

    Args:
        sqlite_path: Path of the SQLite database.
        key: Column present in all queries, and the first one that all of them
            are sorted by. It is unique in the main query.
        query: The main query.
        nested: The other queries by name. Their rows without a match in the
            main query are ignored.

    Yields:
        A row of the main query, and the list of matching rows from each of
        the other queries by name, without the key column.
    """

    rows = {
        name: iter_sqlite(None, sqlite_path = sqlite_path, query = nested_query)
        for name, nested_query in nested.items()
    }

    try:

        matching = {
            name: _matching(nested_rows, key)
            for name, nested_rows in rows.items()
        }

        for record in iter_sqlite(
            None,
            sqlite_path = sqlite_path,
            query = query,
        ):

            yield (
                record,
                {name: match(record[key]) for name, match in matching.items()},
            )

    finally:

        for nested_rows in rows.values():

            nested_rows.close()


def _matching(
    rows: Iterable[dict[str, Any]],
    key: str,
) -> Callable[[int], list[dict[str, Any]]]:
    """
    Looks up rows by key in one pass, if both are in ascending order.
    """

    groups = itertools.groupby(rows, key = itemgetter(key))
    current = next(groups, None)

    def match(value: int) -> list[dict[str, Any]]:

        nonlocal current

        while current and current[0] < value:

            current = next(groups, None)

        if not current or current[0] != value:

            return []

        result = list(current[1])

        for row in result:

            del row[key]

        return result

    return match


def _exported(row: dict[str, Any], column: str) -> bool:
    """
    Removes an export flag from a row. Both 0 and `NULL` mean not exported.
    """

    return row.pop(column) == 1


def _has_text(value: str | None) -> bool:

    return bool(value and value.strip())


def _unique(values: Iterable[Any]) -> list[Any]:
    """
    Distinct values in their original order. They don't have to be hashable.
    """

    result = []

    for value in values:

        if value not in result:

            result.append(value)

    return result
