"""
Tests of the MiMeDB raw parsers, on an invented database.
"""

import itertools
import sqlite3
from types import SimpleNamespace

import pytest

from omnipath_resources.inputs_v2.parsers import mimedb
from omnipath_resources.share import settings


# Only the columns that the parsers read, and the ones necessary for joining.
COLUMNS = {
    'metabolites': (
        'id', 'mime_id', 'name', 'export', 'moldb_inchikey', 'moldb_inchi',
        'moldb_smiles', 'moldb_formula', 'cas', 'hmdb_id', 'vmh_id',
    ),
    'microbes': (
        'id', 'microbe_id', 'name', 'export', 'strain', 'species', 'genus',
        'ncbi_tax_id',
    ),
    'cellular_locations': ('id', 'name'),
    'metabolism_types': ('id', 'name'),
    'microbe_metabolite_relationships': (
        'id', 'microbe_id', 'metabolite_id', 'link_type', 'metabolism',
        'source', 'original_origin', 'compartment', 'carbon_source',
        'carbon_source_reference', 'metabolism_type_id',
        'cellular_location_id',
    ),
    'metabolisms': (
        'id', 'microbe_metabolite_link_id', 'metabolism_activity', 'comment',
    ),
    'cite_this_articles': (
        'id', 'pubmed_id', 'doi', 'citation', 'title', 'authors', 'journal',
        'year',
    ),
    'cite_this_article_referencings': (
        'id', 'article_id', 'referencer_type', 'referencer_id',
    ),
    'cite_this_textbooks': (
        'id', 'title', 'authors', 'edition', 'publisher', 'year', 'isbn',
    ),
    'cite_this_textbook_referencings': (
        'id', 'textbook_id', 'referencer_type', 'referencer_id',
    ),
    'cite_this_external_links': ('id', 'name', 'url'),
    'cite_this_external_link_referencings': (
        'id', 'external_link_id', 'referencer_type', 'referencer_id',
    ),
    'reactions': (
        'id', 'mime_reaction_id', 'reaction_ids', 'reaction_type', 'source',
        'reference', 'direction', 'reversible', 'subsystem',
        'vmh_description', 'module_id', 'pathway_id', 'comment', 'export',
    ),
    'reaction_metabolites': (
        'id', 'reaction_id', 'metabolite_id', 'metabolite_role',
        'number_of_metabolite', 'compartment', 'main_metabolite',
    ),
    'reaction_enzymes': (
        'id', 'reaction_id', 'protein_id', 'microbe_id', 'enzyme_id',
        'enzyme_name', 'species_type',
    ),
    'proteins': (
        'id', 'uniprot_id', 'uniprot_name', 'name', 'gene_name', 'organism',
        'ec_number',
    ),
}

INTEGERS = {
    'id', 'export', 'ncbi_tax_id', 'carbon_source', 'pubmed_id', 'year',
    'reversible', 'number_of_metabolite', 'main_metabolite', 'article_id',
    'textbook_id', 'external_link_id', 'referencer_id', 'reaction_id',
    'metabolite_id', 'protein_id', 'metabolism_type_id',
    'cellular_location_id', 'microbe_metabolite_link_id',
}

RELATIONSHIP_KEYS = [
    'relationship_id', 'link_type', 'metabolism', 'source', 'original_origin',
    'compartment', 'cellular_location', 'metabolism_type',
    'carbon_source', 'carbon_source_reference',
    'metabolite_mime_id', 'metabolite_name', 'metabolite_inchikey',
    'metabolite_inchi', 'metabolite_smiles', 'metabolite_hmdb_id',
    'metabolite_vmh_id',
    'microbe_mime_id', 'microbe_name', 'microbe_strain', 'microbe_species',
    'microbe_genus', 'microbe_ncbi_tax_id',
    'metabolism_ids', 'metabolism_activities', 'metabolism_comments',
    'relationship_pmids', 'relationship_dois', 'relationship_articles',
    'relationship_textbooks', 'relationship_external_links',
    'metabolism_pmids', 'metabolism_dois', 'metabolism_articles',
    'metabolism_textbooks', 'metabolism_external_links',
]

REACTION_KEYS = [
    'reaction_id', 'mime_reaction_id', 'reaction_xref', 'reaction_type',
    'source', 'reference', 'direction', 'reversible', 'subsystem',
    'vmh_description', 'module_id', 'pathway_id', 'comment', 'participants',
    'enzymes',
]

PARTICIPANT_KEYS = [
    'role', 'stoichiometry', 'compartment', 'main_metabolite', 'mime_id',
    'name', 'inchikey', 'inchi', 'smiles', 'formula', 'cas', 'hmdb_id',
    'vmh_id',
]

