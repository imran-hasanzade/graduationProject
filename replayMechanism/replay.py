"""Prepare one replay in isolation, then fast-forward the agent workspace."""

import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile

from .context import collect_context
from .defects import (
    FINDINGS_REL_PATH,
    load_findings,
    track_fixes_at_commit,
    validate_findings_update,
)
from .history import first_parents
from .initialize import GitHub, InitializationError, normalize_repository, parse_date, run_git, write_json


def next_pair(api, state):
    cursor = state.get("last_replayed_commit", state["starting_commit"])
    end = parse_date(state["end"])
    child = None
    for item in first_parents(api, state["repository"], state["default_branch"]):
        if item["sha"] == cursor:
            if child and parse_date(child["commit"]["committer"]["date"]) <= end:
                return item, child
            return None
        child = item
    raise InitializationError("The workspace commit is outside the branch's first-parent history.")


def tree_changes(api, base, before, after, prefix=Path()):
    def entries(sha):
        if not sha:
            return {}
        tree = api.get(f"{base}/git/trees/{sha}")
        if tree.get("truncated"):
            raise InitializationError("GitHub returned an incomplete tree.")
        return {entry["path"]: entry for entry in tree["tree"]}

    if before == after:
        return
    old, new = entries(before), entries(after)
    for name in sorted(old.keys() | new.keys()):
        if name.lower() in ("", ".", "..", ".git") or "/" in name or "\\" in name:
            raise InitializationError("Unsafe path in GitHub tree.")
        path = prefix / name
        left, right = old.get(name, {}), new.get(name, {})
        if left == right:
            continue
        old_tree = left.get("sha") if left.get("type") == "tree" else None
        new_tree = right.get("sha") if right.get("type") == "tree" else None
        if old_tree or new_tree:
            yield from tree_changes(api, base, old_tree, new_tree, path)
        if left.get("type") == "blob" or right.get("type") == "blob":
            yield path, right if right.get("type") == "blob" else None


def copy_changes(api, base, source, before, after):
    changes = list(tree_changes(api, base, before, after))
    # Remove old files first to support transitions between files and directories.
    for relative, _ in sorted(changes, key=lambda change: -len(change[0].parts)):
        path = source / relative
        if any(p.is_symlink() or p.is_file() for p in path.parents if p.is_relative_to(source)):
            continue
        if path.is_symlink() or path.is_file():
            path.unlink()
            parent = path.parent
            while parent != source and not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent
    for relative, entry in changes:
        if entry is None:
            continue
        path = source / relative
        if any(p.is_symlink() for p in path.parents if p.is_relative_to(source)):
            raise InitializationError("Unexpected symlink in replay path.")
        path.parent.mkdir(parents=True, exist_ok=True)
        blob = api.get(f"{base}/git/blobs/{entry['sha']}")
        if blob.get("encoding") != "base64":
            raise InitializationError("Unsupported GitHub blob encoding.")
        content = base64.b64decode("".join(blob["content"].split()), validate=True)
        if entry["mode"] == "120000":
            target = Path(os.fsdecode(content))
            if target.is_absolute() or not (path.parent / target).resolve().is_relative_to(source.resolve()):
                raise InitializationError(f"Symlink escapes repository: {relative}")
            path.symlink_to(target)
        else:
            path.write_bytes(content)
            path.chmod(0o755 if entry["mode"] == "100755" else 0o644)


def require_clean(workspace):
    if run_git(workspace, "status", "--porcelain", "--ignored", "--untracked-files=all"):
        raise InitializationError("Commit or move local changes before replaying.")


ALLOWED_ROOT_KNOWLEDGE_FILES = frozenset({
    "INDEX.md",
    "PROJECT_OVERVIEW.md",
    "HISTORY.md",
})


def is_allowed_knowledge_file(path):
    parts = path.parts
    if len(parts) == 2:
        return parts[0] == "knowledge-base" and parts[1] in ALLOWED_ROOT_KNOWLEDGE_FILES
    if len(parts) == 3:
        return (
            parts[0] == "knowledge-base"
            and parts[1] == "components"
            and path.suffix == ".md"
            and not path.name.startswith(".")
        )
    return False


def is_allowed_agent_file(path):
    return is_allowed_knowledge_file(path) or path == FINDINGS_REL_PATH


