"""MySQL 5.7+ storage adapter for the application's SQLite-shaped SQL API."""
import hashlib
import json
import os
import re
import socket
import sqlite3
import ssl
import stat
from contextlib import suppress


WRITE_LOCK_TABLE = "app_write_lock"
JSON_DEFAULT_COLUMNS = {"rules": "state", "plans": "checks"}


def backend():
    selected = os.environ.get("AI_STOCK_DB_BACKEND", "sqlite").strip().lower()
    if selected not in ("sqlite", "mysql"):
        raise ValueError("AI_STOCK_DB_BACKEND must be sqlite or mysql")
    return selected


def _private_file(filename):
    if os.name == "posix" and stat.S_IMODE(os.stat(filename).st_mode) & 0o077:
        raise ValueError("MySQL credential files must only be accessible to their owner (0600)")


def settings():
    filename = os.environ.get("AI_STOCK_DB_CONFIG")
    if not filename:
        raise ValueError("MySQL requires AI_STOCK_DB_CONFIG")
    try:
        _private_file(filename)
        with open(filename, encoding="utf-8") as source:
            config = json.load(source)
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError("Cannot read the private MySQL JSON configuration") from error
    allowed = {"host", "port", "database", "user", "password", "password_file",
               "connect_timeout", "read_timeout", "write_timeout", "ssl_ca", "ssl_cert", "ssl_key",
               "ssl_server_name"}
    if not isinstance(config, dict) or set(config) - allowed:
        raise ValueError("Invalid MySQL configuration fields")
    for name in ("host", "database", "user"):
        value = config.get(name)
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise ValueError("MySQL requires a valid " + name)
    if "://" in config["host"] or "@" in config["host"]:
        raise ValueError("MySQL host must be a hostname or address")
    if len(config["database"]) > 64:
        raise ValueError("MySQL database name is too long")
    port = config.get("port", 3306)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("MySQL port must be between 1 and 65535")
    if ("password" in config) == ("password_file" in config):
        raise ValueError("Provide exactly one MySQL password or password_file")
    root = os.path.dirname(os.path.abspath(filename))
    password = config.get("password")
    if "password_file" in config:
        password_file = config["password_file"]
        if not isinstance(password_file, str) or not password_file:
            raise ValueError("Invalid MySQL password_file")
        password_file = os.path.join(root, password_file)
        try:
            _private_file(password_file)
            with open(password_file, encoding="utf-8") as source:
                password = source.read().rstrip("\r\n")
        except OSError as error:
            raise ValueError("Cannot read the private MySQL password file") from error
    if not isinstance(password, str) or not password:
        raise ValueError("MySQL password must be a nonempty string")
    options = {name: config[name] for name in ("host", "database", "user")}
    options.update(port=port, password=password, charset="utf8mb4", autocommit=True)
    for name in ("connect_timeout", "read_timeout", "write_timeout"):
        value = config.get(name, 30)
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 300:
            raise ValueError("Invalid MySQL " + name)
        options[name] = value
    if "ssl_server_name" in config:
        name = config["ssl_server_name"]
        if not config.get("ssl_ca"):
            raise ValueError("MySQL ssl_server_name requires ssl_ca")
        if (not isinstance(name, str) or not 1 <= len(name) <= 253
                or any(not re.fullmatch(r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?", label)
                       for label in name.split("."))):
            raise ValueError("Invalid MySQL ssl_server_name")
        options["ssl_server_name"] = name
    if config.get("ssl_cert") or config.get("ssl_key"):
        if not config.get("ssl_ca") or not config.get("ssl_cert") or not config.get("ssl_key"):
            raise ValueError("MySQL client TLS requires ssl_ca, ssl_cert and ssl_key")
    if config.get("ssl_ca"):
        try:
            context = ssl.create_default_context(cafile=os.path.join(root, config["ssl_ca"]))
            if config.get("ssl_cert"):
                key_file = os.path.join(root, config["ssl_key"])
                _private_file(key_file)
                context.load_cert_chain(os.path.join(root, config["ssl_cert"]), key_file)
        except (OSError, ssl.SSLError, TypeError) as error:
            raise ValueError("Cannot load the MySQL TLS configuration") from error
        options["ssl"] = context
    return options


def _tokens(sql):
    """Keep quoted text and comments opaque while reading SQLite SQL tokens."""
    tokens = []
    position = 0
    while position < len(sql):
        start = position
        character = sql[position]
        if sql.startswith("--", position):
            end = sql.find("\n", position)
            position = len(sql) if end < 0 else end
            kind = "comment"
        elif sql.startswith("/*", position):
            end = sql.find("*/", position + 2)
            if end < 0:
                raise ValueError("Unterminated SQL comment")
            position = end + 2
            kind = "comment"
        elif character in "'\"`":
            quote = character
            position += 1
            while position < len(sql):
                if sql[position] == quote:
                    position += 1
                    if position < len(sql) and sql[position] == quote:
                        position += 1
                        continue
                    break
                position += 1
            else:
                raise ValueError("Unterminated SQL quote")
            kind = "quoted"
        elif character.isalpha() or character == "_":
            position += 1
            while position < len(sql) and (sql[position].isalnum() or sql[position] == "_"):
                position += 1
            kind = "word"
        elif character.isspace():
            position += 1
            while position < len(sql) and sql[position].isspace():
                position += 1
            kind = "space"
        else:
            position += 1
            kind = "punctuation"
        tokens.append([kind, sql[start:position]])
    return tokens


def _json_insert_defaults(tokens):
    """Preserve the two SQLite TEXT defaults that MySQL 5.7 cannot declare."""
    significant = [index for index, (kind, value) in enumerate(tokens)
                   if kind not in ("space", "comment") and value]
    words = [tokens[index][1].upper() for index in significant]
    if not words or words[0] not in ("INSERT", "REPLACE") or "INTO" not in words:
        return
    table_offset = words.index("INTO") + 1
    table = words[table_offset].strip('`"').lower()
    default_column = JSON_DEFAULT_COLUMNS.get(table)
    if default_column is None or words[table_offset + 1:table_offset + 2] != ["("]:
        return
    column_end = words.index(")", table_offset + 2)
    columns = {word.strip('`"').lower() for word in words[table_offset + 2:column_end]}
    if default_column in columns:
        return
    if words[column_end + 1:column_end + 2] != ["VALUES"]:
        raise ValueError("MySQL INSERT omitting state/checks requires an explicit VALUES list")
    row_ends = []
    offset = column_end + 2
    while offset < len(significant) and words[offset] == "(":
        depth = 1
        offset += 1
        while offset < len(significant) and depth:
            kind, value = tokens[significant[offset]]
            if kind == "punctuation" and value == "(":
                depth += 1
            elif kind == "punctuation" and value == ")":
                depth -= 1
            offset += 1
        if depth:
            raise ValueError("Unterminated SQL VALUES list")
        row_ends.append(significant[offset - 1])
        if words[offset:offset + 1] != [","]:
            break
        offset += 1
    if not row_ends:
        raise ValueError("Missing SQL VALUES list")
    tokens[significant[column_end]][1] = ",`" + default_column + "`)"
    for index in row_ends:
        tokens[index][1] = ",'{}')"


def translate_sql(sql, parameters=False):
    tokens = _tokens(sql)
    significant = [index for index, (kind, _) in enumerate(tokens) if kind not in ("space", "comment")]
    words = [tokens[index][1].upper() for index in significant]
    if words[:3] == ["INSERT", "OR", "REPLACE"]:
        tokens[significant[0]][1] = "REPLACE"
        tokens[significant[1]][1] = ""
        tokens[significant[2]][1] = ""
    elif words[:3] == ["INSERT", "OR", "IGNORE"]:
        tokens[significant[1]][1] = ""
    for offset, index in enumerate(significant):
        kind, value = tokens[index]
        upper = value.upper()
        previous = words[offset - 1] if offset else ""
        if kind == "word" and upper in ("KEY", "RANK", "TRIGGER"):
            if upper != "KEY" or previous not in ("PRIMARY", "FOREIGN", "UNIQUE", "DUPLICATE"):
                tokens[index][1] = "`" + value + "`"
        if kind == "word" and upper == "MAX" and words[offset + 1:offset + 2] == ["("]:
            depth = 0
            for next_index in significant[offset + 1:]:
                next_kind, next_value = tokens[next_index]
                if next_kind != "punctuation":
                    continue
                if next_value == "(":
                    depth += 1
                elif next_value == ")":
                    depth -= 1
                    if depth == 0:
                        break
                elif next_value == "," and depth == 1:
                    tokens[index][1] = "GREATEST"
                    break
    _json_insert_defaults(tokens)
    translated = []
    for kind, value in tokens:
        if kind == "punctuation" and value == "?":
            translated.append("%s")
        else:
            translated.append(value.replace("%", "%%") if parameters else value)
    return "".join(translated)


class Result:
    def __init__(self, cursor):
        self.lastrowid = cursor.lastrowid
        self.rowcount = cursor.rowcount
        self.description = cursor.description
        self.rows = list(cursor.fetchall()) if cursor.description else []
        self.position = 0

    def fetchone(self):
        if self.position == len(self.rows):
            return None
        row = self.rows[self.position]
        self.position += 1
        return row

    def fetchall(self):
        rows = self.rows[self.position:]
        self.position = len(self.rows)
        return rows

    def __iter__(self):
        return self

    def __next__(self):
        row = self.fetchone()
        if row is None:
            raise StopIteration
        return row


class Connection:
    def __init__(self, raw_connection):
        self.raw_connection = raw_connection

    def execute(self, sql, args=()):
        parameters = args if args else None
        with self.raw_connection.cursor() as cursor:
            cursor.execute(translate_sql(sql, parameters is not None), parameters)
            return Result(cursor)

    def begin_write(self):
        self.raw_connection.begin()
        with self.raw_connection.cursor() as cursor:
            cursor.execute("SELECT id FROM app_write_lock WHERE id=1 FOR UPDATE")
            if not cursor.fetchone():
                raise RuntimeError("MySQL write lock is missing; initialize the database first")

    def commit(self):
        self.raw_connection.commit()

    def rollback(self):
        self.raw_connection.rollback()

    def close(self):
        self.raw_connection.close()


def connect():
    options = settings()
    try:
        import pymysql
    except ImportError as error:
        raise RuntimeError("MySQL backend requires PyMySQL; install requirements.txt") from error
    server_name = options.pop("ssl_server_name", None)
    if server_name is None:
        raw = pymysql.connect(cursorclass=pymysql.cursors.DictCursor, **options)
    else:
        # PyMySQL uses Connection.host for TLS identity. Its public socket input
        # lets TCP keep the configured destination without changing DNS or TLS.
        destination = options["host"]
        options["host"] = server_name
        raw = None
        transport = None
        try:
            raw = pymysql.Connection(cursorclass=pymysql.cursors.DictCursor,
                                     defer_connect=True, **options)
            transport = socket.create_connection((destination, options["port"]), options["connect_timeout"])
            transport.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            transport.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            raw.connect(sock=transport)
        except BaseException as error:
            if transport is not None:
                with suppress(Exception):
                    transport.close()
            if raw is not None:
                with suppress(Exception):
                    raw.close()
            if isinstance(error, Exception):
                raise RuntimeError("Cannot establish the MySQL TLS connection (" + type(error).__name__ + ")") from None
            raise
    try:
        # SQLite string literals use doubled quotes and retain literal backslashes.
        with raw.cursor() as cursor:
            cursor.execute("SET SESSION sql_mode=CONCAT_WS(',',NULLIF(@@sql_mode,''),"
                           "'NO_BACKSLASH_ESCAPES','STRICT_TRANS_TABLES','NO_AUTO_VALUE_ON_ZERO')")
            cursor.execute("SET SESSION innodb_lock_wait_timeout=30")
        return Connection(raw)
    except BaseException:
        raw.close()
        raise


def _identifier(name):
    return "`" + name.replace("`", "``") + "`"


def schema_definitions(sqlite_schema):
    """Use SQLite's parser to retain the existing table and index definitions."""
    source = sqlite3.connect(":memory:")
    try:
        source.executescript(sqlite_schema)
        source.execute("ALTER TABLE screens ADD COLUMN account TEXT DEFAULT 'paper'")
        source.execute("ALTER TABLE plans ADD COLUMN style TEXT DEFAULT 'swing'")
        tables = source.execute("SELECT name,sql FROM sqlite_master WHERE type='table' AND name!='sqlite_sequence'").fetchall()
        indexed = set()
        indexes = source.execute("SELECT name,tbl_name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL").fetchall()
        index_definitions = []
        for name, table in indexes:
            columns = [row[2] for row in source.execute("PRAGMA index_info(" + _identifier(name) + ")")]
            indexed.update((table, column) for column in columns)
            index_definitions.append((name, table, columns))
        definitions = []
        for table, original_sql in tables:
            columns = source.execute("PRAGMA table_info(" + _identifier(table) + ")").fetchall()
            primary = sorted((row[5], row[1]) for row in columns if row[5])
            declarations = []
            for _, column, sqlite_type, not_null, default, primary_position in columns:
                if sqlite_type == "INTEGER":
                    mysql_type = "BIGINT"
                elif sqlite_type == "REAL":
                    mysql_type = "DOUBLE"
                elif primary_position or (table, column) in indexed:
                    mysql_type = "VARCHAR(512)" if column == "key" else "VARCHAR(64)"
                elif default is not None:
                    mysql_type = "LONGTEXT" if JSON_DEFAULT_COLUMNS.get(table) == column else "VARCHAR(64)"
                else:
                    mysql_type = "LONGTEXT"
                declaration = _identifier(column) + " " + mysql_type
                if not_null or primary_position:
                    declaration += " NOT NULL"
                if primary_position and sqlite_type == "INTEGER" and "AUTOINCREMENT" in original_sql.upper():
                    declaration += " AUTO_INCREMENT"
                if default is not None and JSON_DEFAULT_COLUMNS.get(table) != column:
                    declaration += " DEFAULT " + default
                declarations.append(declaration)
            if primary:
                declarations.append("PRIMARY KEY (" + ",".join(_identifier(column) for _, column in primary) + ")")
            sql = ("CREATE TABLE IF NOT EXISTS " + _identifier(table) + " (" + ",".join(declarations)
                   + ") ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin")
            definitions.append((table, sql))
        return definitions, index_definitions
    finally:
        source.close()


def initialize(connection, sqlite_schema, seed):
    raw = connection.raw_connection
    database = raw.db.decode("utf-8") if isinstance(raw.db, bytes) else raw.db
    lock_name = "stock_schema_" + hashlib.sha256(database.encode("utf-8")).hexdigest()[:40]
    acquired = False
    try:
        with raw.cursor() as cursor:
            cursor.execute("SELECT GET_LOCK(%s,30) AS acquired", (lock_name,))
            acquired = cursor.fetchone()["acquired"] == 1
            if not acquired:
                raise RuntimeError("Timed out waiting for MySQL schema initialization")
            definitions, indexes = schema_definitions(sqlite_schema)
            for _, statement in definitions:
                cursor.execute(statement)
            cursor.execute("CREATE TABLE IF NOT EXISTS app_write_lock (id TINYINT PRIMARY KEY) ENGINE=InnoDB")
            cursor.execute("INSERT IGNORE INTO app_write_lock (id) VALUES (1)")
            for table, column, definition in (("screens", "account", "VARCHAR(64) DEFAULT 'paper'"),
                                              ("plans", "style", "VARCHAR(64) DEFAULT 'swing'")):
                cursor.execute("SHOW COLUMNS FROM " + _identifier(table) + " LIKE %s", (column,))
                if not cursor.fetchone():
                    cursor.execute("ALTER TABLE " + _identifier(table) + " ADD COLUMN " + _identifier(column) + " " + definition)
            for name, table, columns in indexes:
                cursor.execute("SHOW INDEX FROM " + _identifier(table) + " WHERE Key_name=%s", (name,))
                if not cursor.fetchone():
                    cursor.execute("CREATE INDEX " + _identifier(name) + " ON " + _identifier(table)
                                   + " (" + ",".join(_identifier(column) for column in columns) + ")")
        if seed is not None:
            connection.begin_write()
            try:
                seed(connection)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
    finally:
        if acquired:
            with raw.cursor() as cursor:
                cursor.execute("SELECT RELEASE_LOCK(%s)", (lock_name,))
