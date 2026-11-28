"""Run the complete offline suite against one explicitly supplied MySQL fixture.

This file is deliberately outside unittest's ``test*.py`` discovery pattern.
Use a dedicated account with privileges only on its disposable stockfixture
schema, and run under a verified loopback-only network guard, for example::

    python tests/mysql_business_suite.py --config /private/fixture-a.json

Business rows in that fixture are deleted before every original business case
and after the run. No database is created, dropped, or selected implicitly.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest


_ENVIRONMENT_KEYS = ("AI_STOCK_DATA_DIR", "AI_STOCK_DB_BACKEND", "AI_STOCK_DB_CONFIG")
_TARGET_KEYS = ("host", "port", "database", "user")


def _profile_target(profile):
    with profile.open(encoding="utf-8") as source:
        config = json.load(source)
    if not isinstance(config, dict):
        raise ValueError("Fixture configuration must be an object")
    if config.get("host") not in ("127.0.0.1", "::1"):
        raise ValueError("Fixture host must be 127.0.0.1 or ::1")
    database = config.get("database", "")
    if not isinstance(database, str) or not re.fullmatch(r"stockfixture[A-Za-z0-9_]*", database):
        raise ValueError("Fixture database must use the stockfixture namespace")
    user = config.get("user", "")
    if not isinstance(user, str) or not re.fullmatch(r"[A-Za-z0-9_]+", user):
        raise ValueError("Fixture requires a dedicated account")
    return {key: config.get(key, 3306 if key == "port" else None) for key in _TARGET_KEYS}


def _grant_database(scope):
    match = re.fullmatch(r"`((?:[^`]|``)+)`\.\*", scope)
    if not match:
        raise ValueError("Fixture grants must target exactly one schema")
    pattern = match.group(1).replace("``", "`")
    decoded = []
    offset = 0
    while offset < len(pattern):
        character = pattern[offset]
        if character == "\\":
            offset += 1
            if offset == len(pattern) or pattern[offset] not in ("_", "%", "\\"):
                raise ValueError("Fixture grant contains an unsupported escape")
            character = pattern[offset]
        elif character in ("_", "%"):
            raise ValueError("Fixture grants must not contain schema wildcards")
        decoded.append(character)
        offset += 1
    return "".join(decoded)


def _validate_fixture(connection, target, business_tables):
    with connection.raw_connection.cursor() as cursor:
        cursor.execute("SELECT DATABASE() AS database_name,CURRENT_USER() AS account,VERSION() AS version")
        identity = cursor.fetchone()
        if identity["database_name"] != target["database"]:
            raise ValueError("Connected database differs from the explicit fixture")
        if identity["account"].rpartition("@")[0] != target["user"]:
            raise ValueError("Authenticated account differs from the fixture account")
        cursor.execute("SHOW GRANTS")
        scoped = False
        for row in cursor.fetchall():
            # SHOW GRANTS can contain authentication material on older servers.
            # Inspect it in memory, and never include grant text in diagnostics.
            grant = next(iter(row.values()))
            if "GRANT OPTION" in grant.upper():
                raise ValueError("Fixture account must not delegate privileges")
            match = re.fullmatch(r"GRANT (.+?) ON (.+?) TO .+", grant, re.IGNORECASE)
            if not match:
                raise ValueError("Fixture roles and proxy grants are not supported")
            permissions, scope = match.groups()
            if permissions.upper() == "USAGE" and scope == "*.*":
                continue
            if _grant_database(scope) != target["database"]:
                raise ValueError("Fixture account has privileges outside its schema")
            scoped = True
        if not scoped:
            raise ValueError("Fixture account has no explicit schema grant")
        cursor.execute("SELECT TABLE_NAME AS name,TABLE_TYPE AS kind FROM information_schema.tables "
                       "WHERE TABLE_SCHEMA=DATABASE()")
        allowed = set(business_tables) | {"app_write_lock"}
        for row in cursor.fetchall():
            if row["name"] not in allowed or row["kind"] != "BASE TABLE":
                raise ValueError("Fixture contains an unexpected table or view")
    return identity["version"]


def _reset_fixture(db, profile, target, business_tables):
    if db.backend() != "mysql" or Path(os.environ.get("AI_STOCK_DB_CONFIG", "")).resolve() != profile:
        raise ValueError("Fixture selection changed during the suite")
    settings = db.mysql_settings()
    if any(settings[key] != target[key] for key in _TARGET_KEYS):
        raise ValueError("Fixture configuration changed during the suite")
    with db.tx() as connection:
        identity = connection.execute("SELECT DATABASE() AS database_name").fetchone()
        if identity["database_name"] != target["database"]:
            raise ValueError("Refusing to reset a different database")
        for name in business_tables:
            connection.execute("DELETE FROM `" + name.replace("`", "``") + "`")


class CountingResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = 0

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed += 1


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", required=True, type=Path, help="Private loopback stockfixture connection JSON")
    args = parser.parse_args(arguments)
    profile = args.config.resolve()
    repository = Path(__file__).resolve().parents[1]
    summary = {"tests": 0, "passed": 0, "failures": 0, "errors": 0, "skipped": 0,
               "expected_failures": 0, "unexpected_successes": 0, "successful": False,
               "fixture_rows_cleared": False}
    previous_environment = {key: os.environ.get(key) for key in _ENVIRONMENT_KEYS}
    previous_path = sys.path[:]
    test_core = None
    original_setup = None
    db = None
    business_tables = []
    fixture_ready = False
    try:
        target = _profile_target(profile)
        with tempfile.TemporaryDirectory(prefix="aistock_mysql_suite_") as application_data:
            os.environ.update(AI_STOCK_DATA_DIR=application_data, AI_STOCK_DB_BACKEND="mysql",
                              AI_STOCK_DB_CONFIG=str(profile))
            sys.path[:0] = [str(repository), str(repository / "tests")]
            # Import the original suite first so its existing fixture setup and
            # fake market providers are preserved. It selects its own temp data.
            import test_core as original_tests
            test_core = original_tests
            from core import db as database, mysql_storage
            db = database
            settings = db.mysql_settings()
            if any(settings[key] != target[key] for key in _TARGET_KEYS):
                raise ValueError("Fixture settings do not match the explicit profile")
            business_tables = sorted(name for name, _ in mysql_storage.schema_definitions(db.SCHEMA)[0])
            connection = db._connect()
            try:
                version = _validate_fixture(connection, target, business_tables)
            finally:
                connection.close()
            db.init_db(seed=False)
            fixture_ready = True
            _reset_fixture(db, profile, target, business_tables)
            summary["fixture"] = dict(target, version=version, own_schema_grants_verified=True)
            original_setup = test_core.Base.setUp

            def mysql_setup(self):
                _reset_fixture(db, profile, target, business_tables)
                original_setup(self)

            test_core.Base.setUp = mysql_setup
            try:
                suite = unittest.defaultTestLoader.discover(str(repository / "tests"))
                if not suite.countTestCases():
                    raise ValueError("No tests were discovered")
                result = unittest.TextTestRunner(verbosity=2, resultclass=CountingResult).run(suite)
                summary.update(tests=result.testsRun, passed=result.passed, failures=len(result.failures),
                               errors=len(result.errors), skipped=len(result.skipped),
                               expected_failures=len(result.expectedFailures),
                               unexpected_successes=len(result.unexpectedSuccesses),
                               successful=result.wasSuccessful())
            finally:
                test_core.Base.setUp = original_setup
                if fixture_ready:
                    _reset_fixture(db, profile, target, business_tables)
                    summary["fixture_rows_cleared"] = True
    except Exception as error:
        # Connection/configuration errors must never print credentials or grants.
        summary.update(successful=False, runner_error=type(error).__name__)
        print("Fixture validation or suite execution failed (" + type(error).__name__ + ")", file=sys.stderr)
    finally:
        if test_core is not None:
            if original_setup is not None:
                test_core.Base.setUp = original_setup
            shutil.rmtree(test_core.TMP, ignore_errors=True)
        sys.path[:] = previous_path
        for key, value in previous_environment.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    print("MYSQL_BUSINESS_SUITE=" + json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0 if summary["successful"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
