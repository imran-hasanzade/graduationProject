import os
from pathlib import Path
import tempfile
import unittest

from replayMechanism.context import collect_context
from replayMechanism.replay import build_codex_env, build_codex_exec_command


class FakeContextAPI:
    def pages(self, path, **params):
        if path.endswith("/commits/sha1/pulls"):
            return [{"number": 1}]
        if path.endswith("/issues/1/comments"):
            return [
                {"created_at": "2025-02-20T10:00:00Z", "updated_at": "2025-02-20T10:00:00Z", "body": "Before commit"},
                {"created_at": "2025-02-20T12:00:00Z", "updated_at": "2025-02-25T10:00:00Z", "body": "Edited after commit"},
                {"created_at": "2025-02-24T10:00:00Z", "updated_at": "2025-02-24T10:00:00Z", "body": "Future comment"},
            ]
        return []

    def get(self, path, **params):
        if path.endswith("/pulls/1"):
            return {
                "number": 1,
                "title": "PR 1",
                "body": "PR description",
                "created_at": "2025-02-20T09:00:00Z",
                "updated_at": "2025-02-26T00:00:00Z",
                "html_url": "https://github.com/o/r/pull/1",
                "user": {"login": "dev"},
            }
        raise AssertionError(path)


class IsolationTests(unittest.TestCase):
    def test_codex_env_strips_github_tokens_and_blocks_host_gitconfig(self):
        env = build_codex_env({
            "PATH": "/usr/bin",
            "GITHUB_TOKEN": "gho_secret_token",
            "GH_TOKEN": "gho_secret_token_2",
        })
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertNotIn("GH_TOKEN", env)
        self.assertEqual(env["PYTHONDONTWRITEBYTECODE"], "1")
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], "/dev/null")
        self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")

    def test_codex_exec_command_enforces_replay_permission_profile(self):
        with tempfile.TemporaryDirectory() as td:
            wt = Path(td) / "step"
            gd = Path(td) / "git"
            wt.mkdir()
            gd.mkdir()
            cmd = build_codex_exec_command(wt, git_dir=gd)
            joined = " ".join(cmd)
            self.assertIn('default_permissions="replay"', cmd)
            self.assertIn("permissions.replay.network.enabled=false", cmd)
            self.assertIn('web_search="disabled"', cmd)
            self.assertIn(f'"{Path.home().resolve()}" = "none"', joined)
            self.assertIn('"/tmp" = "none"', joined)
            self.assertIn('"/private/tmp" = "none"', joined)
            self.assertIn(f'"{gd.resolve()}" = "read"', joined)
            self.assertIn(f'"{wt.resolve()}" = "write"', joined)

    def test_context_filters_future_comments_and_flags_post_commit_edits(self):
        commit = {
            "sha": "sha1",
            "commit": {
                "committer": {"date": "2025-02-21T10:30:36Z"},
                "message": "Commit message",
            },
        }
        ctx = collect_context(FakeContextAPI(), "o/r", commit)
        pr = ctx["pull_requests"][0]
        self.assertTrue(pr.get("edited_after_commit"))
        self.assertEqual([c["body"] for c in pr["comments"]], ["Before commit", "Edited after commit"])
        self.assertFalse(pr["comments"][0].get("edited_after_commit", False))
        self.assertTrue(pr["comments"][1].get("edited_after_commit"))


if __name__ == "__main__":
    unittest.main()