ENZYME_KEYS = [
    'species_type', 'uniprot_id', 'uniprot_name', 'protein_name', 'gene_name',
    'organism', 'ec_number', 'enzyme_id', 'enzyme_name', 'microbe_mime_id',
    'microbe_name', 'microbe_ncbi_tax_id',
]

DIRECT = 'MicrobeMetaboliteRelationship'

# Entity 1 is exported, 2 has export = 0, and 3 has export = NULL.
ENTITIES = {
    'metabolites': [
        {
            'id': 1,
            'mime_id': 'MET1',
            'name': 'inventane',
            'export': 1,
            'moldb_inchikey': 'KEY1',
            'moldb_inchi': 'InChI=1',
            'moldb_smiles': 'C',
            'moldb_formula': 'CH4',
            'cas': '1-1-1',
            'hmdb_id': 'HMDB1',
            'vmh_id': 'inv',
        },
        {'id': 2, 'mime_id': 'MET2', 'name': 'hidden', 'export': 0},
        {'id': 3, 'mime_id': 'MET3', 'name': 'unset', 'export': None},
        {'id': 4, 'mime_id': 'MET4', 'name': 'other', 'export': 1},
    ],
    'microbes': [
        {
            'id': 1,
            'microbe_id': 'MIC1',
            'name': 'Inventus primus X1',
            'export': 1,
            'strain': 'X1',
            'species': 'Inventus primus',
            'genus': 'Inventus',
            'ncbi_tax_id': 101,
        },
        {'id': 2, 'microbe_id': 'MIC2', 'name': 'Hidden', 'export': 0},
        {'id': 3, 'microbe_id': 'MIC3', 'name': 'Unset', 'export': None},
        {'id': 4, 'microbe_id': 'MIC4', 'name': 'Other', 'export': 1},
    ],
    'proteins': [
        {
            'id': 1,
            'uniprot_id': 'P1',
            'uniprot_name': 'ONE_INV',
            'name': 'Protein one',
            'gene_name': 'one',
            'organism': 'Inventus',
            'ec_number': '1.1.1.1',
        },
        {'id': 2, 'uniprot_id': 'P2', 'name': 'Protein two'},
    ],
}


def write_sqlite(path, tables):
    """
    Creates a database with all tables, and the given rows in them.
    """

    with sqlite3.connect(path) as connection:

        for table, columns in COLUMNS.items():

            types = ', '.join(
                f'"{column}" '
                f'{"INTEGER" if is_integer(table, column) else "TEXT"}'
                for column in columns
            )
            connection.execute(f'CREATE TABLE {table} ({types})')

            for row in tables.get(table, ()):

                assert set(row) <= set(columns)

                connection.execute(
                    f'INSERT INTO {table} ({", ".join(row)}) '
                    f'VALUES ({", ".join("?" * len(row))})',
                    list(row.values()),
                )

    connection.close()


def write_dump(path, tables):
    """
    Writes the same as a MariaDB dump.
    """

    def literal(value):

        if value is None:

            return 'NULL'

        if isinstance(value, int):

            return str(value)

        value = value.replace('\\', '\\\\').replace("'", "\\'")

        return "'" + value.replace('\n', '\\n') + "'"

    lines = []

    for table, columns in COLUMNS.items():

        lines.append(f'CREATE TABLE `{table}` (')
        lines.extend(
            f'  `{column}` '
            f'{"int(11)" if is_integer(table, column) else "text"} '
            'DEFAULT NULL,'
            for column in columns
        )
        lines.extend([
            '  PRIMARY KEY (`id`)',
            ') ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;',
            '',
        ])
        rows = tables.get(table, ())

        if rows:

            names = ', '.join(f'`{column}`' for column in columns)
            lines.append(f'INSERT INTO `{table}` ({names})')
            lines.append('VALUES')
            lines.append(
                ',\n'.join(
                    '\t(' + ','.join(literal(row.get(c)) for c in columns) + ')'
                    for row in rows
                ) +
                ';'
            )
            lines.append('')

    path.write_text('\n'.join(lines), encoding = 'utf-8')


def is_integer(table, column):

    if column == 'microbe_id':

        return table != 'microbes'

    if (table, column) == ('cite_this_textbooks', 'year'):

        return False

    return column in INTEGERS


@pytest.fixture
def parse(monkeypatch, tmp_path):
    """
    Runs a parser on a database with the given rows.
    """

    numbers = itertools.count()

    def run(parser, tables, **kwargs):

        path = tmp_path / f'{next(numbers)}.sqlite'
        write_sqlite(path, {**ENTITIES, **tables})
        monkeypatch.setattr(
            mimedb,
            '_sqlite_path',
            lambda opener, force_refresh: path,
        )

        return list(parser(None, **kwargs))

    return run


