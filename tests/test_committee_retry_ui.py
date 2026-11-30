"""Offline VM checks for explicit committee retry buttons and request state."""
import pathlib
import shutil
import subprocess
import unittest


class TestCommitteeRetryUI(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js required for frontend VM test")
    def test_retry_buttons_requests_and_view_isolation(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        result = subprocess.run(
            ["node", str(root / "tests/committee_retry_probe.js"), str(root / "web/index.html")],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for expected in (
            "ERROR_ROW_AND_DETAIL_RETRY_BUTTONS=true",
            "RETRY_STAYS_INLINE_UNTIL_EXPLICIT_DETAILS=true",
            "DETAIL_RETRY_DISPLAYS_NEW_PROGRESS=true",
            "FAILURE_RESTORES_LABEL_AND_ALLOWS_RETRY=true",
            "COMPLETED_RETRY_HAS_ACCURATE_STATUS=true",
            "STALE_NAVIGATION_AND_ACCOUNT_RESPONSES_IGNORED=true",
            "ORDINARY_COMMITTEE_ENTRY_PRESERVED=true",
            "POLL_UPDATES_ONLY_RUNNING_ROW_AND_RETRIES_NEW_ID=true",
            "EXISTING_TERMINAL_RECEIPT_RECONCILES_WITH_WATCH=true",
            "ALL_COMMITTEE_RETRY_UI_ASSERTIONS_PASSED=true",
        ):
            self.assertIn(expected, result.stdout)
