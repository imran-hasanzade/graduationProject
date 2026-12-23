"""Public GitHub repository initialization, using only the Python standard library."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


from .history import first_parents

PROJECT_ROOT = Path(__file__).resolve().parent.parent
API_ROOT = "https://api.github.com"


class InitializationError(Exception):
    pass


def parse_date(value):
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Use YYYY-MM-DD or an ISO 8601 timestamp.") from exc
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def timestamp(value):
    return value.isoformat().replace("+00:00", "Z")


def normalize_repository(value):
    value = value.removesuffix("/").removesuffix(".git")
    value = value.removeprefix("https://github.com/")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value):
        raise ValueError("Repository must be OWNER/REPO or an https://github.com/OWNER/REPO URL.")
    if any(part in {".", ".."} for part in value.split("/")):
        raise ValueError("Invalid repository name.")
    return value


class GitHubNotFound(InitializationError):
    pass


class GitHub:
    def request(self, path, params=None):
        url = f"{API_ROOT}{path}"
        if params:
            url += "?" + urlencode(params)
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "repository-replay-initializer",
        }
        token = os.environ.get("GITHUB_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = Request(url, headers=headers)
        try:
            context = ssl.create_default_context()
            # Some python.org macOS installs have no bundled CA file. Load
            # the system CA bundle if the default trust store is empty.
            system_bundle = Path("/etc/ssl/cert.pem")
            if sys.platform == "darwin" and not context.get_ca_certs() and system_bundle.is_file():
                context.load_verify_locations(cafile=str(system_bundle))
            return urlopen(request, timeout=60, context=context)
        except HTTPError as exc:
            if exc.code == 404:
                raise GitHubNotFound(f"GitHub could not find {path}.") from exc
            if exc.code in (403, 429):
                reset = exc.headers.get("X-RateLimit-Reset")
                detail = ""
                if reset and reset.isdigit():
                    detail = " Reset: " + timestamp(datetime.fromtimestamp(int(reset), timezone.utc))
                raise InitializationError(
                    "GitHub denied the request or its unauthenticated API limit was reached."
                    + detail + " Retry later. No authentication is used."
                ) from exc
            raise InitializationError(f"GitHub returned HTTP {exc.code} for {path}.") from exc
        except (URLError, TimeoutError) as exc:
            raise InitializationError(f"Cannot reach GitHub: {exc}") from exc

    def get(self, path, **params):
        with self.request(path, params) as response:
            return json.load(response)

    def pages(self, path, **params):
        page = 1
        while True:
            batch = self.get(path, **params, per_page=100, page=page)
            if page == 1 and path.endswith("/commits") and "sha" in params and batch:
                # Keep later pages on the same history if the branch advances.
                params["sha"] = batch[0]["sha"]
            yield from batch
            if len(batch) < 100:
                return
            page += 1

    def snapshot(self, repository, sha, destination):
        with self.request(f"/repos/{repository}/tarball/{sha}") as response:
            with tempfile.TemporaryFile() as archive:
                shutil.copyfileobj(response, archive)
                archive.seek(0)
                with tarfile.open(fileobj=archive, mode="r:gz") as tar:
                    members = tar.getmembers()
                    if not members:
                        raise InitializationError("GitHub returned an empty archive.")
                    # GitHub archives have one enclosing directory. The data filter
                    # rejects traversal and escaping links; source .git entries are excluded.
                    root = members[0].name.split("/")[0]
                    selected = []
                    for member in members:
                        parts = member.name.split("/")
                        if parts[0] != root or ".." in parts or ".git" in parts:
                            raise InitializationError("Unsafe repository archive path.")
                        if len(parts) == 1 or not "/".join(parts[1:]):
                            continue
                        member.name = "/".join(parts[1:])
                        if member.islnk():
                            member.linkname = member.linkname.removeprefix(root + "/")
                        selected.append(member)
                    tar.extractall(destination, members=selected, filter="data")



def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def run_git(workspace, *args):
    try:
        return subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-C", str(workspace), *args],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
    except subprocess.CalledProcessError as exc:
        raise InitializationError(f"Git failed: {exc.stderr.strip()}") from exc


def initialize(repository, start, end, output_root=PROJECT_ROOT, template=None, api=None):
    repository = normalize_repository(repository)
    start, end = parse_date(start), parse_date(end)
    if end < start:
        raise ValueError("End date must be at or after start date.")
    if sys.version_info < (3, 12):
        raise InitializationError("Python 3.12 or newer is required.")
    if not shutil.which("git"):
        raise InitializationError("Git is required.")
    template = Path(template) if template is not None else PROJECT_ROOT / "knowledge-base-structure"
    if not template.is_dir():
        raise InitializationError(f"Knowledge-base template not found: {template}")
    if any(p.name == ".git" for p in template.rglob("*")):
        raise InitializationError("Knowledge-base template must not contain a nested .git directory.")
    api = api or GitHub()
    base = f"/repos/{repository}"
    metadata = api.get(base)
    if metadata.get("private"):
        raise InitializationError("Only public repositories are supported.")
    branch = metadata["default_branch"]
    baseline = next((item for item in first_parents(api, repository, branch)
                     if parse_date(item["commit"]["committer"]["date"]) <= start), None)
    if baseline is None:
        raise InitializationError("No commit exists on the default branch at or before the start date.")
    sha = baseline["sha"]
    output_root = Path(output_root).resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    index = 1
    while True:
        workspace = output_root / f"agentWorkspace-{index}"
        try:
            workspace.mkdir()
            break
        except FileExistsError:
            index += 1
    try:
        print(f"Initializing {workspace.name} from {repository} at {sha}", flush=True)
        data = workspace / "github-data"
        data.mkdir()
        shutil.copytree(template, workspace / "knowledge-base", symlinks=True)
        source = workspace / "repository"
        source.mkdir()
        api.snapshot(repository, sha, source)
        write_json(workspace / "replay-state.json", {
            "schema_version": 1, "repository": repository,
            "repository_url": f"https://github.com/{repository}",
            "default_branch": branch, "starting_commit": sha,
            "start": timestamp(start), "end": timestamp(end),
            "github_data_mode": "on-demand", "replay_step": 0,
        })
        run_git(workspace, "init", "--initial-branch=main", "--template=")
        # Force-add to capture source files even when source .gitignore rules match.
        run_git(workspace, "add", "--force", "--all")
        run_git(workspace, "-c", "user.name=Repository Replay", "-c",
                "user.email=replay@localhost", "-c", "commit.gpgSign=false",
                "commit", "-m", f"Initialize {repository} at {timestamp(start)}")
        return workspace
    except BaseException:
        shutil.rmtree(workspace)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Create a new numbered agent workspace")
    init.add_argument("repository", help="OWNER/REPO or a GitHub HTTPS URL")
    init.add_argument("--start", required=True, help="UTC date or ISO timestamp (inclusive)")
    init.add_argument("--end", required=True, help="Replay end date or ISO timestamp")
    replay = commands.add_parser("next", help="Replay one first-parent commit")
    replay.add_argument("workspace", type=Path)
    verify = commands.add_parser("verify", help="Generate and run isolated regression tests for [UNVERIFIED] findings")
    verify.add_argument("workspace", type=Path)
    verify.add_argument("--finding", default=None, help="Verify a single finding ID")
    report_cmd = commands.add_parser("report", help="Print or write the defect verification results report")
    report_cmd.add_argument("workspace", type=Path)
    report_cmd.add_argument("--output", type=Path, default=None, help="Optional Markdown file path")
    args = parser.parse_args(argv)
    try:
        if args.command == "next":
            from .replay import advance
            result = advance(args.workspace, report=lambda line: print(line, flush=True))
            if result is None:
                print("Replay complete.")
            return 0
        if args.command == "verify":
            from .defects import verify_findings
            verify_findings(args.workspace, finding_id=args.finding, report=lambda line: print(line, flush=True))
            return 0
        if args.command == "report":
            from .defects import build_results_report
            content = build_results_report(args.workspace)
            if args.output:
                args.output.write_text(content, encoding="utf-8")
                print(f"Wrote report to {args.output}")
            else:
                print(content, end="")
            return 0
        workspace = initialize(args.repository, args.start, args.end)
    except (InitializationError, ValueError, OSError, tarfile.TarError) as exc:
        print(f"{args.command} failed: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(f"{args.command} cancelled.", file=sys.stderr)
        return 130
    print(f"Initialization complete. Created {workspace} with an initial local commit.")
    print(f"python3 -m replayMechanism next {shlex.quote(str(workspace))}")
    return 0
