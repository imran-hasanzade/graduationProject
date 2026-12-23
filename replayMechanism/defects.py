"""Structured defect detection, isolated regression test verification, fix tracking, and metrics."""

import ast
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from .initialize import InitializationError, parse_date, run_git, timestamp, write_json

FINDINGS_REL_PATH = Path("defect-findings/findings.json")
TESTS_REL_DIR = Path("defect-findings/tests")
RUNS_REL_DIR = Path("defect-findings/runs")

ALLOWED_STATUSES = frozenset({
    "[UNVERIFIED]",
    "VERIFIED_DEFECT",
    "FALSE_POSITIVE",
    "INCONCLUSIVE",
})

REQUIRED_FINDING_FIELDS = ("id", "description", "affected_files", "evidence", "expected_behavior")
FINDING_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,39}$")

# Environment/tooling error patterns that indicate an inconclusive run rather than a reproduced defect.
INCONCLUSIVE_PATTERNS = (
    "ModuleNotFoundError:",
    "ImportError:",
    "SyntaxError:",
    "IndentationError:",
    "PermissionError:",
    "No module named ",
    "Ran 0 tests",
)

ASSERTION_FAILURE_RE = re.compile(r"FAILED\s*\([^)]*failures=([1-9]\d*)")
ERROR_FAILURE_RE = re.compile(r"FAILED\s*\([^)]*errors=([1-9]\d*)")
RAN_TESTS_RE = re.compile(r"Ran\s+(\d+)\s+tests?\s+in\s+")
SKIPPED_RE = re.compile(r"skipped=(\d+)")
TOKENS_USED_RE = re.compile(r"tokens used\s*\n\s*([0-9,]+)", re.IGNORECASE)


def default_findings_doc():
    return {"schema_version": 1, "findings": []}


def load_findings(workspace):
    path = Path(workspace) / FINDINGS_REL_PATH
    if not path.exists():
        return default_findings_doc()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InitializationError(f"Invalid {FINDINGS_REL_PATH}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise InitializationError(f"{FINDINGS_REL_PATH} must be a JSON object with a 'findings' list.")
    return data


def save_findings(workspace, data):
    path = Path(workspace) / FINDINGS_REL_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, data)
    return path


def _normalize_affected_files(value):
    if isinstance(value, list) and value:
        cleaned = []
        for item in value:
            if isinstance(item, str) and item.strip():
                cleaned.append(item.strip())
            elif isinstance(item, dict) and str(item.get("path", "")).strip():
                entry = {"path": str(item["path"]).strip()}
                if item.get("location"):
                    entry["location"] = str(item["location"]).strip()
                cleaned.append(entry)
        if cleaned:
            return cleaned
    raise InitializationError("Each defect finding must include a non-empty 'affected_files' list.")


