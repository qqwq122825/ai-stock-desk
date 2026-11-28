"""Browser-entry fixtures for review loading; never contact the running service."""
import pathlib
import shutil
import subprocess
import unittest


class TestReviewLoading(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js required for frontend VM test")
    def test_review_requests_results_errors_timeout_and_navigation(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        result = subprocess.run(
            ["node", str(root / "tests/review_loading_probe.js"), str(root / "web/index.html")],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for expected in (
            "SINGLE_REQUEST_AND_BOTH_ERRORS=true",
            "RESULT_PRESERVED_AND_MANUAL_REFRESH=true",
            "TIMEOUT_RETRY_AND_LATE_RESPONSE=true",
            "ROUTE_ABORT_AND_STALE_VIEW_GUARD=true",
            "API_EXPLICIT_ABORT_CLEANS_TIMER=true",
            "HTTP_FAILURE_VISIBLE_IN_BOTH_CARDS=true",
            "INVALID_RESPONSE_PRESERVES_PRIOR_RESULT=true",
            "NESTED_MALFORMED_ROWS_RETRY_WITHOUT_UNHANDLED=true",
            "RESPONSE_BODY_DEADLINE=true",
            "ALL_REVIEW_LOADING_ASSERTIONS_PASSED=true",
        ):
            self.assertIn(expected, result.stdout)
