import base64
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from textwrap import dedent
import unittest
from unittest.mock import patch

from replayMechanism.initialize import GitHubNotFound, InitializationError, initialize, main, run_git
from replayMechanism.replay import advance


def commit(sha, day, *parents):
    return {"sha": sha, "parents": [{"sha": p} for p in parents],
            "commit": {"committer": {"date": f"2024-01-{day:02d}T12:00:00Z"},
                       "tree": {"sha": sha + "-tree"}, "message": f"Upstream {sha}"}}


class ReplayAPI:
    def __init__(self):
        self.history = [commit("later", 5, "empty"), commit("empty", 4, "merge"),
                        commit("merge", 3, "initial", "feature"), commit("feature", 2),
                        commit("initial", 1)]
        self.fail_blob = False

    def snapshot(self, repository, sha, dest):
        (dest / "old.txt").write_text("earlier")

    def pages(self, path, **params):
        if path.endswith("/commits"):
            return self.history
        if path.endswith("/merge/pulls"):
            return [{"number": 10}]
        if path.endswith("/issues/10/comments"):
            return [{"created_at": "2024-01-02", "body": "See #2"},
                    {"created_at": "2024-01-04", "body": "Future #999"}]
        if path.endswith("/issues/2/comments"):
            return [{"created_at": "2024-01-03", "body": "How to reproduce"}]
        if path.endswith(("/reviews", "/comments", "/pulls")):
            return []
        raise AssertionError(path)

    def get(self, path, **params):
        if path == "/repos/test/project":
            return {"default_branch": "main"}
        if "/git/trees/" in path:
            before = path.endswith("initial-tree")
            return {"tree": [{"path": "old.txt" if before else "bin", "type": "blob",
                              "mode": "100644" if before else "100755",
                              "sha": "old" if before else "binary"}]}
        if path.endswith("/blobs/binary"):
            if self.fail_blob:
                raise InitializationError("Download failed")
            return {"encoding": "base64", "content": base64.b64encode(b"\x00\xff").decode()}
        if path.endswith(("/pulls/10", "/issues/2")):
            return {"created_at": "2024-01-02", "title": "Fix", "body": "Closes #2",
                    "number": int(path.split("/")[-1]), "html_url": "https://github.com" + path}
        raise AssertionError(path)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.codex = root / "codex"
        self.set_agent("import sys; sys.stdin.read()")
        self.enterContext(patch.dict(os.environ, {"PATH": str(root) + os.pathsep + os.environ["PATH"]}))
        self.api = ReplayAPI()
        self.ws = initialize("test/project", "2024-01-02T18:00Z", "2024-01-04T12:00Z",
                             root, api=self.api)

    def set_agent(self, script):
        self.codex.write_text(f"#!{sys.executable}\n" + dedent(script))
        self.codex.chmod(0o755)

    def run_next(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("replayMechanism.replay.GitHub", return_value=self.api):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                status = main(["next", str(self.ws)])
        return status, stdout.getvalue(), stderr.getvalue()

    def test_first_parent_context_and_exhaustion(self):
        for name in ("AGENTS.md", "INDEX.md", "PROJECT_OVERVIEW.md", "HISTORY.md"):
            self.assertTrue((self.ws / "knowledge-base" / name).is_file())
        self.set_agent("""
            from pathlib import Path
            import subprocess
            import sys

            assert sys.argv[1:4] == ["exec", "-m", "gpt-5.6-luna"]
            assert 'default_permissions="replay"' in sys.argv
            assert "permissions.replay.network.enabled=false" in sys.argv
            assert 'web_search="disabled"' in sys.argv
            assert sys.argv[-1] == "-"
            prompt = sys.stdin.read()
            assert "knowledge-base/AGENTS.md" in prompt and "Upstream merge" in prompt
            assert "Upstream commit SHA: merge" in prompt
            assert "Upstream commit date: 2024-01-03T12:00:00Z" in prompt
            assert "github-data/merge.json" in prompt and Path("github-data/merge.json").is_file()
            changed = subprocess.check_output(["git", "diff", "--cached", "--name-only", "--", "repository/"])
            assert changed.splitlines() == [b"repository/bin", b"repository/old.txt"]
            comp = Path("knowledge-base/components/binary-loader.md")
            comp.parent.mkdir(exist_ok=True)
            comp.write_text("# Binary Loader\\n\\nReplaces old.txt with executable bin.\\n")
            history = Path("knowledge-base/HISTORY.md")
            history.write_text(history.read_text() + "\\n## `merge` — 2024-01-03\\n- Replaced old.txt with bin.\\n")
            print("agent stdout")
            print("agent stderr", file=sys.stderr)
        """)
        self.assertEqual(
            self.run_next(),
            (0, "Analyzing merge…\nReplayed merge · Updated HISTORY.md, components/binary-loader.md\n", ""),
        )
        log, = (self.ws / ".git/replay-logs").glob("merge-*.log")
        self.assertIn("agent stdout", log.read_text())
        self.assertIn("agent stderr", log.read_text())
        self.assertFalse((self.ws / "repository/old.txt").exists())
        binary = self.ws / "repository/bin"
        self.assertEqual(binary.read_bytes(), b"\x00\xff")
        self.assertTrue(binary.stat().st_mode & 0o111)
        ctx = json.loads((self.ws / "github-data/merge.json").read_text())
        self.assertEqual([c["body"] for c in ctx["pull_requests"][0]["comments"]], ["See #2"])
        self.assertEqual(ctx["issues"][0]["comments"][0]["body"], "How to reproduce")
        self.assertEqual(run_git(self.ws, "log", "-1", "--format=%B"), "Upstream merge")
        comp = "knowledge-base/components/binary-loader.md"
        self.assertIn("executable bin", run_git(self.ws, "show", f"HEAD:{comp}"))
        self.set_agent("""
            import sys
            prompt = sys.stdin.read()
            assert "Upstream empty" in prompt and "no linked PR or issue" in prompt
            assert "github-data/merge.json" not in prompt
        """)
        self.assertEqual(self.run_next(), (0, "Analyzing empty…\nReplayed empty · No knowledge-base updates\n", ""))
        self.assertEqual(run_git(self.ws, "diff", "HEAD^", "HEAD", "--", "knowledge-base"), "")
        self.set_agent("raise SystemExit(99)")
        self.assertEqual(self.run_next(), (0, "Replay complete.\n", ""))
        self.assertEqual(run_git(self.ws, "rev-list", "--count", "HEAD"), "3")
        self.assertEqual(run_git(self.ws, "status", "--porcelain"), "")

    def test_explicit_pr_and_cross_repository_issue_from_review(self):
        commit_message = "Apply fix from test/project#10"
        self.api.history[2]["commit"]["message"] = commit_message
        original_pages = self.api.pages
        original_get = self.api.get

        def pages(path, **params):
            if path.endswith("/merge/pulls"):
                return []
            if path.endswith("/pulls/10/reviews"):
                return [{"submitted_at": "2024-01-03", "body": "See other/repo#8"}]
            if path == "/repos/other/repo/issues/8/comments":
                return []
            return original_pages(path, **params)

        def get(path, **params):
            if path == "/repos/other/repo/issues/8":
                return {**original_get("/repos/test/project/issues/2"), "number": 8}
            return original_get(path, **params)

        self.api.pages = pages
        self.api.get = get
        advance(self.ws, self.api)
        ctx = json.loads((self.ws / "github-data/merge.json").read_text())
        self.assertEqual({(issue["repository"], issue["number"]) for issue in ctx["issues"]},
                         {("test/project", 2), ("other/repo", 8)})
        self.assertEqual(ctx["pull_requests"][0]["reviews"][0]["body"], "See other/repo#8")

    def test_issue_in_commit_message_without_a_pull_request(self):
        self.api.history[2]["commit"]["message"] = "Fixes #2"
        pages, get = self.api.pages, self.api.get

        def issue_only(path, **params):
            if path.endswith("/pulls/2"):
                raise GitHubNotFound(path)
            return get(path, **params)

        self.api.pages = lambda path, **params: [] if path.endswith("/merge/pulls") else pages(path, **params)
        self.api.get = issue_only
        self.set_agent("""
            import json
            from pathlib import Path
            import sys
            assert "github-data/merge.json" in sys.stdin.read()
            context = json.loads(Path("github-data/merge.json").read_text())
            assert context["pull_requests"] == []
            assert context["issues"][0]["number"] == 2
        """)
        self.assertEqual(advance(self.ws, self.api), "merge")

    def test_agent_failure_discards_partial_findings_and_allows_retry(self):
        self.set_agent("""
            from pathlib import Path
            comp = Path("knowledge-base/components/binary-loader.md")
            comp.parent.mkdir(exist_ok=True)
            comp.write_text("partial note")
            raise SystemExit(7)
        """)
        head = run_git(self.ws, "rev-parse", "HEAD")
        status, stdout, stderr = self.run_next()
        self.assertEqual((status, stdout), (1, "Analyzing merge…\n"))
        log_dir = self.ws / ".git/replay-logs"
        failed_log, = log_dir.glob("merge-*.log")
        self.assertIn("Codex exited with status 7", stderr)
        self.assertIn(str(failed_log.resolve()), stderr)
        self.assertEqual(run_git(self.ws, "rev-parse", "HEAD"), head)
        self.assertEqual(run_git(self.ws, "status", "--porcelain"), "")
        self.assertFalse((self.ws / "knowledge-base/components/binary-loader.md").exists())
        self.set_agent("import sys; sys.stdin.read()")
        self.assertEqual(advance(self.ws, self.api), "merge")
        self.assertEqual(len(list(log_dir.glob("merge-*.log"))), 2)

    def test_incremental_knowledge_base_evolution_across_commits(self):
        self.set_agent("""
            from pathlib import Path
            import sys
            sys.stdin.read()
            Path("knowledge-base/INDEX.md").write_text("# Index\\n- [CLI](components/cli.md)\\n")
            Path("knowledge-base/PROJECT_OVERVIEW.md").write_text("# Overview\\nProject runs bin.\\n")
            Path("knowledge-base/HISTORY.md").write_text("# History\\n\\n## merge\\n- Added bin.\\n")
            comp = Path("knowledge-base/components/cli.md")
            comp.parent.mkdir(exist_ok=True)
            comp.write_text("# CLI\\nExecutes bin.\\n")
        """)
        self.assertEqual(advance(self.ws, self.api), "merge")

        self.set_agent("""
            from pathlib import Path
            import sys
            sys.stdin.read()
            # Verify prior knowledge is visible and update only HISTORY.md.
            assert "Project runs bin." in Path("knowledge-base/PROJECT_OVERVIEW.md").read_text()
            assert "Executes bin." in Path("knowledge-base/components/cli.md").read_text()
            history = Path("knowledge-base/HISTORY.md")
            previous = history.read_text()
            assert "## merge" in previous
            history.write_text(previous + "\\n## empty\\n- No source changes.\\n")
        """)
        self.assertEqual(advance(self.ws, self.api), "empty")

        changed_kb = run_git(self.ws, "diff", "--name-only", "HEAD^", "HEAD", "--", "knowledge-base")
        self.assertEqual(changed_kb.splitlines(), ["knowledge-base/HISTORY.md"])
        history_text = (self.ws / "knowledge-base/HISTORY.md").read_text()
        self.assertIn("## merge", history_text)
        self.assertIn("## empty", history_text)
        self.assertIn("Executes bin.", (self.ws / "knowledge-base/components/cli.md").read_text())

    def test_disallowed_edits_are_rejected(self):
        cases = [
            ("replay-state.json", 'Path("replay-state.json").write_text("{}")'),
            ("github-data/merge.json", 'Path("github-data/merge.json").write_text("{}")'),
            ("knowledge-base/AGENTS.md", 'Path("knowledge-base/AGENTS.md").write_text("tampered")'),
            ("knowledge-base/Git/fileModes.md",
             'p = Path("knowledge-base/Git/fileModes.md"); p.parent.mkdir(); p.write_text("generic")'),
            ("knowledge-base/components/nested/sub.md",
             'p = Path("knowledge-base/components/nested/sub.md"); p.parent.mkdir(parents=True); p.write_text("nested")'),
            ("knowledge-base/components/notes.txt",
             'p = Path("knowledge-base/components/notes.txt"); p.parent.mkdir(exist_ok=True); p.write_text("txt")'),
            ("knowledge-base/HISTORY.md", 'Path("knowledge-base/HISTORY.md").unlink()'),
            ("knowledge-base/components/link.md",
             'p = Path("knowledge-base/components/link.md"); p.parent.mkdir(exist_ok=True); p.symlink_to("../INDEX.md")'),
        ]
        for expected_path, action in cases:
            with self.subTest(path=expected_path):
                self.set_agent(f"from pathlib import Path\nimport sys\nsys.stdin.read()\n{action}\n")
                with self.assertRaisesRegex(InitializationError, expected_path):
                    advance(self.ws, self.api)
                self.assertEqual(run_git(self.ws, "rev-list", "--count", "HEAD"), "1")
                self.assertEqual(run_git(self.ws, "status", "--porcelain"), "")

    def test_agent_edit_to_source_discards_iteration(self):
        self.set_agent("""
            from pathlib import Path
            Path("repository/bin").write_text("unexpected")
        """)
        with self.assertRaisesRegex(InitializationError, "repository/bin"):
            advance(self.ws, self.api)
        self.assertEqual(run_git(self.ws, "rev-list", "--count", "HEAD"), "1")
        self.assertEqual(run_git(self.ws, "status", "--porcelain"), "")

    def test_failure_and_dirty_workspace_do_not_advance(self):
        self.api.fail_blob = True
        with self.assertRaisesRegex(InitializationError, "Download failed"):
            advance(self.ws, self.api)
        self.assertEqual(run_git(self.ws, "status", "--porcelain"), "")
        self.assertEqual(run_git(self.ws, "rev-list", "--count", "HEAD"), "1")
        (self.ws / "notes").write_text("local")
        with self.assertRaisesRegex(InitializationError, "local changes"):
            advance(self.ws, self.api)
        self.assertEqual((self.ws / "notes").read_text(), "local")
