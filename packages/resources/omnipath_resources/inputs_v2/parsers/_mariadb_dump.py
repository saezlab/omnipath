"""
Converts MariaDB and MySQL dumps to SQLite databases.

Generic: it knows the dialect written by ``mysqldump``, ``mariadb-dump`` and
Sequel Ace, and nothing about the contents of any particular database. The
result is meant to be read only, so whatever matters only for writing (engine,
character set, collation, foreign keys, checks, defaults, length limits) is
dropped.

Anything not understood raises ``ValueError``: no statement, row or value is
skipped silently.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Generator
from functools import lru_cache
import gzip
import os
from pathlib import Path
import re
import sqlite3
from typing import IO, NamedTuple
from uuid import uuid4

__all__ = ['mariadb_to_sqlite']


# Characters read at once. Each chunk is extended to the end of its line.
_CHUNK = 1 << 20

# An INSERT header can not be longer than this: at most 4096 column names.
_MAX_HEADER = 1 << 21

_AFFINITY = {
    mysql_type: affinity
    for affinity, mysql_types in {
        'INTEGER': (
            'tinyint smallint mediumint int integer bigint bool boolean bit '
            'year'
        ),
        'REAL': 'decimal dec numeric fixed float double real',
        'TEXT': (
            'char varchar tinytext text mediumtext longtext json enum set '
            'date datetime timestamp time uuid inet4 inet6'
        ),
        'BLOB': (
            'binary varbinary tinyblob blob mediumblob longblob vector '
            'geometry point linestring polygon multipoint multilinestring '
            'multipolygon geometrycollection geomcollection'
        ),
    }.items()
    for mysql_type in mysql_types.split()
}

_ESCAPES = {
    "''": "'",
    r'\0': '\0',
    r'\b': '\b',
    r'\n': '\n',
    r'\r': '\r',
    r'\t': '\t',
    r'\Z': '\x1a',
    # these two keep the backslash, it matters only in LIKE patterns
    r'\%': r'\%',
    r'\_': r'\_',
}

_STRING = r"'[^'\\]*(?:(?:\\.|'')[^'\\]*)*'"
_IDENT = r'(?:`(?:[^`]|``)+`|[0-9A-Za-z_$]+)'
_VALUE = (
    rf'{_STRING}|NULL|'
    r'[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?|'
    rf'(?:_binary|_utf8(?:mb[34])?)[ ]*{_STRING}|'
    r"(?:_binary[ ]+)?(?:0x[0-9A-Fa-f]+|0b[01]+|"
    r"[xX]'(?:[0-9A-Fa-f]{2})*'|[bB]'[01]*')"
)

_RE_ESCAPE = re.compile(r"\\.|''", re.DOTALL)
_RE_PREFIX = re.compile(r'_\w+ *')
_RE_SPACE = re.compile(r'\s*')
_RE_BLANK = re.compile(r'[ \t\r\n;]*')
_RE_LINE_COMMENT = re.compile(r'(?:#|--(?=\s|\Z))[^\n]*')
_RE_IDENT = re.compile(_IDENT)

# Finds the next character which matters outside of strings, quoted names and
# comments. An opening quote or comment is matched on its own only if the
# closing one is not in the text.
_RE_LEXER = re.compile(
    rf'{_STRING}|"[^"\\]*(?:(?:\\.|"")[^"\\]*)*"|`[^`]*`|'
    r'/\*.*?\*/|(?:#|--(?=\s))[^\n]*|'
    r"""(?P<open>['"`]|/\*)|(?P<mark>[(),;])""",
    re.DOTALL,
)
_RE_INSERT = re.compile(
    rf'INSERT\s+(?:IGNORE\s+)?INTO\s+(?P<table>{_IDENT})\s*'
    rf'(?:\(\s*(?P<columns>{_IDENT}(?:\s*,\s*{_IDENT})*)\s*\)\s*)?'
    r'VALUES\s*',
    re.IGNORECASE,
)
_RE_CREATE = re.compile(
    rf'CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?P<table>{_IDENT})\s*'
    r'(?=\()',
    re.IGNORECASE,
)
_RE_IRRELEVANT = re.compile(
    r'(?:SET|LOCK|UNLOCK|DROP|USE|BEGIN|COMMIT|START\s+TRANSACTION|'
    r'CREATE\s+(?:DATABASE|SCHEMA)|'
    rf'ALTER\s+TABLE\s+{_IDENT}\s+(?:DISABLE|ENABLE)\s+KEYS)\b',
    re.IGNORECASE,
)
_RE_DELIMITER = re.compile(r'DELIMITER[ \t]+(\S+)[^\n]*', re.IGNORECASE)
_RE_DELIMITER_RESET = re.compile(r'^DELIMITER[ \t]+;', re.I | re.MULTILINE)
_RE_HIDDEN_ROWS = re.compile(r'/\*M?!\d*\s*(?:INSERT|REPLACE)\b', re.I)
_RE_SET_NAMES = re.compile(r"\bSET\s+NAMES\s+'?(\w+)", re.IGNORECASE)
_RE_SETTING_SAVED = re.compile(r'@(OLD_\w+)\s*=', re.IGNORECASE)
_RE_SETTING_RESTORED = re.compile(r'=\s*@(OLD_\w+)', re.IGNORECASE)

_RE_CONSTRAINT = re.compile(
    rf'CONSTRAINT\b(?:\s+(?!(?:PRIMARY|UNIQUE|FOREIGN|CHECK)\b){_IDENT})?\s*',
    re.IGNORECASE,
)
_RE_IGNORED_ITEM = re.compile(
    r'(?:FULLTEXT|SPATIAL|VECTOR|FOREIGN\s+KEY|CHECK)\b',
    re.IGNORECASE,
)
_RE_KEY = re.compile(
    r'(?P<kind>PRIMARY\s+KEY|UNIQUE(?:\s+(?:KEY|INDEX))?|KEY|INDEX)\b\s*'
    rf'(?!USING\b)(?P<name>{_IDENT})?\s*(?:USING\s+\w+\s*)?'
    r'\((?P<parts>.*)\)',
    re.IGNORECASE | re.DOTALL,
)
_RE_KEY_PART = re.compile(
    rf'({_IDENT})\s*(?:\(\s*\d+\s*\))?\s*(?:ASC|DESC)?',
    re.IGNORECASE,
)
_RE_COLUMN = re.compile(rf'(?P<name>{_IDENT})\s+(?P<type>\w+)(?P<rest>.*)', re.S)
_RE_PARENTHESES = re.compile(r'\([^()]*\)')
_RE_NOT_NULL = re.compile(r'\bNOT\s+NULL\b', re.IGNORECASE)


class _Key(NamedTuple):

    name: str
    columns: list[str]
    unique: bool


class _Table(NamedTuple):

    name: str
    columns: dict[str, str]
    not_null: set[str]
    primary: list[str]
    keys: list[_Key]


def mariadb_to_sqlite(
    dump_path: Path | str,
    sqlite_path: Path | str,
    force: bool = False,
) -> Path:
    """
    Converts a MariaDB or MySQL dump to an SQLite database.

    The conversion runs only if the SQLite file is missing, older than the
    dump, or ``force`` is set. The database is built in a temporary file next
    to its final place, and renamed only when it is complete. Processes
    converting the same dump at the same time work in separate files; the one
    finishing last provides the final file, and readers see a complete
    database at any time.

    ``PRIMARY KEY`` is kept, and each ``KEY`` and ``UNIQUE KEY`` becomes an
    index named ``<table>__<key>``. Prefix keys index the whole column.
    ``FULLTEXT``, ``SPATIAL`` and expression keys are left out, they have no
    equivalent among the ordinary SQLite indexes. Unique keys stay unique:
    values that are distinct under a MySQL collation are distinct also
    byte by byte, which is how SQLite compares them. The exception is a key
    with a ``REAL`` column: distinct decimals might become the same float, so
    this key is created as non-unique.

    The number of rows in each table is verified, see ``_count_tuples``.

    Args:
        dump_path: Path to the dump, plain or gzipped, in UTF-8.
        sqlite_path: Path to the SQLite database to create.
        force: Convert even if the SQLite file is up to date.

    Returns:
        Path to the SQLite database.

    Raises:
        ValueError: The dump is malformed, truncated, or contains something
            this converter does not support.
        EOFError: The gzip stream is truncated.
    """

    dump_path = Path(dump_path)
    sqlite_path = Path(sqlite_path)
    before = dump_path.stat()

    if (
        not force and
        sqlite_path.exists() and
        sqlite_path.stat().st_mtime_ns >= before.st_mtime_ns
    ):

        return sqlite_path

    sqlite_path.parent.mkdir(parents = True, exist_ok = True)
    temp_path = sqlite_path.with_name(f'.{sqlite_path.name}.{uuid4().hex}.tmp')

    try:

        _convert(dump_path, temp_path)
        after = dump_path.stat()

        if (
            (before.st_mtime_ns, before.st_size) !=
            (after.st_mtime_ns, after.st_size)
        ):

            raise ValueError(f'Dump changed during conversion: {dump_path}')

        # SQLite does not sync here, and a rename must not outrun the data
        with open(temp_path, 'rb+') as handle:

            os.fsync(handle.fileno())

        os.replace(temp_path, sqlite_path)

    finally:

        temp_path.unlink(missing_ok = True)

    return sqlite_path


def _convert(dump_path: Path, sqlite_path: Path) -> None:
    """
    Writes the contents of a dump into a new SQLite file.
    """

    connection = sqlite3.connect(sqlite_path, isolation_level = None)

    try:

        # The file is thrown away on any failure, no need for a rollback
        connection.execute('PRAGMA journal_mode = OFF')
        connection.execute('PRAGMA synchronous = OFF')
        connection.execute('BEGIN')

        with _open_dump(dump_path) as handle:

            dump = _Dump(handle, connection)
            dump.load()

        _check_counts(connection, dump)
        _create_indexes(connection, dump.tables)
        connection.execute('COMMIT')

    finally:

        connection.close()


def _open_dump(path: Path) -> IO[str]:
    """
    Opens a plain or gzipped dump, told apart by the first bytes.

    Bytes invalid in UTF-8 become lone surrogates. In binary columns these are
    turned back to the original bytes; in text columns SQLite refuses them,
    and the conversion fails.
    """

    with open(path, 'rb') as handle:

        gzipped = handle.read(2) == b'\x1f\x8b'

    return (gzip.open if gzipped else open)(
        path,
        'rt',
        encoding = 'utf-8',
        errors = 'surrogateescape',
        newline = '\n',
    )


class _Dump:
    """
    Executes the statements of a dump on an SQLite connection.

    The text is processed in a buffer which always ends at a line end or at
    the end of the file. Hence only strings, quoted names, comments and
    statements can continue in the next chunk, shorter tokens can not.

    Args:
        handle: The dump opened for reading as text.
        connection: Connection to an empty SQLite database.

    Attributes:
        tables: The tables defined in the dump.
        n_tuples: Number of row tuples in the dump for each table.
    """

    def __init__(self, handle: IO[str], connection: sqlite3.Connection):

        self.handle = handle
        self.connection = connection
        self.buffer = ''
        self.pos = 0
        self.tables: dict[str, _Table] = {}
        self.n_tuples: Counter[str] = Counter()
        self.unrestored: set[str] = set()
        self.locked = False


    def load(self) -> None:
        """
        Processes the whole dump.
        """

        while self._seek_statement():

            if _keyword(self, 'INSERT'):

                self._insert()

            elif match := _RE_DELIMITER.match(self.buffer, self.pos):

                self._skip_routines(match)

            else:

                self._execute(self._statement())

        # Dump tools save settings at the start, restore them at the end, and
        # lock the tables while writing. This reveals a dump that was cut
        # between two statements. Without these lines it can not be noticed.
        if self.unrestored or self.locked:

            raise ValueError(
                'Truncated dump: the closing statements are missing.'
            )

        if not self.tables:

            raise ValueError('No tables in the dump.')


    def _more(self) -> bool:
        """
        Drops the processed text and reads more.

        Reads at least as much as the unprocessed text, so a long token that
        is scanned again after each read takes linear time.

        Returns:
            False if there is nothing more to read.
        """

        pending = self.buffer[self.pos:]
        chunk = self.handle.read(max(_CHUNK, len(pending)))

        if chunk and not chunk.endswith('\n'):

            chunk += self.handle.readline()

        self.buffer = pending + chunk
        self.pos = 0

        return bool(chunk)


    def _more_or_fail(self) -> None:

        if not self._more():

            raise ValueError(f'Truncated dump, it ends in: {self._excerpt()}')


    def _excerpt(self) -> str:

        return repr(self.buffer[self.pos:self.pos + 80])


    def _seek_statement(self) -> bool:
        """
        Moves to the start of the next statement.

        Returns:
            False at the end of the dump.
        """

        while True:

            self.pos = _RE_BLANK.match(self.buffer, self.pos).end()

            if self.pos == len(self.buffer):

                if not self._more():

                    return False

            elif match := _RE_LINE_COMMENT.match(self.buffer, self.pos):

                self.pos = match.end()

            elif self.buffer.startswith('/*', self.pos):

                self._comment()

            else:

                return True


    def _comment(self) -> None:
        """
        Processes a block comment, possibly a conditional one.

        Dump tools use conditional comments for session settings, view
        placeholders, and other features we don't need.
        """

        while (end := self.buffer.find('*/', self.pos + 2)) < 0:

            self._more_or_fail()

        if _RE_HIDDEN_ROWS.match(self.buffer, self.pos):

            raise ValueError(f'Rows in a comment: {self._excerpt()}')

        self._settings(self.buffer[self.pos:end])
        self.pos = end + 2


    def _settings(self, text: str) -> None:
        """
        Keeps track of the session settings that matter for us.
        """

        charset = _RE_SET_NAMES.search(text)

        if charset and not charset.group(1).lower().startswith('utf8'):

            raise ValueError(f'Unsupported character set: {charset.group(1)}')

        if 'NO_BACKSLASH_ESCAPES' in text:

            raise ValueError('Unsupported SQL mode: NO_BACKSLASH_ESCAPES')

        self.unrestored.update(_RE_SETTING_SAVED.findall(text))
        self.unrestored.difference_update(_RE_SETTING_RESTORED.findall(text))


    def _skip_routines(self, match: re.Match) -> None:
        """
        Skips triggers and stored routines, up to resetting the delimiter.
        """

        self.pos = match.end()

        if match.group(1) == ';':

            return

        while not (end := _RE_DELIMITER_RESET.search(self.buffer, self.pos)):

            self._more_or_fail()

        self.pos = end.end()


    def _statement(self) -> str:
        """
        Reads a statement up to the semicolon.
        """

        while True:

            for match in _RE_LEXER.finditer(self.buffer, self.pos):

                if match['open']:

                    break

                if match['mark'] == ';':

                    statement = self.buffer[self.pos:match.start()]
                    self.pos = match.end()

                    return statement

            self._more_or_fail()


    def _execute(self, statement: str) -> None:
        """
        Processes any statement apart from INSERT.
        """

        if _RE_CREATE.match(statement):

            table = _table(statement)
            self.connection.execute(_create_table_sql(table))
            self.tables[table.name] = table

        elif match := _RE_IRRELEVANT.match(statement):

            keyword = match.group().upper()

            if keyword in ('LOCK', 'UNLOCK'):

                self.locked = keyword == 'LOCK'

            elif keyword == 'SET':

                self._settings(statement)

        else:

            raise ValueError(f'Unsupported statement: {statement[:80]!r}')


    def _insert(self) -> None:
        """
        Processes an INSERT statement.
        """

        while not (header := _RE_INSERT.match(self.buffer, self.pos)):

            if len(self.buffer) - self.pos > _MAX_HEADER:

                raise ValueError(f'Malformed INSERT: {self._excerpt()}')

            self._more_or_fail()

        name = _unquote(header['table'])

        if name not in self.tables:

            raise ValueError(f'INSERT into an undefined table: {name}')

        table = self.tables[name]
        columns = (
            [_unquote(c) for c in _RE_IDENT.findall(header['columns'])]
            if header['columns'] else
            list(table.columns)
        )

        # We drop the defaults, so a column left out would silently be NULL
        if sorted(columns) != sorted(table.columns):

            raise ValueError(
                f'INSERT into {name} does not list each column once: {columns}'
            )

        self.pos = header.end()
        self.connection.executemany(
            f'INSERT INTO {_quote(name)} ({_quoted_list(columns)}) '
            f'VALUES ({", ".join("?" * len(columns))})',
            self._rows(table, columns),
        )


    def _rows(
        self,
        table: _Table,
        columns: list[str],
    ) -> Generator[list, None, None]:
        """
        Yields the rows of an INSERT statement, starting after VALUES.
        """

        affinities = [table.columns[column] for column in columns]
        blobs = [i for i, a in enumerate(affinities) if a == 'BLOB']
        match_row = _row_regex(len(columns)).match
        start = self.pos
        last = False

        while not last:

            match = match_row(self.buffer, self.pos)

            if not match:

                if self._row_is_complete():

                    raise ValueError(
                        f'Malformed row in {table.name}: {self._excerpt()}'
                    )

                self.n_tuples[table.name] += _count_tuples(
                    self.buffer[start:self.pos]
                )
                self._more_or_fail()
                start = 0

                continue

            *tokens, separator = match.groups()
            self.pos = match.end()
            last = separator == ';'

            # The common cases are inline for speed: 18 digits always fit in
            # 64 bits, and strings mostly have nothing to unescape.
            row = [
                None
                if token == 'NULL' else
                token[1:-1]
                if (
                    token[0] == "'" and
                    '\\' not in token and
                    token.find("''", 1, -1) < 0
                ) else
                int(token)
                if len(token) < 19 and token.isdecimal() else
                _value(token, affinity)
                for token, affinity in zip(tokens, affinities)
            ]

            for i in blobs:

                if isinstance(row[i], str):

                    row[i] = row[i].encode('utf-8', 'surrogateescape')

            yield row

        self.n_tuples[table.name] += _count_tuples(self.buffer[start:self.pos])


    def _row_is_complete(self) -> bool:
        """
        Tells if the buffer has a whole tuple and something after it.

        If it does, yet the tuple could not be processed, then it is malformed,
        and reading more would not help.
        """

        start = _RE_SPACE.match(self.buffer, self.pos).end()

        if self.buffer[start:start + 1] not in ('', '('):

            return True

        for match in _RE_LEXER.finditer(self.buffer, self.pos):

            if match['open']:

                return False

            if match['mark'] in (')', ';'):

                return bool(self.buffer[match.end():].strip())

        return False


def _keyword(dump: _Dump, keyword: str) -> bool:

    start = dump.pos

    return dump.buffer[start:start + len(keyword)].upper() == keyword


@lru_cache(maxsize = None)
def _row_regex(n_columns: int) -> re.Pattern:
    """
    Regex for a tuple of values, with a group for each, and the separator.
    """

    values = r'\s*,\s*'.join([f'({_VALUE})'] * n_columns)

    return re.compile(rf'\s*\(\s*{values}\s*\)\s*([,;])', re.DOTALL)


def _value(token: str, affinity: str) -> str | int | float | bytes | None:
    """
    Converts a literal to the value to be stored.

    Args:
        token: A literal, as matched by ``_VALUE``.
        affinity: Type of the SQLite column. Numbers without quotes in
            ``TEXT`` columns are kept as they are written.
    """

    token = _RE_PREFIX.sub('', token, count = 1) if token[0] == '_' else token

    if token[0] == "'":

        return _RE_ESCAPE.sub(_unescape, token[1:-1])

    prefix = token[:2].lower()

    if prefix in ('0x', "x'", '0b', "b'"):

        return _bits(token[2:].rstrip("'"), 'x' in prefix, affinity)

    if affinity == 'TEXT':

        return token

    if affinity == 'REAL' or not token.lstrip('+-').isdecimal():

        return float(token)

    number = int(token)

    if not -(1 << 63) <= number < 1 << 63:

        raise ValueError(f'Integer does not fit in 64 bits: {token}')

    return number


def _unescape(match: re.Match) -> str:

    escape = match.group()

    return _ESCAPES.get(escape, escape[1])


def _bits(digits: str, is_hex: bool, affinity: str) -> str | int | bytes:
    """
    Converts the digits of a hexadecimal or bit literal.

    MySQL handles these as numbers or as byte strings, depending on the
    context, here on the column.
    """

    number = int(digits or '0', 16 if is_hex else 2)

    if affinity in ('INTEGER', 'REAL'):

        if number >= 1 << 63:

            raise ValueError(f'Integer does not fit in 64 bits: {digits}')

        return number

    n_bytes = -(-len(digits) // (2 if is_hex else 8))
    value = number.to_bytes(n_bytes, 'big')

    return value if affinity == 'BLOB' else value.decode('utf-8')


def _count_tuples(text: str) -> int:
    """
    Counts the row tuples in a piece of an INSERT statement.

    This is the expected row count in the final check, hence it doesn't use
    anything from the code that processes the rows: no regex and no values.
    It removes the escaped characters, so each remaining quote opens or closes
    a string, and then counts the opening parentheses between the strings.
    The common points are the text itself, and where the statement begins and
    ends.

    It catches rows that were passed over by the row regex, dropped or
    duplicated on the way to SQLite, or replaced by a later row. It does not
    catch a wrong value within a row, nor rows that are missing from the dump;
    signs of truncation are checked in ``_Dump.load``.

    Args:
        text: Whole tuples, starting and ending outside of strings.
    """

    unescaped = text.replace('\\\\', '').replace("\\'", '')

    return ''.join(unescaped.split("'")[::2]).count('(')


def _check_counts(connection: sqlite3.Connection, dump: _Dump) -> None:
    """
    Compares the rows in SQLite to the tuples in the dump, for each table.
    """

    for name in dump.tables:

        query = f'SELECT COUNT(*) FROM {_quote(name)}'
        n_rows = connection.execute(query).fetchone()[0]

        if n_rows != dump.n_tuples[name]:

            raise ValueError(
                f'Row count mismatch in {name}: {dump.n_tuples[name]} in the '
                f'dump, {n_rows} in SQLite.'
            )


def _table(statement: str) -> _Table:
    """
    Processes a CREATE TABLE statement.
    """

    header = _RE_CREATE.match(statement)
    table = _Table(_unquote(header['table']), {}, set(), [], [])

    for item in _items(statement[header.end():]):

        constraint = _RE_CONSTRAINT.match(item)
        item = item[constraint.end():] if constraint else item

        if _RE_IGNORED_ITEM.match(item):

            continue

        if key := _RE_KEY.match(item):

            _add_key(table, key)

        elif column := _RE_COLUMN.match(item):

            _add_column(table, column)

        else:

            raise ValueError(f'Malformed item in {table.name}: {item[:80]!r}')

    if not table.columns:

        raise ValueError(f'No columns in the definition of {table.name}')

    return table


def _items(text: str) -> list[str]:
    """
    Splits the parenthesised part of CREATE TABLE at its top level commas.

    Comments are removed, also the conditional ones. Whatever follows the
    closing parenthesis (the table options) is ignored.
    """

    items = []
    item = ''
    depth = 0
    pos = 0

    for match in _RE_LEXER.finditer(text):

        token = match.group()
        item += text[pos:match.start()]
        pos = match.end()

        if token.startswith(('/*', '#', '--')):

            continue

        depth -= token == ')'

        if depth == 0 and token == ')' or depth == 1 and token == ',':

            items.append(item.strip())
            item = ''

            if depth == 0:

                return items

        elif depth or token != '(':

            item += token

        depth += token == '('

    raise ValueError(f'Unbalanced parentheses: {text[:80]!r}')


def _add_key(table: _Table, match: re.Match) -> None:
    """
    Adds a key to a table, except if it is on an expression.
    """

    columns = []

    for part in _items(f'({match["parts"]})'):

        column = _RE_KEY_PART.fullmatch(part)

        if not column:

            return

        columns.append(_unquote(column.group(1)))

    kind = match['kind'].upper()
    name = _unquote(match['name']) if match['name'] else columns[0]

    if kind.startswith('PRIMARY'):

        table.primary.extend(columns)

    else:

        table.keys.append(_Key(name, columns, kind.startswith('UNIQUE')))


def _add_column(table: _Table, match: re.Match) -> None:
    """
    Adds a column to a table.
    """

    name = _unquote(match['name'])
    affinity = _AFFINITY.get(match['type'].lower())

    if not affinity:

        raise ValueError(
            f'Unsupported type in {table.name}.{name}: {match["type"]}'
        )

    table.columns[name] = affinity

    # Comments, defaults and checks may also contain NOT NULL
    attributes = _RE_LEXER.sub(
        lambda m: m['mark'] or '',
        match['rest'],
    )

    while '(' in attributes:

        attributes, n_removed = _RE_PARENTHESES.subn(' ', attributes)

        if not n_removed:

            raise ValueError(f'Malformed column: {table.name}.{name}')

    if _RE_NOT_NULL.search(attributes):

        table.not_null.add(name)


def _is_exact(table: _Table, columns: list[str]) -> bool:
    """
    Tells if distinct values are surely distinct also in SQLite.
    """

    return all(table.columns.get(column) != 'REAL' for column in columns)


def _create_table_sql(table: _Table) -> str:

    items = [
        f'{_quote(column)} {affinity}' +
        (' NOT NULL' if column in table.not_null else '')
        for column, affinity in table.columns.items()
    ]

    if table.primary and _is_exact(table, table.primary):

        items.append(f'PRIMARY KEY ({_quoted_list(table.primary)})')

    return f'CREATE TABLE {_quote(table.name)} ({", ".join(items)})'


def _create_indexes(
    connection: sqlite3.Connection,
    tables: dict[str, _Table],
) -> None:
    """
    Creates the indexes of all tables.

    In SQLite, indexes and tables share one case insensitive namespace, while
    in MySQL key names are unique only within a table. We prefix them by the
    table, and number those that still collide.
    """

    used = {name.lower() for name in tables}

    for table in tables.values():

        keys = list(table.keys)

        if table.primary and not _is_exact(table, table.primary):

            keys.append(_Key('PRIMARY', table.primary, False))

        for key in keys:

            base = name = f'{table.name}__{key.name}'
            i = 1

            while name.lower() in used:

                i += 1
                name = f'{base}_{i}'

            used.add(name.lower())
            unique = key.unique and _is_exact(table, key.columns)
            connection.execute(
                f'CREATE {"UNIQUE " if unique else ""}INDEX {_quote(name)} '
                f'ON {_quote(table.name)} ({_quoted_list(key.columns)})'
            )


def _unquote(name: str) -> str:
    """
    Removes the MySQL quotes from a name.
    """

    return name[1:-1].replace('``', '`') if name[0] == '`' else name


def _quote(name: str) -> str:
    """
    Quotes a name for SQLite.
    """

    return '"' + name.replace('"', '""') + '"'


def _quoted_list(names: list[str]) -> str:

    return ', '.join(map(_quote, names))