def relationship(id_, metabolite = 1, microbe = 1, **kwargs):

    return {
        'id': id_,
        'metabolite_id': metabolite,
        'microbe_id': microbe,
        **kwargs
    }


def citing(column, *citations):
    """
    Rows of a junction table from tuples of cited id, type and referencer id.
    """

    return [
        {
            'id': i,
            column: cited,
            'referencer_type': type_,
            'referencer_id': referencer,
        }
        for i, (cited, type_, referencer) in enumerate(citations, 1)
    ]


def reaction_tables(
    participants = (1,),
    enzymes = ({'protein_id': 1},),
    export = 1,
):
    """
    One reaction, with the metabolite ids of its participants.
    """

    return {
        'reactions': [{'id': 1, 'export': export}],
        'reaction_metabolites': [
            {'id': i, 'reaction_id': 1, 'metabolite_id': metabolite}
            for i, metabolite in enumerate(participants, 1)
        ],
        'reaction_enzymes': [
            {'id': i, 'reaction_id': 1, **enzyme}
            for i, enzyme in enumerate(enzymes, 1)
        ],
    }


def full_tables():
    """
    Tables with every kind of record, and text that is hard to quote.
    """

    return {
        **ENTITIES,
        'cellular_locations': [{'id': 5, 'name': 'Cytosol'}],
        'metabolism_types': [{'id': 6, 'name': 'Fermentation'}],
        'microbe_metabolite_relationships': [
            relationship(
                10,
                link_type = 'Invented link',
                metabolism = 'produces',
                source = 'Made up',
                original_origin = "someone's notes",
                compartment = 'cytosol',
                carbon_source = 0,
                carbon_source_reference = 'none',
                metabolism_type_id = 6,
                cellular_location_id = 5,
            ),
            relationship(11, metabolite = 4, microbe = 4),
        ],
        'metabolisms': [
            {
                'id': 20,
                'microbe_metabolite_link_id': 10,
                'metabolism_activity': 'up, "a"; \\ b',
                'comment': "it's\nchecked",
            },
        ],
        'cite_this_articles': [
            {'id': 30, 'pubmed_id': 1000, 'doi': '10.1/a', 'title': 'A'},
        ],
        'cite_this_article_referencings': citing(
            'article_id',
            (30, DIRECT, 10),
            (30, 'Metabolism', 20),
        ),
        'reactions': [
            {
                'id': 1,
                'mime_reaction_id': 'R1',
                'reaction_ids': 'X:1',
                'reaction_type': 'oxidation',
                'source': 'Made up',
                'reference': 'PMID: 1',
                'direction': '<=>',
                'reversible': 0,
                'subsystem': 'sub',
                'vmh_description': 'description',
                'module_id': 'M1',
                'pathway_id': 'W1',
                'comment': 'raw',
                'export': 1,
            },
        ],
        'reaction_metabolites': [
            {
                'id': 1,
                'reaction_id': 1,
                'metabolite_id': 1,
                'metabolite_role': 'precursor; product',
                'number_of_metabolite': 2,
                'compartment': 'Cytosol',
                'main_metabolite': 1,
            },
        ],
        'reaction_enzymes': [
            {
                'id': 1,
                'reaction_id': 1,
                'protein_id': 1,
                'microbe_id': 1,
                'enzyme_id': 'KEGG: 1.1.1.1',
                'enzyme_name': 'oxidase',
                'species_type': 'Microbe',
            },
        ],
    }


def test_relationship_record(parse):

    first, second = parse(mimedb._raw_microbe_metabolite, full_tables())

    assert list(first) == list(second) == RELATIONSHIP_KEYS
    assert first == {
        'relationship_id': 10,
        'link_type': 'Invented link',
        'metabolism': 'produces',
        'source': 'Made up',
        'original_origin': "someone's notes",
        'compartment': 'cytosol',
        'cellular_location': 'Cytosol',
        'metabolism_type': 'Fermentation',
        'carbon_source': 0,
        'carbon_source_reference': 'none',
        'metabolite_mime_id': 'MET1',
        'metabolite_name': 'inventane',
        'metabolite_inchikey': 'KEY1',
        'metabolite_inchi': 'InChI=1',
        'metabolite_smiles': 'C',
        'metabolite_hmdb_id': 'HMDB1',
        'metabolite_vmh_id': 'inv',
        'microbe_mime_id': 'MIC1',
        'microbe_name': 'Inventus primus X1',
        'microbe_strain': 'X1',
        'microbe_species': 'Inventus primus',
        'microbe_genus': 'Inventus',
        'microbe_ncbi_tax_id': 101,
        'metabolism_ids': [20],
        'metabolism_activities': ['up, "a"; \\ b'],
        'metabolism_comments': ["it's\nchecked"],
        'relationship_pmids': [1000],
        'relationship_dois': [],
        'relationship_articles': [],
        'relationship_textbooks': [],
        'relationship_external_links': [],
        'metabolism_pmids': [1000],
        'metabolism_dois': [],
        'metabolism_articles': [],
        'metabolism_textbooks': [],
        'metabolism_external_links': [],
    }
    # Nothing is nested in the second one: the lists are empty, not None.
    assert all(second[key] == [] for key in RELATIONSHIP_KEYS[23:])


