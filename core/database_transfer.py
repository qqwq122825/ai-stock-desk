"""Consistent database transfers for an explicitly configured MySQL database."""
import base64
from collections.abc import Mapping
from datetime import date, datetime, time as datetime_time, timezone
from decimal import Decimal
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time

from . import db, mysql_storage

_FORMAT = "ai-stock-desk-mysql"
_VERSION = 1
_BATCH_SIZE = 500
_INTERNAL_TABLES = {"app_write_lock"}
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _identifier(name):
    if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
        raise ValueError("数据库表名或列名不受支持")
    return "`" + name + "`"


def _require_mysql():
    if db.backend() != "mysql":
        raise ValueError("此操作要求显式配置 MySQL 目标数据库")


def _record_values(row, columns):
    if isinstance(row, Mapping):
        return [row[column] for column in columns]
    return list(row)


def _query_records(raw_connection, statement):
    with raw_connection.cursor() as cursor:
        cursor.execute(statement)
        columns = [item[0] for item in cursor.description]
        return [dict(zip(columns, _record_values(row, columns))) for row in cursor.fetchall()]


def _mysql_metadata(raw_connection):
    # MySQL 8 caches information_schema table statistics by default. The backup
    # must read today's auto-increment high-water mark, including deleted IDs.
    expiry = _query_records(raw_connection, "SHOW VARIABLES LIKE 'information_schema_stats_expiry'")
    if expiry:
        with raw_connection.cursor() as cursor:
            cursor.execute("SET SESSION information_schema_stats_expiry=0")
    records = _query_records(
        raw_connection,
        "SELECT TABLE_NAME AS name, TABLE_TYPE AS kind, ENGINE AS engine, AUTO_INCREMENT AS next_id "
        "FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME",
    )
    tables = []
    for record in records:
        name = record["name"]
        if name in _INTERNAL_TABLES:
            continue
        quoted = _identifier(name)
        if record["kind"] != "BASE TABLE" or record["engine"] != "InnoDB":
            raise ValueError("数据库迁移和备份仅支持 InnoDB 基础表")
        fields = _query_records(raw_connection, "SHOW COLUMNS FROM " + quoted)
        keys = _query_records(raw_connection, "SHOW INDEX FROM " + quoted + " WHERE Key_name='PRIMARY'")
        primary_key = [item["Column_name"] for item in sorted(keys, key=lambda item: item["Seq_in_index"])]
        columns = [item["Field"] for item in fields]
        for column in columns:
            _identifier(column)
        if not primary_key:
            raise ValueError("数据库表需要主键才能验证完整迁移")
        sequence_columns = [field["Field"] for field in fields if "auto_increment" in field.get("Extra", "")]
        tables.append({"name": name, "columns": columns, "primary_key": primary_key,
                       "sequence_column": sequence_columns[0] if sequence_columns else None,
                       "sequence": record["next_id"] - 1 if record.get("next_id") else None})
    return tables


def _encode_value(value):
    if isinstance(value, bytes):
        return {"type": "bytes", "value": base64.b64encode(value).decode("ascii")}
    if isinstance(value, Decimal):
        return {"type": "decimal", "value": str(value)}
    if isinstance(value, datetime):
        return {"type": "datetime", "value": value.isoformat()}
    if isinstance(value, date):
        return {"type": "date", "value": value.isoformat()}
    if isinstance(value, datetime_time):
        return {"type": "time", "value": value.isoformat()}
    if value is None or isinstance(value, (str, int, float)):
        return value
    raise ValueError("数据库字段类型不受支持")


def _decode_value(value):
    if not isinstance(value, dict):
        if value is None or isinstance(value, (str, int, float)):
            return value
        raise ValueError("备份字段无效")
    if set(value) != {"type", "value"}:
        raise ValueError("备份字段无效")
    kind, content = value["type"], value["value"]
    if kind == "bytes":
        return base64.b64decode(content, validate=True)
    if kind == "decimal":
        return Decimal(content)
    if kind == "datetime":
        return datetime.fromisoformat(content)
    if kind == "date":
        return date.fromisoformat(content)
    if kind == "time":
        return datetime_time.fromisoformat(content)
    raise ValueError("备份字段类型无效")


def _encoded_row(values):
    return [_encode_value(value) for value in values]


