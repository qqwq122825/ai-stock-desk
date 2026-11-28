"""Run explicit, loopback-only MySQL integration checks in three disposable fixture schemas."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for letter in ("b", "c", "d"):
        parser.add_argument("--config-" + letter, required=True)
    parser.add_argument("--reset-fixtures", action="store_true",
                        help="Recreate project tables only in the three explicitly supplied stockfixture schemas")
    args = parser.parse_args()
    profiles = {letter: Path(getattr(args, "config_" + letter)).resolve() for letter in ("b", "c", "d")}
    names = set()
    for profile in profiles.values():
        options = json.loads(profile.read_text())
        if options.get("host") not in ("127.0.0.1", "::1") or not options.get("database", "").startswith("stockfixture"):
            raise SystemExit("Only loopback stockfixture schemas are permitted")
        names.add(options["database"])
    if len(names) != 3:
        raise SystemExit("Three distinct fixture schemas are required")
    temporary = Path(tempfile.mkdtemp(prefix="mysql-integration-"))
    os.environ["AI_STOCK_DATA_DIR"] = str(temporary / "application")
    os.environ["AI_STOCK_DB_BACKEND"] = "mysql"
    os.environ["AI_STOCK_DB_CONFIG"] = str(profiles["b"])
    from core import config, database_transfer as transfer, db

    passed = 0
    def check(label, condition=True):
        nonlocal passed
        if not condition:
            raise AssertionError(label)
        passed += 1
        print("PASS " + label, flush=True)

    def choose(letter):
        os.environ["AI_STOCK_DB_CONFIG"] = str(profiles[letter])

    def rows_exist():
        connection = db._connect()
        try:
            tables = transfer._mysql_metadata(connection.raw_connection)
            transfer._assert_empty(connection.raw_connection, tables)
        finally:
            connection.close()

    for letter in profiles:
        choose(letter)
        if args.reset_fixtures:
            connection = db._connect()
            try:
                tables = transfer._mysql_metadata(connection.raw_connection)
                expected = set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", db.SCHEMA))
                if any(table["name"] not in expected for table in tables):
                    raise ValueError("Fixture contains an unexpected table; refusing reset")
                with connection.raw_connection.cursor() as cursor:
                    for table in tables:
                        cursor.execute("DROP TABLE `" + table["name"] + "`")
            finally:
                connection.close()
            db.init_db(seed=False)
        rows_exist()
    check("three distinct fixture schemas are empty")

    source = temporary / "source.db"
    quote = {"symbol": "sz000001", "code": "000001", "name": "MySQL离线标的", "price": 10.0,
             "prev_close": 9.9, "open": 9.9, "high": 10.2, "low": 9.8, "pct": 1.0,
             "volume": 1000000, "amount": 10000000, "bid1": 9.99, "ask1": 10.01,
             "fetched_at": time.time(), "date": "2026-11-28", "suspended": False,
             "bids": [[9.99, 100]], "asks": [[10.01, 100]]}
    special = "中文🌱 ? 100% \\ ' \"\n第二行"
    json_fields = {"params", "state", "payload", "results", "data", "regime", "stats", "details",
                   "final", "content", "invalidation", "watch_points", "checks", "outcome", "action_result"}
    with sqlite3.connect(source) as connection:
        connection.executescript(db.SCHEMA)
        connection.execute("ALTER TABLE screens ADD COLUMN account TEXT DEFAULT 'paper'")
        connection.execute("ALTER TABLE plans ADD COLUMN style TEXT DEFAULT 'swing'")
        tables = transfer._sqlite_metadata(connection)
        if len(tables) != 19:
            raise AssertionError("Expected the application's 19 business tables")
        for table in tables:
            fields = connection.execute("PRAGMA table_info(`" + table["name"] + "`)").fetchall()
            values = []
            for _, column, kind, _, default, primary in fields:
                if kind == "INTEGER":
                    value = 1
                elif kind == "REAL":
                    value = 0.125
                else:
                    value = special
                if column == "account" or (table["name"] == "accounts" and column == "id"):
                    value = "paper"
                elif column == "symbol":
                    value = "sz000001"
                elif column == "name":
                    value = "MySQL离线标的"
                elif column == "date":
                    value = "2026-11-28"
                elif column in ("last_buy_date",):
                    value = "2026-11-27"
                elif column in ("initial_cash", "cash", "equity"):
                    value = 10000.0
                elif column == "shares":
                    value = 100
                elif column in ("price", "avg_cost", "entry_price", "ref_price", "limit_price"):
                    value = 10.0
                elif column in ("ts", "updated_at", "created_at", "added_at"):
                    value = time.time()
                elif column == "side":
                    value = "watch"
                elif column == "status":
                    value = "closed"
                elif column == "type":
                    value = "price_above"
                elif column == "action":
                    value = "notify"
                elif column == "enabled":
                    value = 0
                elif column == "style":
                    value = "swing"
                elif column in ("note", "message"):
                    value = "MySQL_SHARED_FIXTURE " + special
                elif column == "confidence":
                    value = None
                if column in json_fields:
                    payload = {"fixture": special, "number": 0.125, "null": None}
                    if table["name"] == "quotes" and column == "data":
                        payload = quote
                    elif column == "payload":
                        payload = {"market_view": special, "actions": []}
                    elif column in ("watch_points", "invalidation"):
                        payload = []
                    elif column == "outcome":
                        payload = {"realized_pnl": 12.5, "held_days": 1.0, "exit_price": 10.1, "return_pct": 1.0}
                    value = json.dumps(payload, ensure_ascii=False)
                values.append(value)
            statement = "INSERT INTO `" + table["name"] + "` (" + ",".join("`" + field[1] + "`" for field in fields) + ") VALUES (" + ",".join("?" for _ in values) + ")"
            connection.execute(statement, values)
        connection.execute("INSERT INTO accounts VALUES('live','实盘离线fixture',0,0,?)", (time.time(),))
        connection.execute("INSERT INTO trades(id,note) VALUES(0,'zero-id fixture')")
        connection.execute("INSERT INTO trades(id,note) VALUES(?,?)", (2 ** 40 + 7, "deleted high-water fixture"))
        connection.execute("DELETE FROM trades WHERE id=?", (2 ** 40 + 7,))
    original_digest = hashlib.sha256(source.read_bytes()).hexdigest()
    choose("b")
    imported = transfer.import_sqlite(source)
    check("all 19 SQLite tables imported with content digests", len(imported["tables"]) == 19 and imported["total_rows"] == 21)
    check("explicit SQLite auto-increment primary key zero preserved", db.one("SELECT id FROM trades WHERE id=0")["id"] == 0)
    check("SQLite source bytes remain unchanged", hashlib.sha256(source.read_bytes()).hexdigest() == original_digest)
    check("Unicode SQL punctuation JSON and NULL values preserved", db.one("SELECT confidence FROM committee_runs")["confidence"] is None and db.one("SELECT note FROM trades WHERE id=1")["note"].endswith(special))
    new_id = db.run("INSERT INTO trades(note) VALUES(?)", ("temporary high-water check",))
    check("deleted SQLite auto-increment high-water mark preserved", new_id > 2 ** 40 + 7)
    db.run("DELETE FROM trades WHERE id=?", (new_id,))
    before = db.all("SELECT id,name,cash FROM accounts ORDER BY id")
    db.init_db()
    db.init_db()
    check("repeated initialization leaves imported accounts intact", before == db.all("SELECT id,name,cash FROM accounts ORDER BY id"))
    try:
        transfer.import_sqlite(source)
    except ValueError as error:
        check("nonempty import rejected", "拒绝覆盖" in str(error))
    else:
        raise AssertionError("Nonempty import was accepted")

    metadata_connection = db._connect()
    stats_cache_available = False
    try:
        with metadata_connection.raw_connection.cursor() as cursor:
            cursor.execute("SHOW VARIABLES LIKE 'information_schema_stats_expiry'")
            if cursor.fetchone():
                stats_cache_available = True
                cursor.execute("SET SESSION information_schema_stats_expiry=86400")
            cursor.execute("SELECT AUTO_INCREMENT FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='trades'")
            cursor.fetchall()
    finally:
        metadata_connection.close()
    native_high_id = 2 ** 42 + 17
    db.run("INSERT INTO trades(id,note) VALUES(?,?)", (native_high_id, "deleted native MySQL fixture"))
    db.run("DELETE FROM trades WHERE id=?", (native_high_id,))
    if stats_cache_available:
        legacy_connection = db._connect()
        try:
            with legacy_connection.raw_connection.cursor() as cursor:
                cursor.execute("SET SESSION information_schema_stats_expiry=86400")
                cursor.execute("SELECT AUTO_INCREMENT FROM information_schema.tables WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='trades'")
                legacy_next = cursor.fetchone()["AUTO_INCREMENT"]
                print("LEGACY_METADATA_CACHE_STALE=" + str(legacy_next <= native_high_id), flush=True)
        finally:
            legacy_connection.close()

    backup = temporary / "stock.mysql.jsonl.gz"
    original_rows = transfer._mysql_rows
    changed = []
    def change_after_accounts(raw, table):
        yield from original_rows(raw, table)
        if table["name"] == "accounts" and not changed:
            def writer():
                try:
                    with db.tx() as connection:
                        connection.execute("UPDATE accounts SET cash=cash+1 WHERE id='paper'")
                        updated = dict(quote, price=11.0)
                        connection.execute("UPDATE quotes SET data=? WHERE symbol='sz000001'", (json.dumps(updated, ensure_ascii=False),))
                    changed.append(True)
                except BaseException as error:
                    changed.append(error)
            thread = threading.Thread(target=writer)
            thread.start()
            thread.join(timeout=20)
            if thread.is_alive() or changed != [True]:
                raise AssertionError("Concurrent writer did not complete")
    with patch.object(transfer, "_mysql_rows", change_after_accounts):
        backup_counts = transfer.backup_mysql(backup)
    with gzip.open(backup, "rt", encoding="utf-8") as stream:
        metadata = json.loads(stream.readline())
    trade_metadata = next(table for table in metadata["tables"] if table["name"] == "trades")
    check("backup metadata refreshes a cached native MySQL auto-increment high-water mark", trade_metadata["sequence"] >= native_high_id)
    check("backup file is private", backup.stat().st_mode & 0o777 == 0o600)
    check("concurrent writer committed while backup was reading", db.one("SELECT cash FROM accounts WHERE id='paper'")["cash"] == 10001.0)
    choose("c")
    restored = transfer.restore_mysql(backup)
    check("backup restored to independent schema", restored == backup_counts)
    check("backup restores primary key zero", db.one("SELECT id FROM trades WHERE id=0")["id"] == 0)
    restored_quote = json.loads(db.one("SELECT data FROM quotes WHERE symbol='sz000001'")["data"])
    check("all backup tables use one consistent snapshot", db.one("SELECT cash FROM accounts WHERE id='paper'")["cash"] == 10000.0 and restored_quote["price"] == 10.0)
    new_id = db.run("INSERT INTO trades(note) VALUES(?)", ("temporary restored high-water check",))
    check("backup restored auto-increment high-water mark", new_id > native_high_id)
    db.run("DELETE FROM trades WHERE id=?", (new_id,))
    try:
        transfer.restore_mysql(backup)
    except ValueError as error:
        check("nonempty restore rejected", "拒绝覆盖" in str(error))
    else:
        raise AssertionError("Nonempty restore was accepted")
    independent = db._connect()
    try:
        with independent.raw_connection.cursor() as cursor:
            cursor.execute("SELECT message FROM alerts WHERE id=1")
            shared = cursor.fetchone()["message"]
    finally:
        independent.close()
    check("new client sees shared fixture data", "MySQL_SHARED_FIXTURE" in shared)

    choose("d")
    corrupted = temporary / "corrupted.gz"
    with gzip.open(backup, "rt", encoding="utf-8") as stream:
        records = [json.loads(line) for line in stream]
    trade_columns = next(table["columns"] for table in records[0]["tables"] if table["name"] == "trades")
    note_index = trade_columns.index("note")
    for record in records:
        if record.get("kind") == "row" and record.get("table") == "trades":
            record["values"][note_index] = "corrupt fixture"
            break
    with gzip.open(corrupted, "wt", encoding="utf-8") as stream:
        for record in records:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    try:
        transfer.restore_mysql(corrupted)
    except ValueError:
        rows_exist()
        check("corrupted backup leaves no partial business rows")
    else:
        raise AssertionError("Corrupted backup restored")
    truncated = temporary / "truncated.gz"
    truncated.write_bytes(backup.read_bytes()[:-8])
    try:
        transfer.restore_mysql(truncated)
    except (ValueError, EOFError):
        rows_exist()
        check("truncated backup leaves no partial business rows")
    else:
        raise AssertionError("Truncated backup restored")
    check("restore succeeds safely after failed attempts", transfer.restore_mysql(backup) == backup_counts)
    choose("b")
    db.run("UPDATE accounts SET cash=0 WHERE id='paper'")
    def increment(transactional):
        for iteration in range(15):
            if transactional:
                with db.tx() as connection:
                    value = connection.execute("SELECT cash FROM accounts WHERE id='paper'").fetchone()["cash"]
                    time.sleep(0.001)
                    connection.execute("UPDATE accounts SET cash=? WHERE id='paper'", (value + 1,))
            else:
                db.run("UPDATE accounts SET cash=cash+1 WHERE id='paper'")
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(increment, [True, False, True, False]))
    check("mixed db.tx and db.run writers retain all 60 increments", db.one("SELECT cash FROM accounts WHERE id='paper'")["cash"] == 60.0)
    try:
        with db.tx() as connection:
            connection.execute("UPDATE accounts SET cash=999 WHERE id='paper'")
            connection.execute("INSERT INTO alerts(message) VALUES('rollback-only fixture')")
            raise RuntimeError("fixture rollback")
    except RuntimeError:
        pass
    check("failed transaction restores account and inserted records", db.one("SELECT cash FROM accounts WHERE id='paper'")["cash"] == 60.0 and not db.one("SELECT id FROM alerts WHERE message='rollback-only fixture'"))

    choose("c")
    with db.tx() as connection:
        for table in ("positions", "orders", "trades", "entry_watch"):
            connection.execute("DELETE FROM `" + table + "`")
        connection.execute("UPDATE quotes SET data=?,updated_at=? WHERE symbol='sz000001'", (json.dumps(dict(quote, fetched_at=time.time()), ensure_ascii=False), time.time()))
    config.save_config({"server": {"host": "127.0.0.1", "port": 18080, "password": secrets.token_urlsafe(24)},
                        "ai": {"llm_enabled": False, "llm_interval_min": 0, "wakeup_command": ""},
                        "notify": {"enabled": False}, "wechat_bot": {"enabled": False},
                        "screener": {"auto_daily": False}})
    check("Web fixture retains marker and empty positions", not db.one("SELECT * FROM positions") and "MySQL_SHARED_FIXTURE" in db.one("SELECT message FROM alerts WHERE id=1")["message"])
    print("FIXTURE_C_CONFIG=" + str(profiles["c"]))
    print("FIXTURE_C_DATA_DIR=" + os.environ["AI_STOCK_DATA_DIR"])
    print("RESULT " + str(passed) + " passed, 0 failed, 0 skipped")


if __name__ == "__main__":
    main()
