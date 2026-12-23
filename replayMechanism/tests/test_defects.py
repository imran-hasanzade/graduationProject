import base64
import json
import os
from pathlib import Path
import sys
import tempfile
from textwrap import dedent
import unittest
from unittest.mock import patch

from replayMechanism.defects import (
    _resolve_sandbox_python,
    build_results_report,
    calculate_lead_time,
    classify_test_result,
    execute_regression_test,
    has_meaningful_assertions,
    load_findings,
    verify_findings,
)
from replayMechanism.initialize import InitializationError, initialize, run_git
from replayMechanism.replay import advance


def make_commit(sha, date, *parents, message=None):
    return {
        "sha": sha,
        "parents": [{"sha": p} for p in parents],
        "commit": {
            "committer": {"date": date},
            "tree": {"sha": sha + "-tree"},
            "message": message or f"Commit {sha}",
        },
    }


class BugLifecycleAPI:
    """Fake GitHub API with 3 commits: buggy -> unrelated -> fixed."""

    def __init__(self):
        self.history = [
            make_commit("fix_sha", "2024-01-10T12:00:00Z", "mid_sha", message="Fix division edge case"),
            make_commit("mid_sha", "2024-01-06T12:00:00Z", "bug_sha", message="Update README"),
            make_commit("bug_sha", "2024-01-03T12:00:00Z", "base_sha", message="Add divide helper"),
            make_commit("base_sha", "2024-01-01T12:00:00Z", message="Initial commit"),
        ]
        self.blobs = {
            "base_calc": b"def safe_div(a, b):\n    return a / b\n",
            "bug_calc": b"def safe_div(a, b):\n    # Bug: returns 0 instead of raising ValueError on negative divisor\n    if b <= 0:\n        return 0\n    return a / b\n",
            "fix_calc": b"def safe_div(a, b):\n    if b <= 0:\n        raise ValueError('divisor must be positive')\n    return a / b\n",
            "readme": b"# Demo\n",
        }

    def snapshot(self, repository, sha, dest):
        (dest / "calc.py").write_bytes(self.blobs["base_calc"])

    def pages(self, path, **params):
        if path.endswith("/commits"):
            return self.history
        return []

    def get(self, path, **params):
        if path == "/repos/test/calc":
            return {"default_branch": "main"}
        if path.endswith("base_sha-tree"):
            return {"tree": [{"path": "calc.py", "type": "blob", "mode": "100644", "sha": "base_calc"}]}
        if path.endswith("bug_sha-tree"):
            return {"tree": [{"path": "calc.py", "type": "blob", "mode": "100644", "sha": "bug_calc"}]}
        if path.endswith("mid_sha-tree"):
            return {"tree": [
                {"path": "calc.py", "type": "blob", "mode": "100644", "sha": "bug_calc"},
                {"path": "README.md", "type": "blob", "mode": "100644", "sha": "readme"},
            ]}
        if path.endswith("fix_sha-tree"):
            return {"tree": [
                {"path": "calc.py", "type": "blob", "mode": "100644", "sha": "fix_calc"},
                {"path": "README.md", "type": "blob", "mode": "100644", "sha": "readme"},
            ]}
        for key, content in self.blobs.items():
            if path.endswith(f"/blobs/{key}"):
                return {"encoding": "base64", "content": base64.b64encode(content).decode()}
        raise AssertionError(path)


class DefectVerificationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.codex = self.root / "codex"
        self.set_agent("import sys; sys.stdin.read()")
        self.enterContext(patch.dict(os.environ, {"PATH": str(self.root) + os.pathsep + os.environ["PATH"]}))
        self.api = BugLifecycleAPI()
        self.ws = initialize(
            "test/calc", "2024-01-02T00:00:00Z", "2024-01-12T00:00:00Z",
            self.root, api=self.api,
        )

    def set_agent(self, script):
        self.codex.write_text(f"#!{sys.executable}\n" + dedent(script))
        self.codex.chmod(0o755)

    def test_classification_and_lead_time_helpers(self):
        self.assertEqual(
            classify_test_result(0, "", "Ran 2 tests in 0.001s\n\nOK\n")[0],
            "PASS",
        )
        self.assertEqual(
            classify_test_result(1, "", "Ran 1 test in 0.001s\n\nFAILED (failures=1)\n")[0],
            "FAIL",
        )
        self.assertEqual(
            classify_test_result(1, "", "ModuleNotFoundError: No module named 'foo'\nRan 0 tests\n")[0],
            "INCONCLUSIVE",
        )
        self.assertEqual(
            classify_test_result(0, "", "Ran 1 test in 0.001s\n\nOK (skipped=1)\n")[0],
            "INCONCLUSIVE",
        )
        self.assertEqual(
            classify_test_result(None, "", "", timed_out=True)[0],
            "INCONCLUSIVE",
        )
        self.assertEqual(
            calculate_lead_time(1, "2024-01-03T12:00:00Z", 3, "2024-01-10T12:00:00Z"),
            (2, 7.0),
        )
        self.assertFalse(has_meaningful_assertions("def test_empty():\n    pass\n")[0])
        self.assertTrue(has_meaningful_assertions("def test_ok(self):\n    self.assertEqual(1, 1)\n")[0])

    def test_end_to_end_detection_verification_fix_tracking_and_report(self):
        # Step 1 (bug_sha): Mock Codex detects DEF-001 and writes [UNVERIFIED] finding.
        self.set_agent("""
            import json
            from pathlib import Path
            import sys
            prompt = sys.stdin.read()
            assert "bug_sha" in prompt
            assert "fix_sha" not in prompt
            p = Path("defect-findings/findings.json")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({
                "schema_version": 1,
                "findings": [{
                    "id": "DEF-001",
                    "title": "safe_div returns 0 for non-positive divisor",
                    "description": "safe_div silently returns 0 instead of raising ValueError when b <= 0.",
                    "affected_files": [{"path": "repository/calc.py", "location": "safe_div"}],
                    "evidence": "calc.py returns 0 for b <= 0.",
                    "expected_behavior": "safe_div(10, 0) should raise ValueError.",
                    "verification_status": "[UNVERIFIED]"
                }]
            }))
            print("tokens used\\n1,250")
        """)
        self.assertEqual(advance(self.ws, self.api, allow_unsandboxed_for_tests=True), "bug_sha")

        doc = load_findings(self.ws)
        self.assertEqual(len(doc["findings"]), 1)
        f = doc["findings"][0]
        self.assertEqual(f["detection_commit"], "bug_sha")
        self.assertEqual(f["detection_step"], 1)
        self.assertEqual(f["verification_status"], "[UNVERIFIED]")

        # Verify step: Mock Codex generates a targeted unittest regression test.
        self.set_agent("""
            from pathlib import Path
            import sys
            prompt = sys.stdin.read()
            assert "DEF-001" in prompt
            assert "fix_sha" not in prompt
            t = Path("defect-findings/tests/test_def_001.py")
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_text(
                "import unittest\\n"
                "import calc\\n"
                "class TestDef001(unittest.TestCase):\\n"
                "    def test_non_positive_raises(self):\\n"
                "        with self.assertRaises(ValueError):\\n"
                "            calc.safe_div(10, 0)\\n"
            )
            print("tokens used\\n750")
        """)
        results = verify_findings(self.ws, allow_unsandboxed_for_tests=True)
        self.assertEqual(results, [("DEF-001", "FAIL", "VERIFIED_DEFECT")])
        self.assertTrue((self.ws / "defect-findings/tests/test_def_001.py").is_file())
        self.assertEqual(run_git(self.ws, "status", "--porcelain"), "")

        # Step 2 (mid_sha): Unrelated README commit -> test must still FAIL.
        self.set_agent("import sys; sys.stdin.read()")
        self.assertEqual(advance(self.ws, self.api, allow_unsandboxed_for_tests=True), "mid_sha")
        f_mid = load_findings(self.ws)["findings"][0]
        self.assertIsNone(f_mid["fix_tracking"]["fixed_commit"])
        self.assertEqual(f_mid["history"][-1]["status"], "FAIL")

        # Step 3 (fix_sha): Fixing commit -> preserved test must PASS and record lead time!
        self.assertEqual(advance(self.ws, self.api, allow_unsandboxed_for_tests=True), "fix_sha")
        f_fix = load_findings(self.ws)["findings"][0]
        self.assertEqual(f_fix["fix_tracking"]["fixed_commit"], "fix_sha")
        self.assertEqual(f_fix["fix_tracking"]["commits_to_fix"], 2)
        self.assertEqual(f_fix["fix_tracking"]["days_to_fix"], 7.0)
        self.assertEqual(f_fix["fix_tracking"]["post_fix_test"]["status"], "PASS")

        report = build_results_report(self.ws)
        self.assertIn("`test/calc`", report)
        self.assertIn("2 commit(s) / 7.0 day(s)", report)
        self.assertIn("2,000", report)

    def test_findings_validation_rejects_tampering_and_preverified_status(self):
        # Reject new finding claiming VERIFIED_DEFECT instead of [UNVERIFIED]
        self.set_agent("""
            import json
            from pathlib import Path
            import sys; sys.stdin.read()
            p = Path("defect-findings/findings.json")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({
                "schema_version": 1,
                "findings": [{
                    "id": "DEF-BAD",
                    "description": "bad",
                    "affected_files": ["repository/calc.py"],
                    "evidence": "ev",
                    "expected_behavior": "exp",
                    "verification_status": "VERIFIED_DEFECT"
                }]
            }))
        """)
        with self.assertRaisesRegex(InitializationError, "must start with verification_status"):
            advance(self.ws, self.api, allow_unsandboxed_for_tests=True)
        self.assertEqual(run_git(self.ws, "rev-list", "--count", "HEAD"), "1")
        self.assertEqual(run_git(self.ws, "status", "--porcelain"), "")

    def test_verify_rejects_unauthorized_source_edit_and_keeps_workspace_clean(self):
        self.set_agent("""
            import json
            from pathlib import Path
            import sys; sys.stdin.read()
            p = Path("defect-findings/findings.json")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({
                "schema_version": 1,
                "findings": [{
                    "id": "DEF-002",
                    "description": "desc",
                    "affected_files": ["repository/calc.py"],
                    "evidence": "ev",
                    "expected_behavior": "exp",
                    "verification_status": "[UNVERIFIED]"
                }]
            }))
        """)
        advance(self.ws, self.api, allow_unsandboxed_for_tests=True)
        head_before = run_git(self.ws, "rev-parse", "HEAD")

        # Codex tries to modify repository/calc.py during test generation
        self.set_agent("""
            from pathlib import Path
            import sys; sys.stdin.read()
            Path("repository/calc.py").write_text("# tampered")
            t = Path("defect-findings/tests/test_def_002.py")
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_text("import unittest\\nclass T(unittest.TestCase):\\n    def test_x(self): self.assertTrue(True)\\n")
        """)
        with self.assertRaisesRegex(InitializationError, "disallowed file"):
            verify_findings(self.ws, allow_unsandboxed_for_tests=True)
        self.assertEqual(run_git(self.ws, "rev-parse", "HEAD"), head_before)
        self.assertEqual(run_git(self.ws, "status", "--porcelain"), "")

    def test_false_positive_and_prior_finding_deletion_rejection(self):
        # Commit 1: Record a suspected defect that does NOT actually fail
        self.set_agent("""
            import json
            from pathlib import Path
            import sys; sys.stdin.read()
            p = Path("defect-findings/findings.json")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({
                "schema_version": 1,
                "findings": [{
                    "id": "DEF-FP",
                    "description": "Suspect positive division broken",
                    "affected_files": ["repository/calc.py"],
                    "evidence": "calc.py safe_div",
                    "expected_behavior": "safe_div(10, 2) == 5",
                    "verification_status": "[UNVERIFIED]"
                }]
            }))
        """)
        advance(self.ws, self.api, allow_unsandboxed_for_tests=True)

        # Verify: test passes immediately -> FALSE_POSITIVE
        self.set_agent("""
            from pathlib import Path
            import sys; sys.stdin.read()
            t = Path("defect-findings/tests/test_def_fp.py")
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_text(
                "import unittest, calc\\n"
                "class T(unittest.TestCase):\\n"
                "    def test_pos(self): self.assertEqual(calc.safe_div(10, 2), 5)\\n"
            )
        """)
        res = verify_findings(self.ws, allow_unsandboxed_for_tests=True)
        self.assertEqual(res, [("DEF-FP", "PASS", "FALSE_POSITIVE")])

        # Commit 2: Codex tries to delete DEF-FP from findings.json -> must be rejected
        self.set_agent("""
            import json
            from pathlib import Path
            import sys; sys.stdin.read()
            Path("defect-findings/findings.json").write_text(json.dumps({"schema_version": 1, "findings": []}))
        """)
        with self.assertRaisesRegex(InitializationError, "removed existing defect findings"):
            advance(self.ws, self.api, allow_unsandboxed_for_tests=True)
        self.assertEqual(run_git(self.ws, "status", "--porcelain"), "")

    def test_sandbox_python_outside_home_and_relative_repo_depth(self):
        py = Path(_resolve_sandbox_python())
        self.assertTrue(py.is_file())
        self.assertFalse(py.is_relative_to(Path.home().resolve()))

        # Test that a generated test referencing parents[2] / "repository" finds the sandboxed repo copy.
        t = self.root / "test_depth.py"
        t.write_text(
            "from pathlib import Path\n"
            "import unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_repo_path(self):\n"
            "        p = Path(__file__).resolve().parents[2] / 'repository' / 'calc.py'\n"
            "        self.assertTrue(p.is_file())\n"
        )
        res = execute_regression_test(self.ws / "repository", t, allow_unsandboxed_for_tests=True)
        self.assertEqual(res["status"], "PASS", res)

    def test_refuses_unsandboxed_execution_when_sandbox_unavailable(self):
        t = self.root / "test_sample.py"
        t.write_text("import unittest\nclass T(unittest.TestCase):\n    def test_a(self): self.assertEqual(1, 1)\n")
        with patch("replayMechanism.defects.shutil.which", return_value=None), \
             patch("replayMechanism.defects.Path.is_file", return_value=False):
            result = execute_regression_test(self.ws / "repository", t, allow_unsandboxed_for_tests=False)
        self.assertEqual(result["status"], "INCONCLUSIVE")
        self.assertEqual(result["sandbox_mode"], "unavailable")


if __name__ == "__main__":
    unittest.main()