def validate_findings_update(
    previous_doc,
    candidate_path,
    *,
    repository,
    commit_sha,
    commit_date,
    replay_step,
):
    """Validate Codex's edits to defect-findings/findings.json and normalize new findings."""
    try:
        candidate = json.loads(Path(candidate_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InitializationError(f"Codex wrote invalid JSON to {FINDINGS_REL_PATH}: {exc}") from exc

    if not isinstance(candidate, dict) or not isinstance(candidate.get("findings"), list):
        raise InitializationError(f"{FINDINGS_REL_PATH} must contain a JSON object with a 'findings' list.")

    prev_list = previous_doc.get("findings", []) if isinstance(previous_doc, dict) else []
    prev_by_id = {f["id"]: f for f in prev_list if isinstance(f, dict) and "id" in f}

    seen_ids = set()
    normalized = []
    new_ids = []

    for raw in candidate["findings"]:
        if not isinstance(raw, dict):
            raise InitializationError(f"Every entry in {FINDINGS_REL_PATH} must be a JSON object.")
        fid = raw.get("id")
        if not isinstance(fid, str) or not FINDING_ID_RE.fullmatch(fid):
            raise InitializationError(f"Invalid defect finding ID: {fid!r}")
        if fid in seen_ids:
            raise InitializationError(f"Duplicate defect finding ID: {fid}")
        seen_ids.add(fid)

        if fid in prev_by_id:
            # Preserve existing findings verbatim so Codex cannot rewrite prior history or test results.
            normalized.append(prev_by_id[fid])
            continue

        for field in REQUIRED_FINDING_FIELDS:
            val = raw.get(field)
            if val is None or (isinstance(val, str) and not val.strip()):
                raise InitializationError(f"Defect finding {fid} is missing required field '{field}'.")

        status = raw.get("verification_status", "[UNVERIFIED]")
        if status != "[UNVERIFIED]":
            raise InitializationError(
                f"New defect finding {fid} must start with verification_status '[UNVERIFIED]', got {status!r}."
            )

        entry = {
            "id": fid,
            "repository": repository,
            "title": str(raw.get("title") or raw["description"][:80]).strip(),
            "description": str(raw["description"]).strip(),
            "introduced_commit": raw.get("introduced_commit") or None,
            "detection_commit": commit_sha,
            "detection_date": commit_date,
            "detection_step": replay_step,
            "affected_files": _normalize_affected_files(raw["affected_files"]),
            "evidence": str(raw["evidence"]).strip(),
            "expected_behavior": str(raw["expected_behavior"]).strip(),
            "verification_status": "[UNVERIFIED]",
            "initial_test": None,
            "fix_tracking": {
                "fixed_commit": None,
                "fixed_date": None,
                "fixed_step": None,
                "post_fix_test": None,
                "commits_to_fix": None,
                "days_to_fix": None,
                "meaningful_fix_note": None,
            },
            "history": [],
        }
        normalized.append(entry)
        new_ids.append(fid)

    missing_prev = set(prev_by_id) - seen_ids
    if missing_prev:
        raise InitializationError(
            f"Codex removed existing defect findings from {FINDINGS_REL_PATH}: {sorted(missing_prev)}"
        )

    cleaned_doc = {"schema_version": 1, "findings": normalized}
    write_json(Path(candidate_path), cleaned_doc)
    return new_ids


def test_file_for_finding(finding_id):
    safe = re.sub(r"[^A-Za-z0-9_]", "_", finding_id.lower())
    return TESTS_REL_DIR / f"test_{safe}.py"


def has_meaningful_assertions(test_code):
    """Check that generated test code defines at least one unittest test method with real assertions."""
    try:
        tree = ast.parse(test_code)
    except SyntaxError:
        return False, "Generated test has a Python syntax error."

    test_methods = []
    has_assertion = False
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            test_methods.append(node.name)
            for child in ast.walk(node):
                if isinstance(child, ast.Assert):
                    has_assertion = True
                elif isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
                    name = child.func.attr
                    if name.startswith("assert") and name != "fail":
                        has_assertion = True
    if not test_methods:
        return False, "Generated test defines no test_* methods."
    if not has_assertion:
        return False, "Generated test contains no meaningful assertion (e.g., assertEqual, assertRaises)."
    return True, None


def classify_test_result(exit_code, stdout, stderr, *, timed_out=False, sandbox_error=None):
    """Classify a regression test execution as PASS, FAIL, or INCONCLUSIVE."""
    if sandbox_error:
        return "INCONCLUSIVE", f"Sandbox error: {sandbox_error}"
    if timed_out:
        return "INCONCLUSIVE", "Test execution timed out."

    combined = f"{stdout}\n{stderr}"
    ran_match = RAN_TESTS_RE.search(combined)
    ran_count = int(ran_match.group(1)) if ran_match else 0
    skipped_match = SKIPPED_RE.search(combined)
    skipped_count = int(skipped_match.group(1)) if skipped_match else 0

    if ran_count == 0:
        for pat in INCONCLUSIVE_PATTERNS:
            if pat in combined:
                return "INCONCLUSIVE", f"Environment or setup issue detected ({pat.strip()})."
        return "INCONCLUSIVE", "No unittest test cases were executed."

    if skipped_count >= ran_count:
        return "INCONCLUSIVE", "All executed tests were skipped."

    if exit_code == 0:
        return "PASS", f"All {ran_count} test(s) passed ({skipped_count} skipped)."

    for pat in ("ModuleNotFoundError:", "ImportError:", "SyntaxError:", "IndentationError:", "PermissionError:"):
        if pat in combined:
            return "INCONCLUSIVE", f"Environment or import error prevented reliable verification ({pat.strip()})."

    if ASSERTION_FAILURE_RE.search(combined):
        return "FAIL", "Assertion failure reproduced the suspected defect."

    if ERROR_FAILURE_RE.search(combined):
        return "FAIL", "Runtime exception inside tested code reproduced the suspected defect."

    return "INCONCLUSIVE", f"Test exited with code {exit_code} without a clear unittest assertion result."


def _resolve_sandbox_python():
    """Return a Python executable outside $HOME so macOS Seatbelt can exec it without allowing $HOME reads."""
    home = Path.home().resolve()
    candidates = [
        Path(sys.executable).resolve(),
        Path(sys.base_prefix).resolve() / "bin" / "python3",
        Path("/usr/bin/python3"),
    ]
    which_py = shutil.which("python3")
    if which_py:
        candidates.append(Path(which_py).resolve())
    for cand in candidates:
        if cand.is_file() and not cand.is_relative_to(home):
            return str(cand)
    return str(Path(sys.executable).resolve())


def _build_seatbelt_profile(sandbox_root, writable_tmp):
    """Create a strict macOS Seatbelt profile: no network, no home read/write, write only to scratch."""
    home = str(Path.home().resolve())
    root = str(Path(sandbox_root).resolve())
    tmp = str(Path(writable_tmp).resolve())
    return "\n".join([
        "(version 1)",
        "(deny default)",
        "(allow process-exec process-fork signal sysctl-read mach-lookup)",
        "(deny network*)",
        "(allow file-read*)",
        f'(deny file-read* (subpath "{home}"))',
        f'(allow file-read* (subpath "{root}"))',
        f'(allow file-write* (subpath "{tmp}") (literal "/dev/null"))',
    ]) + "\n"


def _make_readonly(root):
    for dirpath, dirnames, filenames in os.walk(root):
        for fname in filenames:
            p = Path(dirpath) / fname
            if not p.is_symlink():
                try:
                    p.chmod(0o444)
                except OSError:
                    pass


def _make_writable(root):
    for dirpath, dirnames, filenames in os.walk(root):
        for name in filenames + dirnames:
            p = Path(dirpath) / name
            if not p.is_symlink():
                try:
                    p.chmod(0o700 if p.is_dir() else 0o600)
                except OSError:
                    pass


def execute_regression_test(
    repo_dir,
    test_path,
    *,
    timeout_seconds=20,
    cpu_limit_seconds=15,
    allow_unsandboxed_for_tests=False,
):
    """Execute a generated unittest file against a read-only copy of repo_dir inside an OS sandbox."""
    repo_dir = Path(repo_dir).resolve()
    test_path = Path(test_path).resolve()
    test_code = test_path.read_text(encoding="utf-8")

    ok_ast, ast_reason = has_meaningful_assertions(test_code)
    if not ok_ast:
        return {
            "status": "INCONCLUSIVE",
            "reason": ast_reason,
            "command": [],
            "exit_code": None,
            "stdout": "",
            "stderr": "",
            "sandbox_mode": "not-run",
            "executed_at": timestamp(datetime.now(timezone.utc)),
        }

    with tempfile.TemporaryDirectory(prefix="defect_verify_") as td:
        sandbox_root = Path(td).resolve()
        repo_copy = sandbox_root / "repository"
        test_copy_dir = sandbox_root / "defect-findings" / "tests"
        writable_tmp = sandbox_root / "tmp"
        test_copy_dir.mkdir(parents=True)
        writable_tmp.mkdir()

        shutil.copytree(repo_dir, repo_copy, symlinks=True)
        test_copy = test_copy_dir / test_path.name
        shutil.copy2(test_path, test_copy)

        # Tiny runner wrapper that applies resource limits before invoking unittest.
        runner = sandbox_root / "_runner.py"
        runner.write_text(
            "import resource, sys, unittest\n"
            f"resource.setrlimit(resource.RLIMIT_CPU, ({int(cpu_limit_seconds)}, {int(cpu_limit_seconds)}))\n"
            "resource.setrlimit(resource.RLIMIT_FSIZE, (10 * 1024 * 1024, 10 * 1024 * 1024))\n"
            "suite = unittest.defaultTestLoader.discover(sys.argv[1], pattern=sys.argv[2])\n"
            "result = unittest.TextTestRunner(verbosity=2).run(suite)\n"
            "raise SystemExit(0 if result.wasSuccessful() else 1)\n",
            encoding="utf-8",
        )
        _make_readonly(repo_copy)

        py_paths = []
        if (repo_copy / "src").is_dir():
            py_paths.append(str(repo_copy / "src"))
        py_paths.append(str(repo_copy))

        env = {
            "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "PYTHONPATH": os.pathsep.join(py_paths),
            "HOME": str(writable_tmp),
            "TMPDIR": str(writable_tmp),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

        sandbox_exec = shutil.which("sandbox-exec") or ("/usr/bin/sandbox-exec" if Path("/usr/bin/sandbox-exec").is_file() else None)
        python_bin = _resolve_sandbox_python() if (sandbox_exec and sys.platform == "darwin" and not allow_unsandboxed_for_tests) else sys.executable
        base_cmd = [python_bin, str(runner), str(test_copy_dir), test_copy.name]

        if sandbox_exec and sys.platform == "darwin" and not allow_unsandboxed_for_tests:
            profile_path = sandbox_root / "profile.sb"
            profile_path.write_text(_build_seatbelt_profile(sandbox_root, writable_tmp), encoding="utf-8")
            cmd = [sandbox_exec, "-f", str(profile_path), *base_cmd]
            sandbox_mode = "macos-seatbelt"
        elif allow_unsandboxed_for_tests:
            cmd = base_cmd
            sandbox_mode = "test-harness-unsandboxed"
        else:
            _make_writable(repo_copy)
            return {
                "status": "INCONCLUSIVE",
                "reason": "Safe OS sandbox (sandbox-exec) is unavailable; refusing to run untrusted generated test unsandboxed.",
                "command": base_cmd,
                "exit_code": None,
                "stdout": "",
                "stderr": "",
                "sandbox_mode": "unavailable",
                "executed_at": timestamp(datetime.now(timezone.utc)),
            }

        try:
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=writable_tmp,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                )
            except subprocess.TimeoutExpired as exc:
                return {
                    "status": "INCONCLUSIVE",
                    "reason": f"Test execution exceeded {timeout_seconds}s timeout.",
                    "command": cmd,
                    "exit_code": None,
                    "stdout": exc.stdout or "",
                    "stderr": exc.stderr or "",
                    "sandbox_mode": sandbox_mode,
                    "executed_at": timestamp(datetime.now(timezone.utc)),
                }

            if sandbox_mode == "macos-seatbelt" and "sandbox_apply: Operation not permitted" in (proc.stderr or ""):
                return {
                    "status": "INCONCLUSIVE",
                    "reason": "OS sandbox could not be applied (nested sandbox restriction); refusing to run unsandboxed.",
                    "command": cmd,
                    "exit_code": proc.returncode,
                    "stdout": proc.stdout,
                    "stderr": proc.stderr,
                    "sandbox_mode": "macos-seatbelt-denied",
                    "executed_at": timestamp(datetime.now(timezone.utc)),
                }

            status, reason = classify_test_result(proc.returncode, proc.stdout, proc.stderr)
            return {
                "status": status,
                "reason": reason,
                "command": cmd,
                "exit_code": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "sandbox_mode": sandbox_mode,
                "executed_at": timestamp(datetime.now(timezone.utc)),
            }
        finally:
            _make_writable(repo_copy)


def generate_regression_test(workspace, finding, *, report=None):
    """Invoke Codex in an isolated temporary worktree to write one targeted unittest regression test."""
    workspace = Path(workspace).resolve()
    head = run_git(workspace, "rev-parse", "HEAD")
    rel_test = test_file_for_finding(finding["id"])

    git_dir = Path(run_git(workspace, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    log_dir = git_dir / "replay-logs"
    log_dir.mkdir(exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        staged = Path(tmp) / "gen"
        run_git(workspace, "worktree", "add", "--detach", str(staged), head)
        log_path = None
        try:
            prepared_tree = run_git(staged, "write-tree")
            prompt = (
                "Write a targeted Python unittest regression test for ONE suspected defect.\n"
                f"Create ONLY the file `{rel_test.as_posix()}`.\n"
                "Rules:\n"
                "1. Use ONLY the Python standard library (`unittest`, etc.) and the code inside `repository/`.\n"
                "2. Assume `repository/src` (if present) and `repository/` are already on `PYTHONPATH` when run.\n"
                "3. Test the EXPECTED correct behavior so the test FAILS with a meaningful assertion when the defect "
                "is present and PASSES once the defect is fixed.\n"
                "4. Do NOT use network access, external packages, or modify any file in `repository/`, "
                "`knowledge-base/`, `github-data/`, or `replay-state.json`.\n"
                "5. Do NOT run `git commit`.\n\n"
                f"Finding ID: {finding['id']}\n"
                f"Description: {finding['description']}\n"
                f"Affected files: {json.dumps(finding['affected_files'])}\n"
                f"Evidence: {finding['evidence']}\n"
                f"Expected behavior: {finding['expected_behavior']}\n"
            )
            with tempfile.NamedTemporaryFile(
                dir=log_dir, prefix=f"gen-{finding['id']}-", suffix=".log", delete=False,
            ) as log:
                log_path = log.name
                from .replay import build_codex_env, build_codex_exec_command
                try:
                    subprocess.run(
                        build_codex_exec_command(staged, git_dir=git_dir),
                        cwd=staged, input=prompt, text=True, encoding="utf-8", check=True,
                        stdout=log, stderr=subprocess.STDOUT,
                        env=build_codex_env(),
                    )
                except FileNotFoundError as exc:
                    raise InitializationError("Test generation requires the Codex CLI.") from exc
                except subprocess.CalledProcessError as exc:
                    raise InitializationError(f"Codex exited with status {exc.returncode} during test generation.") from exc

            if run_git(staged, "rev-parse", "HEAD") != head:
                raise InitializationError("Codex modified git history during test generation.")

            run_git(staged, "add", "--all", "--force")
            changed = run_git(staged, "diff", "--cached", "--name-status", "--no-renames", "-z", prepared_tree)
            fields = changed.split("\0")
            changed_files = [(s, n) for s, n in zip(fields[::2], fields[1::2]) if n]
            if not changed_files:
                raise InitializationError(f"Codex did not create {rel_test.as_posix()}.")
            for status, name in changed_files:
                target = staged / name
                if (status not in ("A", "M") or Path(name) != rel_test
                        or target.is_symlink() or not target.is_file()):
                    raise InitializationError(
                        f"Codex modified a disallowed file during test generation: {name}"
                    )

            dest = workspace / rel_test
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(staged / rel_test, dest)
            if report:
                report(f"Generated {rel_test.as_posix()} for {finding['id']}")
            return dest, log_path
        except (InitializationError, OSError) as exc:
            if log_path is None:
                raise
            raise InitializationError(f"{exc}\nSee the Codex log at {log_path}") from exc
        finally:
            run_git(workspace, "worktree", "remove", "--force", str(staged))


def calculate_lead_time(detection_step, detection_date, fixed_step, fixed_date):
    """Return (commits_to_fix, days_to_fix) from real replay step indices and ISO timestamps."""
    commits = max(0, int(fixed_step) - int(detection_step))
    delta = parse_date(fixed_date) - parse_date(detection_date)
    days = round(max(0.0, delta.total_seconds() / 86400.0), 2)
    return commits, days


def _save_run_record(root, finding_id, commit_sha, test_rel_path, test_code, run_result):
    run_dir = Path(root) / RUNS_REL_DIR
    run_dir.mkdir(parents=True, exist_ok=True)
    record_path = run_dir / f"{finding_id}-{commit_sha[:7]}.json"
    write_json(record_path, {
        "finding_id": finding_id,
        "commit": commit_sha,
        "test_file": Path(test_rel_path).as_posix(),
        "test_code": test_code,
        **run_result,
    })
    return record_path.relative_to(root).as_posix()


def verify_findings(
    workspace,
    *,
    finding_id=None,
    report=None,
    allow_unsandboxed_for_tests=False,
    include_inconclusive=False,
):
    """Generate (if missing) and execute regression tests for unverified findings, then commit results."""
    workspace = Path(workspace).resolve()
    if run_git(workspace, "status", "--porcelain", "--ignored", "--untracked-files=all"):
        raise InitializationError("Commit or move local changes before running verify.")

    state = json.loads((workspace / "replay-state.json").read_text(encoding="utf-8"))
    current_sha = state.get("last_replayed_commit", state["starting_commit"])
    doc = load_findings(workspace)
    findings = doc.get("findings", [])

    allowed_statuses = {"[UNVERIFIED]", "INCONCLUSIVE"} if include_inconclusive else {"[UNVERIFIED]"}
    targets = [
        f for f in findings
        if (finding_id is None or f["id"] == finding_id)
        and f.get("verification_status") in allowed_statuses
    ]
    if not targets:
        if report:
            report("No [UNVERIFIED] defect findings to verify.")
        return []

    results = []
    for finding in targets:
        fid = finding["id"]
        rel_test = test_file_for_finding(fid)
        abs_test = workspace / rel_test
        if not abs_test.is_file():
            if report:
                report(f"Generating regression test for {fid}…")
            generate_regression_test(workspace, finding, report=report)

        if report:
            report(f"Running regression test for {fid} in isolated sandbox…")
        run_result = execute_regression_test(
            workspace / "repository",
            abs_test,
            allow_unsandboxed_for_tests=allow_unsandboxed_for_tests,
        )
        test_code = abs_test.read_text(encoding="utf-8")
        run_record = _save_run_record(workspace, fid, current_sha, rel_test, test_code, run_result)

        finding["initial_test"] = {
            "test_file": rel_test.as_posix(),
            "run_record": run_record,
            **run_result,
        }
        finding["history"].append({
            "commit": current_sha,
            "commit_date": finding["detection_date"],
            "step": state.get("replay_step", finding.get("detection_step", 0)),
            "status": run_result["status"],
            "exit_code": run_result["exit_code"],
        })

        if run_result["status"] == "FAIL":
            # A failing test grounded in documented expected_behavior & evidence confirms reproducibility.
            finding["verification_status"] = "VERIFIED_DEFECT"
        elif run_result["status"] == "PASS":
            finding["verification_status"] = "FALSE_POSITIVE"
        else:
            finding["verification_status"] = "INCONCLUSIVE"

        results.append((fid, run_result["status"], finding["verification_status"]))
        if report:
            report(f"Verified {fid} · test={run_result['status']} · status={finding['verification_status']}")

    save_findings(workspace, doc)
    run_git(workspace, "add", "--all", "--force")
    run_git(
        workspace,
        "-c", "user.name=Repository Replay",
        "-c", "user.email=replay@localhost",
        "-c", "commit.gpgSign=false",
        "commit", "-m", f"Verify defect findings at {current_sha[:7]}",
    )
    return results


def track_fixes_at_commit(
    worktree,
    *,
    commit_sha,
    commit_date,
    replay_step,
    repo_changed_files,
    allow_unsandboxed_for_tests=False,
):
    """Rerun preserved regression tests for open verified defects on the newly replayed commit."""
    worktree = Path(worktree)
    doc = load_findings(worktree)
    findings = doc.get("findings", [])
    updated = []

    for finding in findings:
        initial = finding.get("initial_test") or {}
        fix = finding.get("fix_tracking") or {}
        if initial.get("status") != "FAIL" or fix.get("fixed_commit"):
            continue

        rel_test = initial.get("test_file")
        if not rel_test:
            continue
        abs_test = worktree / rel_test
        if not abs_test.is_file():
            continue

        run_result = execute_regression_test(
            worktree / "repository",
            abs_test,
            allow_unsandboxed_for_tests=allow_unsandboxed_for_tests,
        )
        test_code = abs_test.read_text(encoding="utf-8")
        run_record = _save_run_record(worktree, finding["id"], commit_sha, rel_test, test_code, run_result)

        finding.setdefault("history", []).append({
            "commit": commit_sha,
            "commit_date": commit_date,
            "step": replay_step,
            "status": run_result["status"],
            "exit_code": run_result["exit_code"],
        })

        if run_result["status"] == "PASS":
            commits_to_fix, days_to_fix = calculate_lead_time(
                finding.get("detection_step", 0),
                finding["detection_date"],
                replay_step,
                commit_date,
            )
            meaningful = bool(repo_changed_files)
            finding["fix_tracking"] = {
                "fixed_commit": commit_sha,
                "fixed_date": commit_date,
                "fixed_step": replay_step,
                "post_fix_test": {
                    "test_file": rel_test,
                    "run_record": run_record,
                    **run_result,
                },
                "commits_to_fix": commits_to_fix,
                "days_to_fix": days_to_fix,
                "meaningful_fix_note": (
                    f"Test passed after repository source changes ({len(repo_changed_files)} file(s) changed)."
                    if meaningful else
                    "Warning: test passed on a commit with no repository source changes."
                ),
            }
            updated.append((finding["id"], "FIXED", commits_to_fix, days_to_fix))
        else:
            updated.append((finding["id"], run_result["status"], None, None))

    if updated:
        save_findings(worktree, doc)
    return updated


def sum_replay_tokens(workspace):
    """Parse total Codex tokens reported in .git/replay-logs/*.log."""
    git_dir = Path(run_git(workspace, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    log_dir = git_dir / "replay-logs"
    if not log_dir.is_dir():
        return 0, []
    total = 0
    per_log = []
    for log_file in sorted(log_dir.glob("*.log")):
        text = log_file.read_text(encoding="utf-8", errors="replace")
        matches = TOKENS_USED_RE.findall(text)
        tokens = sum(int(m.replace(",", "")) for m in matches)
        total += tokens
        per_log.append((log_file.name, tokens))
    return total, per_log


def build_results_report(workspace):
    """Generate a Markdown results report from workspace defect-findings/findings.json and replay logs."""
    workspace = Path(workspace).resolve()
    state = json.loads((workspace / "replay-state.json").read_text(encoding="utf-8"))
    doc = load_findings(workspace)
    findings = doc.get("findings", [])
    total_tokens, per_log = sum_replay_tokens(workspace)

    verified = sum(1 for f in findings if f.get("verification_status") == "VERIFIED_DEFECT")
    false_pos = sum(1 for f in findings if f.get("verification_status") == "FALSE_POSITIVE")
    inconclusive = sum(1 for f in findings if f.get("verification_status") == "INCONCLUSIVE")
    unverified = sum(1 for f in findings if f.get("verification_status") == "[UNVERIFIED]")

    lines = [
        f"# Defect Detection & Verification Results — `{state['repository']}`",
        "",
        "| Repository | Detected At | Test Before Fix | Fixed At | Test After Fix | Lead Time | Outcome |",
        "|---|---|---|---|---|---|---|",
    ]
    if not findings:
        lines.append(f"| `{state['repository']}` | — | — | — | — | — | No defects detected |")
    else:
        for f in findings:
            det = f"`{f['detection_commit'][:7]}` ({f['detection_date'][:10]})"
            before = (f.get("initial_test") or {}).get("status", "NOT_RUN")
            fix = f.get("fix_tracking") or {}
            if fix.get("fixed_commit"):
                fixed_at = f"`{fix['fixed_commit'][:7]}` ({fix['fixed_date'][:10]})"
                after = (fix.get("post_fix_test") or {}).get("status", "—")
                lead = f"{fix['commits_to_fix']} commit(s) / {fix['days_to_fix']} day(s)"
            else:
                fixed_at = "Not fixed in range"
                after = "—"
                lead = "—"
            lines.append(
                f"| `{f['repository']}` | {det} | {before} | {fixed_at} | {after} | {lead} | {f['verification_status']} |"
            )

    lines.extend([
        "",
        "## Summary",
        f"- **Suspected defects recorded:** {len(findings)}",
        f"- **Verified defects:** {verified}",
        f"- **False positives:** {false_pos}",
        f"- **Inconclusive:** {inconclusive}",
        f"- **Still unverified:** {unverified}",
        f"- **Total Codex tokens (replay + test generation logs):** {total_tokens:,}",
        "",
        "## Isolation & Experimental Limitations",
        "- Replay strips upstream `.git` history and filters PR/issue comments by creation time, but GitHub API responses return current (latest edited) titles and descriptions.",
        "- Public repositories predating the LLM's pretraining cutoff may exist in model memory; absence of future keywords does not prove 100% isolation.",
        "- Generated regression tests run in an OS-level macOS `sandbox-exec` profile (no network, no host home access, read-only repo copy, CPU/file-size/timeout limits); if the sandbox cannot be applied, execution is marked `INCONCLUSIVE`.",
    ])
    return "\n".join(lines) + "\n"