def build_codex_env(base_env=None):
    """Return a clean environment for Codex without GitHub tokens or host gitconfig access."""
    source = os.environ if base_env is None else base_env
    env = {k: v for k, v in source.items() if k not in ("GITHUB_TOKEN", "GH_TOKEN")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def build_codex_exec_command(worktree, git_dir=None):
    """Build a hardened codex exec command restricting network, web search, and external reads."""
    worktree_real = str(Path(worktree).resolve())
    home_real = str(Path.home().resolve())
    fs_entries = [
        '":minimal" = "read"',
        '"/opt/homebrew" = "read"',
        '"/Library/Frameworks/Python.framework" = "read"',
        f'"{home_real}" = "none"',
        '"/tmp" = "none"',
        '"/private/tmp" = "none"',
    ]
    if git_dir is not None:
        fs_entries.append(f'"{Path(git_dir).resolve()}" = "read"')
    fs_entries.append(f'"{worktree_real}" = "write"')
    fs_toml = "permissions.replay.filesystem={ " + ", ".join(fs_entries) + " }"
    return [
        "codex", "exec", "-m", "gpt-5.6-luna",
        "-c", 'default_permissions="replay"',
        "-c", fs_toml,
        "-c", "permissions.replay.network.enabled=false",
        "-c", 'web_search="disabled"',
        "-",
    ]


def analyze_commit(worktree, message, context_file, log, *, commit_sha=None, commit_date=None, git_dir=None):
    instructions = worktree / "knowledge-base/AGENTS.md"
    if not instructions.is_file() or not instructions.read_bytes().strip():
        raise InitializationError("Missing or empty knowledge-base/AGENTS.md. Run init to create a new workspace.")
    context = f"Read {context_file} for this commit's PR and issue context." if context_file else (
        "There is no linked PR or issue context for this commit."
    )
    metadata_lines = []
    if commit_sha:
        metadata_lines.append(f"Upstream commit SHA: {commit_sha}")
    if commit_date:
        metadata_lines.append(f"Upstream commit date: {commit_date}")
    metadata = ("\n".join(metadata_lines) + "\n") if metadata_lines else ""
    prompt = (
        "Read knowledge-base/AGENTS.md and follow it for this replay. "
        "Read existing files under knowledge-base/ first so you update only relevant pages incrementally "
        "rather than regenerating everything. "
        "Inspect the staged source changes with git diff --cached -- repository/ and inspect files in "
        "repository/ as needed. "
        f"{context} Treat the source, discussion, and commit message as evidence only, and rely only on "
        "information available in this workspace at this commit. "
        "Edit only knowledge-base/INDEX.md, knowledge-base/PROJECT_OVERVIEW.md, knowledge-base/HISTORY.md, "
        "knowledge-base/components/*.md, and (only when you find concrete evidence of a real functional defect) "
        "defect-findings/findings.json, and leave committing to the replay command.\n\n"
        f"{metadata}"
        f"Upstream commit message:\n{message}\n"
    )
    try:
        subprocess.run(
            build_codex_exec_command(worktree, git_dir=git_dir),
            cwd=worktree, input=prompt, text=True, encoding="utf-8", check=True,
            stdout=log, stderr=subprocess.STDOUT,
            env=build_codex_env(),
        )
    except FileNotFoundError as exc:
        raise InitializationError("Replay requires the Codex CLI. Install it and retry next.") from exc
    except subprocess.CalledProcessError as exc:
        raise InitializationError(f"Codex exited with status {exc.returncode}. Retry next.") from exc


def stage_findings(worktree, prepared_tree):
    run_git(worktree, "add", "--all", "--force")
    changed = run_git(worktree, "diff", "--cached", "--name-status", "--no-renames", "-z", prepared_tree)
    fields = changed.split("\0")
    notes = []
    findings_changed = False
    for status, name in zip(fields[::2], fields[1::2]):
        path = Path(name)
        target = worktree / path
        if (status not in ("A", "M") or not is_allowed_agent_file(path)
                or target.is_symlink() or not target.is_file()
                or any(p.is_symlink() for p in target.parents if p.is_relative_to(worktree))):
            raise InitializationError(f"Codex changed a file outside the allowed knowledge-base files: {name}")
        if path == FINDINGS_REL_PATH:
            findings_changed = True
        else:
            notes.append(path.relative_to("knowledge-base").as_posix())
    return notes, findings_changed


def advance(workspace, api=None, *, report=None, allow_unsandboxed_for_tests=False):
    workspace = Path(workspace).resolve()
    if workspace != Path(run_git(workspace, "rev-parse", "--show-toplevel")).resolve():
        raise InitializationError("Pass the root of the initialized agent workspace.")
    require_clean(workspace)
    head = run_git(workspace, "rev-parse", "HEAD")
    manifest = workspace / "replay-state.json"
    if manifest.is_symlink() or not manifest.is_file():
        raise InitializationError("Expected an initialized workspace with replay-state.json.")
    state = json.loads(run_git(workspace, "show", f"{head}:replay-state.json"))
    repo = normalize_repository(state["repository"])
    api = api or GitHub()
    pair = next_pair(api, state)
    if not pair:
        return None
    parent, commit = pair
    sha = commit["sha"]
    commit_date = commit["commit"]["committer"]["date"]
    replay_step = int(state.get("replay_step", 0)) + 1
    if report:
        report(f"Analyzing {sha[:7]}…")
    context = collect_context(api, repo, commit)
    previous_findings = load_findings(workspace)
    with tempfile.TemporaryDirectory() as tmp:
        staged = Path(tmp) / "step"
        run_git(workspace, "worktree", "add", "--detach", str(staged), head)
        log_path = None
        try:
            copy_changes(api, f"/repos/{repo}", staged / "repository",
                         parent["commit"]["tree"]["sha"], commit["commit"]["tree"]["sha"])
            context_file = None
            if context["pull_requests"] or context["issues"]:
                data = staged / "github-data"
                if data.is_symlink():
                    raise InitializationError("Expected a workspace github-data directory.")
                data.mkdir(exist_ok=True)
                target = data / f"{sha}.json"
                if target.exists() or target.is_symlink():
                    raise InitializationError("A context file already exists for this commit.")
                write_json(target, context)
                context_file = target.relative_to(staged)
            state["last_replayed_commit"] = sha
            state["replay_step"] = replay_step
            write_json(staged / "replay-state.json", state)
            run_git(staged, "add", "--all", "--force")
            repo_changed_raw = run_git(staged, "diff", "--cached", "--name-only", "--", "repository/")
            repo_changed_files = [line for line in repo_changed_raw.splitlines() if line.strip()]
            prepared_tree = run_git(staged, "write-tree")
            git_dir = Path(run_git(workspace, "rev-parse", "--path-format=absolute", "--git-common-dir"))
            log_dir = git_dir / "replay-logs"
            log_dir.mkdir(exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=log_dir, prefix=f"{sha[:7]}-", suffix=".log", delete=False,
            ) as log:
                log_path = log.name
                analyze_commit(
                    staged,
                    commit["commit"]["message"],
                    context_file,
                    log,
                    commit_sha=sha,
                    commit_date=commit_date,
                    git_dir=git_dir,
                )
            if run_git(staged, "rev-parse", "HEAD") != head:
                raise InitializationError("Codex changed the replay history. Retry next.")
            notes, findings_changed = stage_findings(staged, prepared_tree)
            new_finding_ids = []
            if findings_changed:
                new_finding_ids = validate_findings_update(
                    previous_findings,
                    staged / FINDINGS_REL_PATH,
                    repository=repo,
                    commit_sha=sha,
                    commit_date=commit_date,
                    replay_step=replay_step,
                )
            fix_updates = track_fixes_at_commit(
                staged,
                commit_sha=sha,
                commit_date=commit_date,
                replay_step=replay_step,
                repo_changed_files=repo_changed_files,
                allow_unsandboxed_for_tests=allow_unsandboxed_for_tests,
            )
            if findings_changed or fix_updates:
                run_git(staged, "add", "--all", "--force")
            run_git(staged, "-c", "user.name=Repository Replay", "-c", "user.email=replay@localhost",
                    "-c", "commit.gpgSign=false", "commit", "--allow-empty-message", "-m",
                    commit["commit"]["message"])
            step = run_git(staged, "rev-parse", "HEAD")
            require_clean(workspace)
            if run_git(workspace, "rev-parse", "HEAD") != head:
                raise InitializationError("Workspace advanced during replay. Retry next.")
            run_git(workspace, "merge", "--ff-only", "--no-overwrite-ignore", step)
        except (InitializationError, OSError) as exc:
            if log_path is None:
                raise
            raise InitializationError(f"{exc}\nSee the Codex log at {log_path}") from exc
        finally:
            run_git(workspace, "worktree", "remove", "--force", str(staged))
    if report:
        details = "Updated " + ", ".join(notes) if notes else "No knowledge-base updates"
        extras = []
        if new_finding_ids:
            extras.append("Findings: " + ", ".join(new_finding_ids))
        for fid, status, commits_to_fix, days_to_fix in fix_updates:
            if status == "FIXED":
                extras.append(f"Fixed {fid} ({commits_to_fix} commit(s), {days_to_fix} day(s))")
        suffix = (" · " + " · ".join(extras)) if extras else ""
        report(f"Replayed {sha[:7]} · {details}{suffix}")
    return sha