@pytest.mark.parametrize(
    'metabolite, microbe, exported',
    [
        (1, 1, True),
        (2, 1, False),
        (3, 1, False),
        (1, 2, False),
        (1, 3, False),
        (99, 1, False),
        (1, 99, False),
    ],
)
def test_relationship_export(parse, metabolite, microbe, exported):

    tables = {
        'microbe_metabolite_relationships': [
            relationship(1, metabolite, microbe),
        ],
    }

    records = parse(mimedb._raw_microbe_metabolite, tables)
    assert len(records) == exported

    record, = parse(
        mimedb._raw_microbe_metabolite,
        tables,
        exported_only = False,
    )
    # Ids 99 don't exist in the other table.
    assert (record['metabolite_mime_id'] is None) == (metabolite == 99)
    assert (record['microbe_mime_id'] is None) == (microbe == 99)


def test_metabolisms_stay_aligned(parse):

    tables = {
        'microbe_metabolite_relationships': [relationship(5), relationship(7)],
        # Out of order, with values missing in different places. Relationships
        # 4, 6 and 8 were deleted.
        'metabolisms': [
            {
                'id': id_,
                'microbe_metabolite_link_id': link,
                'metabolism_activity': activity,
                'comment': comment,
            }
            for id_, link, activity, comment in (
                (9, 5, None, 'c9'),
                (3, 5, 'a3', None),
                (4, 5, None, None),
                (2, 7, 'a2', 'c2'),
                (1, 4, 'deleted', 'deleted'),
                (5, 6, 'deleted', 'deleted'),
                (6, 8, 'deleted', 'deleted'),
                (7, None, 'host', 'host'),
            )
        ],
        # Several citations of each don't repeat the metabolisms.
        'cite_this_articles': [
            {'id': 1, 'pubmed_id': 11},
            {'id': 2, 'pubmed_id': 12},
        ],
        'cite_this_article_referencings': citing(
            'article_id',
            (1, 'Metabolism', 3),
            (2, 'Metabolism', 3),
            (1, 'Metabolism', 9),
            (1, DIRECT, 5),
            (2, DIRECT, 5),
        ),
    }

    first, second = parse(mimedb._raw_microbe_metabolite, tables)

    assert first['metabolism_ids'] == [3, 4, 9]
    assert first['metabolism_activities'] == ['a3', None, None]
    assert first['metabolism_comments'] == [None, None, 'c9']
    assert first['metabolism_pmids'] == [11, 12]
    assert second['metabolism_ids'] == [2]
    assert second['metabolism_activities'] == ['a2']
    assert second['metabolism_pmids'] == []


@pytest.mark.parametrize(
    'source, kept',
    [
        ('VMH', False),
        ('RHEA', False),
        ('NPAtlas', True),
        ('YMDB', True),
        (None, True),
    ],
)
def test_excluded_sources(parse, source, kept):

    # The link type doesn't matter: NPAtlas has the same one as VMH.
    link = relationship(
        1,
        source = source,
        link_type = 'Metabolic reconstruction',
        carbon_source = 1,
    )
    reaction = reaction_tables()
    reaction['reactions'][0]['source'] = source
    cases = (
        (
            mimedb._raw_microbe_metabolite,
            {'microbe_metabolite_relationships': [link]},
        ),
        (mimedb._raw_reactions, reaction),
    )

    for parser, tables in cases:

        assert len(parse(parser, tables)) == kept
        assert len(parse(parser, tables, reviewed_only = False)) == 1
        # The two options don't depend on each other.
        assert len(parse(parser, tables, exported_only = False)) == kept


PRODUCTION = 'Production (export)'
CONSUMPTION = 'Consumption (import)'


