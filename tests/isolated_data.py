"""One private data root per test process. Import before any application module."""
import atexit
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile


def _fail():
    raise RuntimeError("Unsafe test data directory: stop before touching application data")


# A module already bound to another path can have distributed copies of its
# constants. Never try to repair these imports in place.
if "core.config" in sys.modules:
    _fail()
_parent = Path(tempfile.gettempdir()).resolve()
_repo = Path(__file__).resolve().parents[1]
_configured = os.environ.get("AI_STOCK_DATA_DIR")
_forbidden = [_repo] + ([Path(_configured).resolve()] if _configured else [])
if any(_parent == path or path in _parent.parents for path in _forbidden):
    _fail()
ROOT = Path(tempfile.mkdtemp(dir=str(_parent), prefix="aistock_test_"))
_identity = ROOT.lstat()
os.environ["AI_STOCK_DATA_DIR"] = str(ROOT)


def _owned_root():
    info = ROOT.lstat()
    if (ROOT.resolve() != ROOT or not stat.S_ISDIR(info.st_mode)
            or not os.path.samestat(info, _identity)):
        _fail()


def assert_safe(config, db):
    """Guard the destructive fixture reset, including SQLite sidecars and .tmp."""
    _owned_root()
    for bound, expected in ((os.environ.get("AI_STOCK_DATA_DIR"), ROOT),
                            (config.DATA_DIR, ROOT), (db.DATA_DIR, ROOT),
                            (db.DB_PATH, ROOT / "stock.db"), (config.CONFIG_PATH, ROOT / "config.json")):
        if not bound or Path(bound) != expected:
            _fail()
    for path in ROOT.rglob("*"):
        info = path.lstat()
        if not (stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
            _fail()


@atexit.register
def _cleanup():
    # Other test modules use the same root after test_core.tearDownModule.
    _owned_root()
    shutil.rmtree(ROOT)
