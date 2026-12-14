"""The release gate must fail closed when the tagged SHA lacks green main CI."""

import runpy
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[2] / ".github/scripts/wait_for_release_ci.py"
gate = runpy.run_path(str(SCRIPT))
wait_for_ci = gate["wait_for_ci"]
GateError = gate["GateError"]

SHA = "c" * 40
RUN = {
    "head_sha": SHA,
    "head_branch": "main",
    "event": "push",
    "html_url": "https://github.com/example/repo/actions/runs/1",
    "status": "completed",
    "conclusion": "success",
}


class TestReleaseCIGate(unittest.TestCase):
    def test_waits_for_matching_main_push_then_passes(self):
        with patch.dict(wait_for_ci.__globals__, {
            "main_ci_runs": unittest.mock.Mock(
                side_effect=[[], [dict(RUN, status="queued")], [RUN]]
            )
        }), patch("time.sleep"):
            wait_for_ci("example/repo", SHA)

    def test_rejects_all_non_successful_conclusions(self):
        for conclusion in ("failure", "cancelled", "skipped", "neutral", "timed_out"):
            with self.subTest(conclusion=conclusion), patch.dict(wait_for_ci.__globals__, {
                "main_ci_runs": lambda *args: [dict(RUN, conclusion=conclusion)]
            }), self.assertRaisesRegex(GateError, conclusion):
                wait_for_ci("example/repo", SHA)

    def test_rejects_success_from_other_refs_and_events(self):
        for mismatch in (
            {"head_sha": "a" * 40}, {"head_branch": "fix/branch"}, {"event": "pull_request"}
        ):
            with self.subTest(mismatch=mismatch), patch.dict(wait_for_ci.__globals__, {
                "main_ci_runs": lambda *args: [dict(RUN, **mismatch)]
            }), self.assertRaisesRegex(GateError, "different commit, branch or event"):
                wait_for_ci("example/repo", SHA)

    def test_missing_or_unfinished_times_out(self):
        for runs in ([], [dict(RUN, status="in_progress", conclusion=None)]):
            with self.subTest(runs=runs), patch.dict(wait_for_ci.__globals__, {
                "main_ci_runs": lambda *args: runs
            }), self.assertRaisesRegex(GateError, "Timed out"):
                wait_for_ci("example/repo", SHA, timeout=0)