@pytest.mark.parametrize(
    'metabolism, activities, expected',
    [
        # Only marked: no record. An empty activity doesn't help.
        (PRODUCTION, (f'{PRODUCTION} (-)',), None),
        (None, (f'{PRODUCTION} (-)', f'{CONSUMPTION} (-)'), None),
        (None, (f'{PRODUCTION} (-)', None, ' '), None),
        # The scalar value repeats the removed one, so it goes too.
        (CONSUMPTION, (f'{CONSUMPTION} (-)', PRODUCTION), (None, [2])),
        (PRODUCTION, (f'{CONSUMPTION} (-)', PRODUCTION), (PRODUCTION, [2])),
        (None, (PRODUCTION, f'{CONSUMPTION} (-)'), (None, [1])),
        # The same activity is there with and without the mark.
        (PRODUCTION, (f'{PRODUCTION} (-)', PRODUCTION), (PRODUCTION, [2])),
        # Nothing is marked.
        (CONSUMPTION, (PRODUCTION, None), (CONSUMPTION, [1, 2])),
        (PRODUCTION, (), (PRODUCTION, [])),
    ],
)
def test_marked_activities(parse, metabolism, activities, expected):

    tables = {
        'microbe_metabolite_relationships': [
            relationship(7, metabolism = metabolism),
        ],
        'metabolisms': [
            {
                'id': i,
                'microbe_metabolite_link_id': 7,
                'metabolism_activity': activity,
                'comment': f'c{i}',
            }
            for i, activity in enumerate(activities, 1)
        ],
    }

    records = parse(mimedb._raw_microbe_metabolite, tables)

    if expected is None:

        assert records == []

    else:

        record, = records
        scalar, ids = expected
        assert record['metabolism'] == scalar
        assert record['metabolism_ids'] == ids
        assert record['metabolism_comments'] == [f'c{i}' for i in ids]
        assert record['metabolism_activities'] == [
            activities[i - 1]
            for i in ids
        ]

    record, = parse(
        mimedb._raw_microbe_metabolite,
        tables,
        reviewed_only = False,
    )
    assert record['metabolism'] == metabolism
    assert record['metabolism_activities'] == list(activities)


def test_citations_of_marked_activities(parse):

    tables = {
        'microbe_metabolite_relationships': [relationship(7)],
        'metabolisms': [
            {
                'id': 1,
                'microbe_metabolite_link_id': 7,
                'metabolism_activity': PRODUCTION,
            },
            {
                'id': 2,
                'microbe_metabolite_link_id': 7,
                'metabolism_activity': f'{CONSUMPTION} (-)',
            },
        ],
        'cite_this_articles': [
            {'id': i, 'pubmed_id': 10 + i}
            for i in (1, 2, 3)
        ],
        # Article 1 is cited by both, 2 only by the marked activity.
        'cite_this_article_referencings': citing(
            'article_id',
            (1, 'Metabolism', 1),
            (1, 'Metabolism', 2),
            (2, 'Metabolism', 2),
            (3, DIRECT, 7),
        ),
        'cite_this_textbooks': [{'id': 1, 'title': 'Book'}],
        'cite_this_textbook_referencings': citing(
            'textbook_id',
            (1, 'Metabolism', 2),
        ),
    }

    record, = parse(mimedb._raw_microbe_metabolite, tables)
    assert record['relationship_pmids'] == [13]
    assert record['metabolism_pmids'] == [11]
    assert record['metabolism_textbooks'] == []

    record, = parse(
        mimedb._raw_microbe_metabolite,
        tables,
        reviewed_only = False,
    )
    assert record['relationship_pmids'] == [13]
    assert record['metabolism_pmids'] == [11, 12]
    assert len(record['metabolism_textbooks']) == 1


@pytest.mark.parametrize(
    'left, right, complete',
    [
        (('C6H12O6',), ('C2H6O', 'CO2'), True),
        # One side only.
        ((), ('H2O',), False),
        (('H2O',), (), False),
        # An element on one side only, in either direction.
        (('C3H7NO2S', 'C10H16N5O13P3'), ('C10H14N5O7P', 'P2H4O7'), False),
        (('H2O',), ('C2H6O',), False),
        # Hydrogen is ignored.
        (('C3H4O3',), ('C3O3',), True),
        # C and Cl, and N and Na, are different elements.
        (('CO',), ('ClO',), False),
        (('NO',), ('NaO',), False),
        # A formula is missing, so the elements can't be compared.
        (('C6H12O6',), ('H2O', None), True),
        (('C6H12O6', ''), ('H2O',), True),
    ],
)
def test_incomplete_reactions(parse, left, right, complete):

    formulas = (*left, *right)
    roles = ('precursor',) * len(left) + ('product',) * len(right)
    tables = reaction_tables(range(100, 100 + len(formulas)))
    tables['metabolites'] = [
        {'id': i, 'export': 1, 'moldb_formula': formula}
        for i, formula in enumerate(formulas, 100)
    ]

    for row, role in zip(tables['reaction_metabolites'], roles):

        row['metabolite_role'] = role

    # Only PathBank reactions are checked.
    for source, kept in (('PathBank', complete), ('PMID: 1', True)):

        tables['reactions'][0]['source'] = source

        assert len(parse(mimedb._raw_reactions, tables)) == kept
        assert len(
            parse(mimedb._raw_reactions, tables, reviewed_only = False)
        ) == 1


