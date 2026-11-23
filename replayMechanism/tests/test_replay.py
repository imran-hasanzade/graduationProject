import base64
import json
from pathlib import Path
import tempfile
import unittest

from replayMechanism.initialize import InitializationError, initialize, run_git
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
        template = root / "template"
        template.mkdir()
        self.api = ReplayAPI()
        self.ws = initialize("test/project", "2024-01-02T18:00Z", "2024-01-04T12:00Z",
                             root, template, self.api)

    def test_first_parent_context_and_exhaustion(self):
        self.assertEqual(advance(self.ws, self.api), "merge")
        self.assertFalse((self.ws / "repository/old.txt").exists())
        binary = self.ws / "repository/bin"
        self.assertEqual(binary.read_bytes(), b"\x00\xff")
        self.assertTrue(binary.stat().st_mode & 0o111)
        ctx = json.loads((self.ws / "github-data/merge.json").read_text())
        self.assertEqual([c["body"] for c in ctx["pull_requests"][0]["comments"]], ["See #2"])
        self.assertEqual(ctx["issues"][0]["comments"][0]["body"], "How to reproduce")
        self.assertEqual(run_git(self.ws, "log", "-1", "--format=%B"), "Upstream merge")
        self.assertEqual(advance(self.ws, self.api), "empty")
        self.assertIsNone(advance(self.ws, self.api))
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
