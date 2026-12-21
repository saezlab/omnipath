"""
Tests for the MariaDB dump to SQLite converter, on small invented dumps.
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import gzip
import multiprocessing
import os
from pathlib import Path
import sqlite3

import pytest

from omnipath_resources.inputs_v2.parsers import _mariadb_dump
from omnipath_resources.inputs_v2.parsers._mariadb_dump import (
    mariadb_to_sqlite,
)

HEADER = '''# Sequel Ace SQL dump
# Host: it's "here" (`tricky`;

/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
SET NAMES utf8mb4;
/*!40111 SET @OLD_SQL_NOTES=@@SQL_NOTES, SQL_NOTES=0 */;

'''

FOOTER = '''
/*!40111 SET SQL_NOTES=@OLD_SQL_NOTES */;
/*!40101 SET CHARACTER_SET_CLIENT=@OLD_CHARACTER_SET_CLIENT */;
'''

FRUITS = '''DROP TABLE IF EXISTS `fruits`;

CREATE TABLE `fruits` (
  `id` bigint(20) NOT NULL AUTO_INCREMENT,
  `name` varchar(255) COLLATE utf8_unicode_ci DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `by_name` (`name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8;

LOCK TABLES `fruits` WRITE;
/*!40000 ALTER TABLE `fruits` DISABLE KEYS */;

INSERT INTO `fruits` (`id`, `name`)
VALUES
\t(1,'apple'),
\t(2,'pear');

INSERT INTO `fruits` (`id`, `name`)
VALUES
\t(3,'plum');

/*!40000 ALTER TABLE `fruits` ENABLE KEYS */;
UNLOCK TABLES;
'''

DUMP = HEADER + FRUITS + FOOTER


def _convert(tmp_path: Path, text: str | bytes, name: str = 'db') -> Path:

    dump = tmp_path / f'{name}.sql'
    dump.write_bytes(text.encode() if isinstance(text, str) else text)

    return mariadb_to_sqlite(dump, tmp_path / f'{name}.sqlite')


def _query(path: Path, query: str) -> list[tuple]:

    connection = sqlite3.connect(path)

    try:

        return connection.execute(query).fetchall()

    finally:

        connection.close()


def _values(tmp_path: Path, mysql_type: str, *literals: str) -> list:
    """
    Values of a column after converting the given literals.
    """

    rows = ',\n'.join(f'({i},{x})' for i, x in enumerate(literals))
    path = _convert(
        tmp_path,
        f'CREATE TABLE `t` (`i` int(11), `v` {mysql_type});\n'
        f'INSERT INTO `t` VALUES {rows};\n',
    )

    return [row[0] for row in _query(path, 'SELECT v FROM t ORDER BY i')]


def _assert_fails(
    tmp_path: Path,
    text: str | bytes,
    match: str | None = None,
    error: type[Exception] = ValueError,
) -> None:
    """
    The conversion fails, and leaves neither a database nor other files.
    """

    with pytest.raises(error, match = match):

        _convert(tmp_path, text)

    assert [path.name for path in tmp_path.iterdir()] == ['db.sql']


@pytest.fixture(params = [1, 7, 1 << 20])
def chunk(request, monkeypatch) -> int:
    """
    Small chunks put a boundary at each line end.
    """

    monkeypatch.setattr(_mariadb_dump, '_CHUNK', request.param)

    return request.param


def test_plain_and_gzip(tmp_path, chunk):

    plain = _convert(tmp_path, DUMP)
    # gzip is recognised by its contents, not by the extension
    gzipped = _convert(tmp_path, gzip.compress(DUMP.encode()), name = 'gz')

    for path in (plain, gzipped):

        assert _query(path, 'SELECT * FROM fruits ORDER BY id') == [
            (1, 'apple'),
            (2, 'pear'),
            (3, 'plum'),
        ]


def test_sql_inside_strings(tmp_path, chunk):

    tricky = [
        'a;b',
        '),(',
        "'),\n\t(9,'",
        '-- no comment\n# neither\n/* nor this',
        '*/',
        '");\nINSERT INTO `t` VALUES (1);\n',
        'CREATE TABLE `x` (`y` int);',
        '\nDELIMITER ;;\n',
        '`"`',
        'NULL',
        ' (((',
    ]
    literals = ["'" + text.replace("'", "\\'") + "'" for text in tricky]

    assert _values(tmp_path, 'text', *literals) == tricky


@pytest.mark.parametrize(
    'literal, expected',
    [
        (r"'\0'", '\0'),
        (r"'\''", "'"),
        (r"'\"'", '"'),
        (r"'\b'", '\b'),
        (r"'\n'", '\n'),
        (r"'\r'", '\r'),
        (r"'\t'", '\t'),
        (r"'\Z'", '\x1a'),
        (r"'\\'", '\\'),
        (r"'\%'", r'\%'),
        (r"'\_'", r'\_'),
        (r"'\x\q'", 'xq'),
        (r"'\\n'", r'\n'),
        (r"'\\\\\''", "\\\\'"),
        ("'\\\n'", '\n'),
        ("''", ''),
        ("''''", "'"),
        ("'a''b'", "a'b"),
        ("'''a'''", "'a'"),
        ("'\\''''", "''"),
        ("'a\r\nb'", 'a\r\nb'),
        ("'é β 😀'", 'é β 😀'),
        ('NULL', None),
        ("'NULL'", 'NULL'),
        ("_binary 'a'", 'a'),
        ("_utf8mb4'a'", 'a'),
        ("X'7B7D'", '{}'),
        ('0xC3A9', 'é'),
        ('1.50', '1.50'),
        ("'007'", '007'),
    ],
)
def test_text_values(tmp_path, literal, expected):

    # the neighbours reveal if the end of the string is found wrong
    assert _values(tmp_path, 'longtext', "'x'", literal, "'y'") == [
        'x',
        expected,
        'y',
    ]


@pytest.mark.parametrize(
    'mysql_type, literal, expected',
    [
        ('tinyint(1)', '0', 0),
        ('int(10) unsigned zerofill', '0000000042', 42),
        ('bigint(20)', '-9223372036854775808', -(1 << 63)),
        ('bigint(20)', '9223372036854775807', (1 << 63) - 1),
        ('int(11)', "'12'", 12),
        ('int(11)', 'NULL', None),
        ('bit(8)', "b'101'", 5),
        ('bit(8)', '0x0F', 15),
        ('bit(8)', '0b11', 3),
        ('decimal(15,5)', '1.50000', 1.5),
        ('decimal(15,5)', '-0.25', -.25),
        ('decimal(15,5)', '3', 3.),
        ('decimal(30,0)', '1' + '0' * 29, 1e29),
        ('float', '1.5e-7', 1.5e-7),
        ('double', '-2E+3', -2000.),
        ('double', '.5', .5),
        ('datetime(6)', "'2020-01-02 03:04:05.000000'",
            '2020-01-02 03:04:05.000000'),
        ("enum('a)','b,c')", "'b,c'", 'b,c'),
        ('json', r"""'{\"a\": \"x\\ny\"}'""", r'{"a": "x\ny"}'),
        ('varbinary(9)', "_binary 'a\\0'", b'a\0'),
        ('blob', "'plain'", b'plain'),
        ('blob', '0xFF00', b'\xff\x00'),
        ('blob', '_binary 0xFF', b'\xff'),
        ('blob', "x''", b''),
        ('blob', "b'111111111'", b'\x01\xff'),
        ('blob', 'NULL', None),
    ],
)
def test_types(tmp_path, mysql_type, literal, expected):

    value, = _values(tmp_path, mysql_type, literal)

    assert value == expected
    assert type(value) is type(expected)


def test_raw_bytes(tmp_path):

    dump = (
        b'CREATE TABLE `t` (`v` %b);\n'
        b"INSERT INTO `t` VALUES (_binary '\xff\xfe\\0\xc3\xa9');\n"
    )
    path = _convert(tmp_path, dump % b'blob', name = 'ok')

    assert _query(path, 'SELECT v FROM t') == [(b'\xff\xfe\0\xc3\xa9',)]

    path.unlink()
    (tmp_path / 'ok.sql').unlink()
    _assert_fails(tmp_path, dump % b'text')


def test_schema(tmp_path):

    path = _convert(
        tmp_path,
        '''
        CREATE TABLE IF NOT EXISTS `odd ``name``` (
          `order` varchar(50) CHARACTER SET utf8mb4 NOT NULL DEFAULT 'a,(b',
          `key` int(11) NOT NULL DEFAULT 0 COMMENT 'x; it''s NOT (NULL, `y`',
          `constraint` text DEFAULT NULL COMMENT 'is NOT NULL',
          `KEY name` json DEFAULT NULL CHECK (json_valid(`KEY name`)),
          `checked` int(11) DEFAULT NULL CHECK (`checked` IS NOT NULL),
          `t` timestamp NOT NULL DEFAULT current_timestamp()
            ON UPDATE current_timestamp(),
          `price` decimal(10,2) DEFAULT 1.50,
          `hidden` int(11) /*!80023 INVISIBLE */,
          PRIMARY KEY (`order`,`key`) USING BTREE,
          UNIQUE KEY `uniq` (`key`,`constraint`(20) DESC) COMMENT 'a)b',
          UNIQUE KEY `uniq_price` (`price`),
          KEY `prefix` (`constraint`(10)),
          KEY `expression` ((lower(`constraint`))),
          FULLTEXT KEY `words` (`constraint`) /*!50100 WITH PARSER `ngram` */,
          SPATIAL KEY `place` (`constraint`),
          CONSTRAINT `fk` FOREIGN KEY (`key`) REFERENCES `gone` (`id`)
            ON DELETE CASCADE ON UPDATE SET NULL,
          CONSTRAINT `positive` CHECK (`key` > 0)
        ) ENGINE=InnoDB AUTO_INCREMENT=7 COMMENT='one; two'
        /*!50100 PARTITION BY HASH (`key`) */;
        INSERT INTO `odd ``name``` VALUES
        ('a',1,'b','{}',NULL,'2020-01-01 00:00:00',1.5,NULL);
        ''',
    )
    columns = _query(path, 'PRAGMA table_info("odd `name`")')

    assert [column[1:4] + column[5:] for column in columns] == [
        ('order', 'TEXT', 1, 1),
        ('key', 'INTEGER', 1, 2),
        ('constraint', 'TEXT', 0, 0),
        ('KEY name', 'TEXT', 0, 0),
        ('checked', 'INTEGER', 0, 0),
        ('t', 'TEXT', 1, 0),
        ('price', 'REAL', 0, 0),
        ('hidden', 'INTEGER', 0, 0),
    ]

    indexes = {
        name: (
            unique,
            [row[2] for row in _query(path, f'PRAGMA index_info("{name}")')],
        )
        for _, name, unique, origin, _ in
        _query(path, 'PRAGMA index_list("odd `name`")')
        if origin == 'c'
    }

    assert indexes == {
        'odd `name`__uniq': (1, ['key', 'constraint']),
        'odd `name`__uniq_price': (0, ['price']),
        'odd `name`__prefix': (0, ['constraint']),
    }


def test_index_names_do_not_collide(tmp_path):

    path = _convert(
        tmp_path,
        '''
        CREATE TABLE `a` (`x` int, KEY `x` (`x`), KEY `b__x` (`x`));
        CREATE TABLE `a__b` (`x` int, KEY `x` (`x`));
        CREATE TABLE `a__x` (`x` int, KEY `x` (`x`));
        ''',
    )
    query = "SELECT tbl_name, name FROM sqlite_master WHERE type = 'index'"

    assert sorted(_query(path, query)) == [
        ('a', 'a__b__x'),
        ('a', 'a__x_2'),
        ('a__b', 'a__b__x_2'),
        ('a__x', 'a__x__x'),
    ]


def test_unique_key(tmp_path):

    table = '''
        CREATE TABLE `t` (`v` varchar(9), UNIQUE KEY `v` (`v`));
        INSERT INTO `t` VALUES
    '''
    path = _convert(tmp_path, table + "('a'),('A'),(NULL),(NULL);", 'ok')

    assert _query(path, 'SELECT COUNT(*) FROM t') == [(4,)]

    path.unlink()
    (tmp_path / 'ok.sql').unlink()
    _assert_fails(
        tmp_path,
        table + "('a'),('a');",
        error = sqlite3.IntegrityError,
    )


def test_mysqldump_layout(tmp_path, chunk):
    """
    One line per INSERT, no column names, views and triggers in between.
    """

    path = _convert(
        tmp_path,
        '''/*M!999999\\- enable the sandbox mode */
-- MariaDB dump 10.19
--
/*!40101 SET NAMES utf8mb4 */;
/*!40014 SET @OLD_UNIQUE_CHECKS=@@UNIQUE_CHECKS, UNIQUE_CHECKS=0 */;
CREATE DATABASE /*!32312 IF NOT EXISTS*/ `shop`;
USE `shop`;
/*!50001 CREATE VIEW `v` AS SELECT 1 AS `id` */;
CREATE TABLE `t` (
  `id` int(11) NOT NULL,
  `a (b)` text DEFAULT NULL
);
INSERT INTO `t` VALUES (1,'x'),(2,'y;'), (3, NULL);
DELIMITER ;;
/*!50003 CREATE*/ /*!50003 TRIGGER `tr` BEFORE INSERT ON `t` FOR EACH ROW
BEGIN SET NEW.id = 1; INSERT INTO `log` VALUES (1); END */;;
DELIMITER ;
INSERT IGNORE INTO `t` (`a (b)`, `id`) VALUES ('z',4);
/*!40014 SET UNIQUE_CHECKS=@OLD_UNIQUE_CHECKS */;
-- Dump completed''',
    )

    assert _query(path, 'SELECT * FROM t') == [
        (1, 'x'),
        (2, 'y;'),
        (3, None),
        (4, 'z'),
    ]


@pytest.mark.parametrize(
    'rows',
    [
        "(1,'a'),(2)",
        "(1,'a'),(2,'b','c')",
        "(1,'a'),,(2,'b')",
        "(1,'a') (2,'b')",
        "(1,'a'),(2,b)",
        "(1,'a'),(2,'b'x)",
        "(1,'a'),(2,now())",
        "(1,'a'),(1-2,'b')",
        "(1,'a'),(2,X'ABC')",
        "(1,'a'),(,'b')",
        "(1,'a'),junk(2,'b')",
        "(1,'a') ON DUPLICATE KEY UPDATE `i` = 1",
        "(1,'a'),",
    ],
)
def test_malformed_rows(tmp_path, rows):

    _assert_fails(
        tmp_path,
        f'CREATE TABLE `t` (`i` int, `v` text);\nINSERT INTO `t` VALUES {rows};'
        "\nINSERT INTO `t` VALUES (3,'c');\n",
        match = 'Malformed row',
    )


@pytest.mark.parametrize(
    'text, match',
    [
        ('', 'No tables'),
        ('<html><body>Not found;</body></html>', 'Unsupported statement'),
        ('CREATE TABLE `t` (`v` sometype);', 'Unsupported type'),
        ('CREATE TABLE `t` (PRIMARY KEY (`v`));', 'No columns'),
        ('CREATE TABLE `t` (`v` int;', 'Unbalanced'),
        ('INSERT INTO `t` VALUES (1);', 'undefined table'),
        ('REPLACE INTO `t` VALUES (1);', 'Unsupported statement'),
        ('ALTER TABLE `t` ADD KEY (`v`);', 'Unsupported statement'),
        ('/*!40000 INSERT INTO `t` VALUES (1) */;', 'Rows in a comment'),
        ('SET NAMES latin1;', 'character set'),
        ("SET SQL_MODE='NO_BACKSLASH_ESCAPES';", 'SQL mode'),
        (
            'CREATE TABLE `t` (`a` int, `b` int DEFAULT 5);'
            'INSERT INTO `t` (`a`) VALUES (1);',
            'does not list each column',
        ),
        (
            'CREATE TABLE `t` (`a` bigint unsigned);'
            'INSERT INTO `t` VALUES (18446744073709551615);',
            '64 bits',
        ),
    ],
)
def test_unsupported(tmp_path, text, match):

    _assert_fails(tmp_path, text, match = match)


def test_truncated_anywhere(tmp_path):
    """
    Whatever is cut from the end, the result is never a partial database.
    """

    complete = DUMP.rstrip()
    # only the semicolon and the end of the last comment can be spared
    end = len(complete) - len(' */;')
    dump = tmp_path / 'db.sql'

    for length in range(end):

        dump.write_text(complete[:length])

        with pytest.raises(ValueError):

            mariadb_to_sqlite(dump, tmp_path / 'db.sqlite')

        assert [path.name for path in tmp_path.iterdir()] == ['db.sql']


@pytest.mark.parametrize('keep', [.3, .9, -8, -1])
def test_truncated_gzip(tmp_path, keep):

    data = gzip.compress(DUMP.encode())
    n = keep if keep < 0 else int(len(data) * keep)

    _assert_fails(tmp_path, data[:n], error = EOFError)


@pytest.mark.parametrize('broken', ['lost', 'duplicated'])
def test_row_count_check(tmp_path, monkeypatch, broken):
    """
    The expected counts do not come from the code producing the rows.
    """

    original = _mariadb_dump._Dump._rows

    def _rows(self, table, columns):

        for row in original(self, table, columns):

            if row[1] != 'pear':

                yield row

            elif broken == 'duplicated':

                yield from (row, [99, 'pear'])

    monkeypatch.setattr(_mariadb_dump._Dump, '_rows', _rows)
    _assert_fails(tmp_path, DUMP, match = 'Row count mismatch in fruits: 3')


def test_rebuild(tmp_path):

    path = _convert(tmp_path, DUMP)
    dump = tmp_path / 'db.sql'
    dump.write_text(DUMP.replace('apple', 'quince'))
    built = path.stat().st_mtime

    def first() -> str:

        mariadb_to_sqlite(str(dump), str(path))

        return _query(path, 'SELECT name FROM fruits WHERE id = 1')[0][0]

    os.utime(dump, (built - 9, built - 9))
    assert first() == 'apple'

    os.utime(dump, (built + 9, built + 9))
    assert first() == 'quince'

    dump.write_text(DUMP)
    os.utime(dump, (built - 9, built - 9))
    mariadb_to_sqlite(dump, path, force = True)
    assert first() == 'apple'


def test_failed_rebuild_keeps_the_old(tmp_path):

    path = _convert(tmp_path, DUMP)
    dump = tmp_path / 'db.sql'
    dump.write_text(DUMP[:-60])

    with pytest.raises(ValueError, match = 'Truncated'):

        mariadb_to_sqlite(dump, path, force = True)

    assert _query(path, 'SELECT COUNT(*) FROM fruits') == [(3,)]
    assert sorted(p.name for p in tmp_path.iterdir()) == ['db.sql', 'db.sqlite']


def test_dump_changes_during_conversion(tmp_path, monkeypatch):

    original = _mariadb_dump._convert

    def _convert_and_touch(dump_path, sqlite_path):

        original(dump_path, sqlite_path)

        with open(dump_path, 'a') as handle:

            handle.write('-- more\n')

    monkeypatch.setattr(_mariadb_dump, '_convert', _convert_and_touch)
    _assert_fails(tmp_path, DUMP, match = 'changed during')


def test_missing_dump(tmp_path):

    with pytest.raises(FileNotFoundError):

        mariadb_to_sqlite(tmp_path / 'none.sql', tmp_path / 'new' / 'x.sqlite')


def test_concurrent_conversions(tmp_path):

    rows = ',\n'.join(f"({i},'name {i}')" for i in range(4, 50000))
    dump = tmp_path / 'db.sql'
    dump.write_text(DUMP.replace("(3,'plum')", f"(3,'plum'),\n{rows}"))
    # the directory does not exist yet
    path = tmp_path / 'cache' / 'db.sqlite'

    with ProcessPoolExecutor(
        max_workers = 3,
        mp_context = multiprocessing.get_context('spawn'),
    ) as pool:

        futures = [
            pool.submit(mariadb_to_sqlite, dump, path, True)
            for _ in range(6)
        ]

        assert {future.result() for future in futures} == {path}

    assert [p.name for p in path.parent.iterdir()] == ['db.sqlite']
    assert _query(path, 'SELECT COUNT(*) FROM fruits') == [(49999,)]
    assert _query(path, 'PRAGMA integrity_check') == [('ok',)]