def test_citation_routes_and_identifiers(parse):

    def article(id_, pubmed_id, doi):

        return {
            'id': id_,
            'pubmed_id': pubmed_id,
            'doi': doi,
            'title': f'T{id_}',
            'authors': 'A',
            'year': 2000,
        }

    tables = {
        'microbe_metabolite_relationships': [relationship(1)],
        'metabolisms': [
            {'id': 50, 'microbe_metabolite_link_id': 1},
            {'id': 51, 'microbe_metabolite_link_id': 1},
            {'id': 52, 'microbe_metabolite_link_id': 99},
        ],
        'cite_this_articles': [
            article(1, 11, '10.1/has-pmid'),
            article(2, None, '10.1/doi-only'),
            article(3, None, None),
            article(4, 0, ' '),
            article(5, 15, None),
            article(6, 16, None),
            article(7, 17, None),
        ],
        'cite_this_article_referencings': citing(
            'article_id',
            (5, DIRECT, 1),
            (1, DIRECT, 1),
            (1, DIRECT, 1),
            (2, DIRECT, 1),
            (3, DIRECT, 1),
            (4, DIRECT, 1),
            (5, 'Metabolism', 50),
            (5, 'Metabolism', 51),
            (2, 'Metabolism', 51),
            (3, 'Metabolism', 50),
            (6, 'MicrobeMetaboliteRelationshipInfo', 1),
            (6, 'Metabolite', 1),
            # The ids of relationships and metabolisms are not mixed up.
            (6, 'Metabolism', 1),
            (6, DIRECT, 50),
            (7, 'Metabolism', 52),
        ),
        'cite_this_textbooks': [
            {'id': 1, 'title': 'Book', 'authors': 'B', 'year': '1999'},
        ],
        'cite_this_textbook_referencings': citing(
            'textbook_id',
            (1, 'Metabolism', 50),
            (1, 'Metabolism', 51),
        ),
        'cite_this_external_links': [
            {'id': 1, 'name': 'Site', 'url': 'https://example.org'},
        ],
        'cite_this_external_link_referencings': citing(
            'external_link_id',
            (1, DIRECT, 1),
        ),
    }

    record, = parse(mimedb._raw_microbe_metabolite, tables)

    def text(id_):

        return {
            'citation': None,
            'title': f'T{id_}',
            'authors': 'A',
            'journal': None,
            'year': 2000,
        }

    assert record['relationship_pmids'] == [11, 15]
    assert record['relationship_dois'] == ['10.1/doi-only']
    assert record['relationship_articles'] == [text(3), text(4)]
    assert record['relationship_textbooks'] == []
    assert record['relationship_external_links'] == [
        {'name': 'Site', 'url': 'https://example.org'},
    ]
    assert record['metabolism_pmids'] == [15]
    assert record['metabolism_dois'] == ['10.1/doi-only']
    assert record['metabolism_articles'] == [text(3)]
    assert record['metabolism_textbooks'] == [
        {
            'title': 'Book',
            'authors': 'B',
            'edition': None,
            'publisher': None,
            'year': '1999',
            'isbn': None,
        },
    ]
    assert record['metabolism_external_links'] == []


def test_reaction_record(parse):

    record, = parse(mimedb._raw_reactions, full_tables())

    assert list(record) == REACTION_KEYS
    assert record == {
        'reaction_id': 1,
        'mime_reaction_id': 'R1',
        'reaction_xref': 'X:1',
        'reaction_type': 'oxidation',
        'source': 'Made up',
        'reference': 'PMID: 1',
        'direction': '<=>',
        'reversible': 0,
        'subsystem': 'sub',
        'vmh_description': 'description',
        'module_id': 'M1',
        'pathway_id': 'W1',
        'comment': 'raw',
        'participants': [
            {
                'role': 'precursor; product',
                'stoichiometry': 2,
                'compartment': 'Cytosol',
                'main_metabolite': 1,
                'mime_id': 'MET1',
                'name': 'inventane',
                'inchikey': 'KEY1',
                'inchi': 'InChI=1',
                'smiles': 'C',
                'formula': 'CH4',
                'cas': '1-1-1',
                'hmdb_id': 'HMDB1',
                'vmh_id': 'inv',
            },
        ],
        'enzymes': [
            {
                'species_type': 'Microbe',
                'uniprot_id': 'P1',
                'uniprot_name': 'ONE_INV',
                'protein_name': 'Protein one',
                'gene_name': 'one',
                'organism': 'Inventus',
                'ec_number': '1.1.1.1',
                'enzyme_id': 'KEGG: 1.1.1.1',
                'enzyme_name': 'oxidase',
                'microbe_mime_id': 'MIC1',
                'microbe_name': 'Inventus primus X1',
                'microbe_ncbi_tax_id': 101,
            },
        ],
    }
    assert list(record['participants'][0]) == PARTICIPANT_KEYS
    assert list(record['enzymes'][0]) == ENZYME_KEYS