def _row_bytes(values):
    return (json.dumps(_encoded_row(values), ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def _select(table):
    columns = ",".join(_identifier(column) for column in table["columns"])
    order = ",".join(_identifier(column) for column in table["primary_key"])
    return "SELECT " + columns + " FROM " + _identifier(table["name"]) + " ORDER BY " + order


def _mysql_rows(raw_connection, table):
    from pymysql.cursors import SSCursor
    with raw_connection.cursor(SSCursor) as cursor:
        cursor.execute(_select(table))
        while True:
            batch = cursor.fetchmany(_BATCH_SIZE)
            if not batch:
                return
            for row in batch:
                yield _record_values(row, table["columns"])


def _preserve_sequence(raw_connection, table):
    sequence = table.get("sequence")
    column = table.get("sequence_column")
    if sequence is None or not column:
        return
    if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0:
        raise ValueError("备份自增序列无效")
    quoted_table, quoted_column = _identifier(table["name"]), _identifier(column)
    maximum = _query_records(raw_connection, "SELECT MAX(" + quoted_column + ") AS maximum FROM " + quoted_table)[0]["maximum"]
    if sequence > (maximum or 0):
        with raw_connection.cursor() as cursor:
            cursor.execute("INSERT INTO " + quoted_table + " (" + quoted_column + ") VALUES (%s)", (sequence,))
            cursor.execute("DELETE FROM " + quoted_table + " WHERE " + quoted_column + "=%s", (sequence,))


def _assert_empty(raw_connection, tables):
    for table in tables:
        result = _query_records(raw_connection, "SELECT COUNT(*) AS count FROM " + _identifier(table["name"]))
        if result[0]["count"]:
            raise ValueError("目标数据库包含业务数据，拒绝覆盖")


def _insert_batch(raw_connection, table, rows):
    if not rows:
        return
    columns = list(table["columns"])
    default_column = mysql_storage.JSON_DEFAULT_COLUMNS.get(table["name"])
    if default_column and default_column not in columns:
        columns.append(default_column)
        rows = [list(row) + ["{}"] for row in rows]
    fields = ",".join(_identifier(column) for column in columns)
    placeholders = ",".join("%s" for _ in columns)
    statement = "INSERT INTO " + _identifier(table["name"]) + " (" + fields + ") VALUES (" + placeholders + ")"
    with raw_connection.cursor() as cursor:
        cursor.executemany(statement, rows)


def _verify_table(raw_connection, table, count, digest):
    actual_count = 0
    actual_digest = hashlib.sha256()
    for values in _mysql_rows(raw_connection, table):
        actual_count += 1
        actual_digest.update(_row_bytes(values))
    if actual_count != count or actual_digest.hexdigest() != digest:
        raise ValueError("迁移后的数据内容校验失败")


def _target_tables(connection, source_tables):
    tables = _mysql_metadata(connection.raw_connection)
    _assert_empty(connection.raw_connection, tables)
    by_name = {table["name"]: table for table in tables}
    seen = set()
    for source in source_tables:
        name = source["name"]
        _identifier(name)
        if name in seen or name in _INTERNAL_TABLES:
            raise ValueError("备份表清单无效")
        seen.add(name)
        target = by_name.get(name)
        if not target or not set(source["columns"]).issubset(target["columns"]):
            raise ValueError("源数据库与目标表结构不兼容")
        if source["primary_key"] != target["primary_key"]:
            raise ValueError("源数据库与目标主键不兼容")
        sequence_column = source.get("sequence_column")
        if source.get("sequence") is not None and not sequence_column:
            raise ValueError("备份自增序列无效")
        if sequence_column and sequence_column != target.get("sequence_column"):
            raise ValueError("源数据库与目标自增主键不兼容")
        for column in source["columns"]:
            _identifier(column)
        if len(source["columns"]) != len(set(source["columns"])):
            raise ValueError("备份列清单无效")
    return tables


def _sqlite_metadata(connection):
    records = connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    sequences = {}
    if connection.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone():
        sequences = dict(connection.execute("SELECT name,seq FROM sqlite_sequence").fetchall())
    tables = []
    for (name,) in records:
        quoted = _identifier(name)
        fields = connection.execute("PRAGMA table_info(" + quoted + ")").fetchall()
        keys = sorted((field for field in fields if field[5]), key=lambda field: field[5])
        if not keys:
            raise ValueError("源数据库表需要主键才能验证迁移")
        tables.append({"name": name, "columns": [field[1] for field in fields],
                       "primary_key": [field[1] for field in keys],
                       "sequence_column": keys[0][1] if name in sequences else None,
                       "sequence": sequences.get(name)})
    return tables


def import_sqlite(source_path):
    """Import one consistent read-only SQLite snapshot into an empty MySQL schema."""
    _require_mysql()
    source = Path(source_path).resolve(strict=True)
    if not source.is_file():
        raise ValueError("SQLite 源必须是现有文件")
    with tempfile.TemporaryDirectory(prefix="stock-mysql-import-") as temporary:
        snapshot = Path(temporary) / "source.db"
        started = time.monotonic()

        def check_deadline(status, remaining, total):
            if time.monotonic() - started > 60:
                raise TimeoutError("SQLite 一致快照超时，请稍后重试")

        source_connection = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
        snapshot_connection = sqlite3.connect(snapshot)
        try:
            try:
                source_connection.backup(snapshot_connection, pages=256, progress=check_deadline, sleep=0.05)
            finally:
                source_connection.close()
            if snapshot_connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("SQLite 源快照完整性检查失败")
            tables = _sqlite_metadata(snapshot_connection)
            db.init_db(seed=False)
            counts = {}
            with db.tx() as connection:
                _target_tables(connection, tables)
                for table in tables:
                    count = 0
                    digest = hashlib.sha256()
                    cursor = snapshot_connection.execute(_select(table))
                    while True:
                        batch = cursor.fetchmany(_BATCH_SIZE)
                        if not batch:
                            break
                        _insert_batch(connection.raw_connection, table, batch)
                        for values in batch:
                            count += 1
                            digest.update(_row_bytes(values))
                    _preserve_sequence(connection.raw_connection, table)
                    _verify_table(connection.raw_connection, table, count, digest.hexdigest())
                    counts[table["name"]] = count
            return {"tables": counts, "total_rows": sum(counts.values())}
        finally:
            snapshot_connection.close()


def backup_mysql(output_path):
    """Write a private, streaming MySQL data backup from one consistent snapshot."""
    _require_mysql()
    output = Path(output_path)
    if output.exists() or output.is_symlink():
        raise FileExistsError("备份目标已存在，拒绝覆盖")
    descriptor, temporary = tempfile.mkstemp(prefix=".mysql-backup-", dir=str(output.parent))
    connection = None
    try:
        os.fchmod(descriptor, 0o600)
        os.close(descriptor)
        connection = db._connect()
        raw = connection.raw_connection
        with raw.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        tables = _mysql_metadata(raw)
        counts = {}
        with gzip.open(temporary, "wt", encoding="utf-8", newline="\n") as stream:
            header = {"format": _FORMAT, "version": _VERSION,
                      "created_at": datetime.now(timezone.utc).isoformat(), "tables": tables}
            stream.write(json.dumps(header, ensure_ascii=False) + "\n")
            for table in tables:
                count = 0
                digest = hashlib.sha256()
                for values in _mysql_rows(raw, table):
                    stream.write(json.dumps({"kind": "row", "table": table["name"], "values": _encoded_row(values)},
                                            ensure_ascii=False, allow_nan=False) + "\n")
                    count += 1
                    digest.update(_row_bytes(values))
                stream.write(json.dumps({"kind": "table_end", "table": table["name"], "count": count,
                                         "sha256": digest.hexdigest()}) + "\n")
                counts[table["name"]] = count
            stream.write(json.dumps({"kind": "complete", "total_rows": sum(counts.values())}) + "\n")
        raw.rollback()
        # A hard link publishes a complete file without replacing an existing backup.
        os.link(temporary, output)
        return {"tables": counts, "total_rows": sum(counts.values())}
    finally:
        if connection is not None:
            connection.close()
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _read_record(stream):
    line = stream.readline()
    if not line:
        raise ValueError("备份未完成或已被截断")
    record = json.loads(line)
    if not isinstance(record, dict):
        raise ValueError("备份记录格式无效")
    return record


def restore_mysql(backup_path):
    """Restore a complete backup into an empty schema, verifying every table."""
    _require_mysql()
    with gzip.open(backup_path, "rt", encoding="utf-8") as stream:
        header = _read_record(stream)
        if header.get("format") != _FORMAT or header.get("version") != _VERSION:
            raise ValueError("备份格式或版本不受支持")
        tables = header.get("tables")
        if not isinstance(tables, list):
            raise ValueError("备份表清单无效")
        db.init_db(seed=False)
        counts = {}
        with db.tx() as connection:
            _target_tables(connection, tables)
            for table in tables:
                count = 0
                digest = hashlib.sha256()
                batch = []
                while True:
                    record = _read_record(stream)
                    if record.get("table") != table["name"]:
                        raise ValueError("备份表顺序或内容无效")
                    if record.get("kind") == "table_end":
                        _insert_batch(connection.raw_connection, table, batch)
                        if record.get("count") != count or record.get("sha256") != digest.hexdigest():
                            raise ValueError("备份数据校验失败")
                        _preserve_sequence(connection.raw_connection, table)
                        _verify_table(connection.raw_connection, table, count, digest.hexdigest())
                        counts[table["name"]] = count
                        break
                    if record.get("kind") != "row" or not isinstance(record.get("values"), list):
                        raise ValueError("备份行格式无效")
                    values = [_decode_value(value) for value in record["values"]]
                    if len(values) != len(table["columns"]):
                        raise ValueError("备份列数量无效")
                    batch.append(values)
                    count += 1
                    digest.update(_row_bytes(values))
                    if len(batch) == _BATCH_SIZE:
                        _insert_batch(connection.raw_connection, table, batch)
                        batch = []

            complete = _read_record(stream)
            if complete.get("kind") != "complete" or complete.get("total_rows") != sum(counts.values()):
                raise ValueError("备份完成标记无效")
            # Reading through EOF also validates gzip's trailer and checksum before commit.
            if stream.read().strip():
                raise ValueError("备份包含多余记录")
        return {"tables": counts, "total_rows": sum(counts.values())}
