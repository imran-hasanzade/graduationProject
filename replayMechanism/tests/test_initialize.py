import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest

from replayMechanism.initialize import (
    GitHub, InitializationError, initialize, normalize_repository, parse_date,
)


START = "2024-01-01T00:00:00Z"
LATER = "2024-02-01T00:00:00Z"


class FakeGitHub:
    def __init__(self):
        self.requests = []

    def get(self, path, **params):
        self.requests.append(path)
        if path.endswith("/commits"):
            assert params["until"] == START
            return [{"sha": "a" * 40}]
        return {"default_branch": "main", "private": False}

    def pages(self, path, **params):
        self.requests.append(path)
        assert path == "/repos/owner/repo/commits"
        return [{"sha": "a" * 40, "parents": [], "commit": {"committer": {"date": START}}}]

    def snapshot(self, repository, sha, destination):
        (destination / ".gitignore").write_text("ignored.txt\n")
        (destination / "ignored.txt").write_text("Tracked upstream\n")
        (destination / "script.sh").write_text("#!/bin/sh\n")
        (destination / "script.sh").chmod(0o755)
        (destination / "link").symlink_to("ignored.txt")


class InitializationTests(unittest.TestCase):
    def test_workspace_is_complete_isolated_and_numbered(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            template = root / "template"
            template.mkdir()
            (template / "AGENTS.md").write_bytes(b"exact bytes\r\n")
            (template / "empty").mkdir()
            api = FakeGitHub()
            first = initialize("owner/repo", START, LATER, root, template, api)
            second = initialize("owner/repo", START, LATER, root, template, FakeGitHub())
            self.assertEqual(first.name, "agentWorkspace-1")
            self.assertEqual(second.name, "agentWorkspace-2")
            self.assertEqual((first / "knowledge-base/AGENTS.md").read_bytes(), b"exact bytes\r\n")
            self.assertTrue((first / "knowledge-base/empty").is_dir())
            self.assertTrue((first / "repository/link").is_symlink())
            self.assertTrue((first / "repository/script.sh").stat().st_mode & 0o111)
            def git(*args):
                return subprocess.check_output(["git", "-C", str(first), *args], text=True).strip()
            self.assertEqual(git("status", "--porcelain"), "")
            self.assertEqual(git("rev-list", "--count", "HEAD"), "1")
            self.assertEqual(git("remote"), "")
            self.assertIn("repository/ignored.txt", git("ls-files"))
            self.assertIn("knowledge-base/AGENTS.md", git("ls-files"))
            manifest = json.loads((first / "replay-state.json").read_text())
            self.assertEqual(manifest["github_data_mode"], "on-demand")
            self.assertEqual(list((first / "github-data").iterdir()), [])
            self.assertEqual(api.requests, ["/repos/owner/repo", "/repos/owner/repo/commits"])
            self.assertIn("replay-state.json", git("ls-files"))
            self.assertEqual(manifest["starting_commit"], "a" * 40)
            self.assertFalse((first / "repository/.git").exists())

    def test_failure_removes_only_new_workspace(self):
        class Broken(FakeGitHub):
            def snapshot(self, *args):
                raise InitializationError("Failed download")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            template = root / "template"
            template.mkdir()
            existing = root / "agentWorkspace-1"
            existing.mkdir()
            with self.assertRaises(InitializationError):
                initialize("owner/repo", START, LATER, root, template, Broken())
            self.assertTrue(existing.is_dir())
            self.assertFalse((root / "agentWorkspace-2").exists())

    def test_validation(self):
        self.assertEqual(normalize_repository("https://github.com/owner/repo.git"), "owner/repo")
        self.assertEqual(parse_date("2024-01-01"), parse_date(START))
        self.assertEqual(parse_date("2024-01-01T03:00:00+03:00"), parse_date(START))
        for value in ("../repo", "owner/..", "https://example.com/owner/repo"):
            with self.assertRaises(ValueError):
                normalize_repository(value)
        with self.assertRaises(ValueError):
            initialize("owner/repo", LATER, START)

    def test_api_pagination(self):
        class Paged(GitHub):
            def get(self, path, **params):
                return list(range(100)) if params["page"] == 1 else [100]
        self.assertEqual(list(Paged().pages("/items")), list(range(101)))

    def test_archive_extraction_and_traversal_rejection(self):
        class ArchiveGitHub(GitHub):
            def request(self, path, params=None):
                stream = io.BytesIO()
                with tarfile.open(fileobj=stream, mode="w:gz") as tar:
                    item = tarfile.TarInfo(self.filename)
                    payload = b"source"
                    item.size = len(payload)
                    tar.addfile(item, io.BytesIO(payload))
                stream.seek(0)
                return stream
        api = ArchiveGitHub()
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "repository"
            destination.mkdir()
            api.filename = "owner-repo-sha/src/main.py"
            api.snapshot("owner/repo", "sha", destination)
            self.assertEqual((destination / "src/main.py").read_text(), "source")
            for unsafe in ("root/../../escape", "root/.git/config"):
                api.filename = unsafe
                with self.assertRaises(InitializationError):
                    api.snapshot("owner/repo", "sha", destination)


if __name__ == "__main__":
    unittest.main()