@pytest.mark.parametrize(
    'export, participants, exported',
    [
        (1, (1, 4), True),
        (0, (1, 4), False),
        (None, (1, 4), False),
        (1, (1, 2), False),
        (1, (3, 1), False),
        # A metabolite that doesn't exist, and no metabolite.
        (1, (1, 99), False),
        (1, (1, None), False),
        (1, (), True),
    ],
)
def test_reaction_export(parse, export, participants, exported):

    tables = reaction_tables(participants, export = export)

    assert len(parse(mimedb._raw_reactions, tables)) == exported

    record, = parse(mimedb._raw_reactions, tables, exported_only = False)

    assert [p['mime_id'] for p in record['participants']] == [
        None if metabolite in (99, None) else f'MET{metabolite}'
        for metabolite in participants
    ]


@pytest.mark.parametrize('microbe', [2, 3])
def test_unexported_enzyme_microbe(parse, microbe):

    tables = reaction_tables(
        enzymes = [
            {'protein_id': 1, 'microbe_id': microbe, 'species_type': 'Microbe'},
            {'enzyme_id': 'EC 1.1.1.1', 'microbe_id': microbe},
        ],
    )

    def enzymes(**kwargs):

        record, = parse(mimedb._raw_reactions, tables, **kwargs)

        return record['enzymes']

    blanked = enzymes()
    assert [e['uniprot_id'] for e in blanked] == ['P1', None]
    assert [e['enzyme_id'] for e in blanked] == [None, 'EC 1.1.1.1']
    assert blanked[0]['species_type'] == 'Microbe'
    assert all(
        e[key] is None
        for e in blanked
        for key in ('microbe_mime_id', 'microbe_name', 'microbe_ncbi_tax_id')
    )

    unfiltered = enzymes(exported_only = False)
    assert [e['microbe_mime_id'] for e in unfiltered] == [f'MIC{microbe}'] * 2


@pytest.mark.parametrize('exported_only', [True, False])
@pytest.mark.parametrize(
    'enzyme, usable',
    [
        ({'protein_id': 1}, True),
        ({'enzyme_id': 'EC 1.1.1.1'}, True),
        ({'enzyme_name': 'oxidase'}, True),
        ({'microbe_id': 1, 'species_type': 'Microbe'}, False),
        ({'enzyme_id': '', 'enzyme_name': ' \t'}, False),
        # This protein doesn't exist.
        ({'protein_id': 99}, False),
    ],
)
def test_usable_enzyme(parse, enzyme, usable, exported_only):

    records = parse(
        mimedb._raw_reactions,
        reaction_tables(enzymes = [enzyme]),
        exported_only = exported_only,
    )
    assert len(records) == usable

    # Next to a usable one, the reaction is kept, but not the blank entry.
    record, = parse(
        mimedb._raw_reactions,
        reaction_tables(enzymes = [enzyme, {'protein_id': 2}]),
        exported_only = exported_only,
    )
    assert len(record['enzymes']) == usable + 1


def test_reaction_without_enzyme_rows(parse):

    tables = reaction_tables(enzymes = ())

    assert parse(mimedb._raw_reactions, tables) == []
    assert parse(mimedb._raw_reactions, tables, exported_only = False) == []


def test_enzymes_are_deduplicated(parse):

    tables = reaction_tables(
        enzymes = [
            {'protein_id': 1, 'microbe_id': 1},
            {'protein_id': 1, 'microbe_id': 1, 'enzyme_name': 'again'},
            {'protein_id': 1, 'microbe_id': 4},
            {'protein_id': 2, 'microbe_id': 1},
            # The same once their microbes are removed.
            {'protein_id': 1, 'microbe_id': 2},
            {'protein_id': 1, 'microbe_id': 3},
            # No protein: different enzymes, except the last one.
            {'enzyme_id': 'E1', 'microbe_id': 1},
            {'enzyme_id': 'E2', 'microbe_id': 1},
            {'enzyme_id': 'E1', 'enzyme_name': 'name', 'microbe_id': 1},
            {'enzyme_id': 'E1', 'microbe_id': 4},
            {'enzyme_id': 'E1', 'microbe_id': 1},
        ],
    )

    def keys(**kwargs):

        record, = parse(mimedb._raw_reactions, tables, **kwargs)

        return [
            (
                e['uniprot_id'],
                e['enzyme_id'],
                e['enzyme_name'],
                e['microbe_mime_id'],
            )
            for e in record['enzymes']
        ]

    without_protein = [
        (None, 'E1', None, 'MIC1'),
        (None, 'E2', None, 'MIC1'),
        (None, 'E1', 'name', 'MIC1'),
        (None, 'E1', None, 'MIC4'),
    ]
    assert keys() == [
        ('P1', None, None, 'MIC1'),
        ('P1', None, None, 'MIC4'),
        ('P2', None, None, 'MIC1'),
        ('P1', None, None, None),
        *without_protein,
    ]
    assert keys(exported_only = False) == [
        ('P1', None, None, 'MIC1'),
        ('P1', None, None, 'MIC4'),
        ('P2', None, None, 'MIC1'),
        ('P1', None, None, 'MIC2'),
        ('P1', None, None, 'MIC3'),
        *without_protein,
    ]


def test_participants_are_not_multiplied(parse):

    tables = reaction_tables(
        participants = (4, 1, 4),
        enzymes = [{'protein_id': 1}, {'protein_id': 2}],
    )
    # Rows of a reaction that doesn't exist, and of none.
    tables['reaction_enzymes'] += [
        {'id': 8, 'reaction_id': 99, 'protein_id': 1},
        {'id': 9, 'reaction_id': None, 'protein_id': 1},
    ]

    record, = parse(mimedb._raw_reactions, tables)

    assert [p['mime_id'] for p in record['participants']] == [
        'MET4',
        'MET1',
        'MET4',
    ]
    assert [e['uniprot_id'] for e in record['enzymes']] == ['P1', 'P2']


@pytest.mark.parametrize(
    'parser, key',
    [
        (mimedb._raw_microbe_metabolite, 'relationship_id'),
        (mimedb._raw_reactions, 'reaction_id'),
    ],
)
def test_order_and_max_records(parse, parser, key):

    ids = (30, 10, 40, 20, 50)
    tables = {
        # The first one by id is not exported, so it isn't counted.
        'microbe_metabolite_relationships': [
            relationship(id_, metabolite = 2 if id_ == 10 else 1)
            for id_ in ids
        ],
        'reactions': [{'id': id_, 'export': int(id_ != 10)} for id_ in ids],
        'reaction_enzymes': [
            {'id': id_, 'reaction_id': id_, 'protein_id': 1}
            for id_ in ids
        ],
    }

    def found(**kwargs):

        return [record[key] for record in parse(parser, tables, **kwargs)]

    assert found() == [20, 30, 40, 50]
    assert found(max_records = 2) == [20, 30]
    assert found(max_records = 0) == []
    assert found(max_records = 99) == [20, 30, 40, 50]
    assert found(exported_only = False) == [10, 20, 30, 40, 50]


@pytest.fixture
def data_dir(monkeypatch, tmp_path):

    path = tmp_path / 'data'
    monkeypatch.setenv(settings.ENV['data_dir'], str(path))
    monkeypatch.delenv(mimedb.DUMP_ENV, raising = False)

    return path


@pytest.mark.parametrize('force_refresh', [False, True])
@pytest.mark.parametrize(
    'local, downloaded, expected',
    [
        (None, 'mimedb_2026-11-06.sql.gz', 'mimedb_2026-11-06'),
        ('other.sql', None, 'other'),
        ('other.sql', 'mimedb_2026-11-06.sql.gz', 'other'),
    ],
)
def test_dump_location(
    monkeypatch,
    data_dir,
    local,
    downloaded,
    expected,
    force_refresh,
):

    calls = []

    def convert(dump_path, sqlite_path, force = False):

        calls.append((dump_path, sqlite_path, force))

        return sqlite_path

    monkeypatch.setattr(mimedb, 'mariadb_to_sqlite', convert)

    if local:

        monkeypatch.setenv(mimedb.DUMP_ENV, f'/dumps/{local}')

    opener = None

    if downloaded:

        opener = SimpleNamespace(path = f'/cache/{downloaded}')

    path = mimedb._sqlite_path(opener, force_refresh)

    assert path == data_dir / 'mimedb' / f'{expected}.sqlite'
    assert calls == [
        (
            f'/dumps/{local}' if local else f'/cache/{downloaded}',
            path,
            force_refresh,
        ),
    ]


def test_no_dump(data_dir):

    with pytest.raises(ValueError, match = mimedb.DUMP_ENV):

        list(mimedb._raw_reactions(None))


def test_from_dump(monkeypatch, data_dir, parse, tmp_path):
    """
    The whole way from a dump gives the same as a database made directly.
    """

    tables = full_tables()
    dump = tmp_path / 'invented.sql'
    write_dump(dump, tables)
    parsers = (mimedb._raw_microbe_metabolite, mimedb._raw_reactions)

    with monkeypatch.context() as context:

        context.setenv(mimedb.DUMP_ENV, str(dump))
        from_dump = [list(parser(None)) for parser in parsers]

    assert (data_dir / 'mimedb' / 'invented.sqlite').exists()
    assert [len(records) for records in from_dump] == [2, 1]
    assert from_dump == [parse(parser, tables) for parser in parsers]
