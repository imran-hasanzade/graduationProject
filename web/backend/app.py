"""Flask web API & static host connecting directly to replayMechanism."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import uuid

from flask import Flask, jsonify, request, send_from_directory

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from replayMechanism.defects import (
    build_results_report,
    load_findings,
    sum_replay_tokens,
    verify_findings,
)
from replayMechanism.history import first_parents
from replayMechanism.initialize import (
    GitHub,
    InitializationError,
    initialize,
    normalize_repository,
    parse_date,
    run_git,
)
from replayMechanism.replay import advance

WORKSPACE_NAME_RE = re.compile(r"^agentWorkspace-\d+$")
LOG_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.log$")
COMMIT_HASH_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")

app = Flask(__name__, static_folder=str(FRONTEND_DIST), static_url_path="")

_jobs_lock = threading.Lock()
_jobs = {}
_workspace_locks = {}


def _now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _workspace_lock(name):
    with _jobs_lock:
        lock = _workspace_locks.get(name)
        if lock is None:
            lock = threading.Lock()
            _workspace_locks[name] = lock
        return lock


def _resolve_workspace(name):
    if not WORKSPACE_NAME_RE.fullmatch(name):
        raise ValueError("Invalid workspace name.")
    ws = (PROJECT_ROOT / name).resolve()
    if ws.parent != PROJECT_ROOT.resolve() or not ws.is_dir() or not (ws / "replay-state.json").is_file():
        raise FileNotFoundError(f"Workspace not found: {name}")
    return ws


def _ensure_github_token_in_env():
    """Load GitHub CLI token into process memory if GITHUB_TOKEN is unset; never log or return it."""
    if os.environ.get("GITHUB_TOKEN"):
        return True
    gh = shutil.which("gh")
    if not gh:
        return False
    try:
        proc = subprocess.run([gh, "auth", "token"], capture_output=True, text=True, timeout=5)
        token = proc.stdout.strip()
        if proc.returncode == 0 and token:
            os.environ["GITHUB_TOKEN"] = token
            return True
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def _workspace_summary(ws):
    state = json.loads((ws / "replay-state.json").read_text(encoding="utf-8"))
    doc = load_findings(ws)
    findings = doc.get("findings", [])
    total_tokens, _ = sum_replay_tokens(ws)
    try:
        commit_count = int(run_git(ws, "rev-list", "--count", "HEAD"))
    except InitializationError:
        commit_count = 0

    verified = sum(1 for f in findings if f.get("verification_status") == "VERIFIED_DEFECT")
    unverified = sum(1 for f in findings if f.get("verification_status") == "[UNVERIFIED]")
    false_pos = sum(1 for f in findings if f.get("verification_status") == "FALSE_POSITIVE")
    inconclusive = sum(1 for f in findings if f.get("verification_status") == "INCONCLUSIVE")
    fixed = sum(1 for f in findings if (f.get("fix_tracking") or {}).get("fixed_commit"))
    return {
        "name": ws.name,
        "repository": state.get("repository"),
        "repository_url": state.get("repository_url"),
        "default_branch": state.get("default_branch"),
        "start": state.get("start"),
        "end": state.get("end"),
        "starting_commit": state.get("starting_commit"),
        "last_replayed_commit": state.get("last_replayed_commit"),
        "replay_step": state.get("replay_step", max(0, commit_count - 1)),
        "commit_count": commit_count,
        "commits_analyzed": max(0, commit_count - 1),
        "findings_total": len(findings),
        "findings_verified": verified,
        "findings_unverified": unverified,
        "findings_false_positive": false_pos,
        "findings_inconclusive": inconclusive,
        "findings_fixed": fixed,
        "total_tokens": total_tokens,
    }


def _list_commits(ws):
    raw = run_git(ws, "log", "--format=%H%x1f%h%x1f%cI%x1f%s")
    commits = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        parts = line.split("\x1f", 3)
        if len(parts) == 4:
            commits.append({
                "sha": parts[0],
                "short_sha": parts[1],
                "date": parts[2],
                "subject": parts[3],
            })
    return commits


def _read_knowledge_base(ws):
    kb_dir = ws / "knowledge-base"
    if not kb_dir.is_dir():
        return []
    files = []
    for path in sorted(kb_dir.rglob("*.md")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(kb_dir).as_posix()
        files.append({
            "path": rel,
            "readonly": rel == "AGENTS.md",
            "content": path.read_text(encoding="utf-8", errors="replace"),
        })
    # Present core docs first, components next, AGENTS.md last.
    order = {"PROJECT_OVERVIEW.md": 0, "HISTORY.md": 1, "INDEX.md": 2, "AGENTS.md": 99}
    files.sort(key=lambda item: (order.get(item["path"], 10), item["path"]))
    return files


def _read_defects(ws):
    doc = load_findings(ws)
    findings = doc.get("findings", [])
    enriched = []
    for f in findings:
        item = json.loads(json.dumps(f))
        initial = item.get("initial_test") or {}
        test_file = initial.get("test_file")
        if test_file and (ws / test_file).is_file():
            item["generated_test_code"] = (ws / test_file).read_text(encoding="utf-8", errors="replace")
        else:
            item["generated_test_code"] = None
        enriched.append(item)
    return enriched


def _read_logs_meta(ws):
    git_dir = Path(run_git(ws, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    log_dir = git_dir / "replay-logs"
    total_tokens, per_log = sum_replay_tokens(ws)
    token_map = dict(per_log)
    entries = []
    if log_dir.is_dir():
        for f in sorted(log_dir.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True):
            entries.append({
                "name": f.name,
                "tokens": token_map.get(f.name, 0),
                "size_bytes": f.stat().st_size,
                "modified": datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat().replace("+00:00", "Z"),
            })
    return total_tokens, entries


def _start_job(kind, workspace_name, worker_fn):
    job_id = uuid.uuid4().hex[:10]
    job = {
        "id": job_id,
        "kind": kind,
        "workspace": workspace_name,
        "status": "running",
        "lines": [],
        "error": None,
        "result": None,
        "stop_requested": False,
        "started_at": _now_iso(),
        "finished_at": None,
    }
    with _jobs_lock:
        _jobs[job_id] = job

    def add_line(msg):
        with _jobs_lock:
            job["lines"].append({"time": _now_iso(), "text": str(msg)})

    def is_stop_requested():
        with _jobs_lock:
            return job["stop_requested"]

    def runner():
        try:
            res = worker_fn(add_line, is_stop_requested)
            with _jobs_lock:
                job["result"] = res
                if job["status"] == "running":
                    job["status"] = "stopped" if job["stop_requested"] else "completed"
        except Exception as exc:
            with _jobs_lock:
                job["status"] = "failed"
                job["error"] = str(exc)
                job["lines"].append({"time": _now_iso(), "text": f"Error: {exc}"})
        finally:
            with _jobs_lock:
                job["finished_at"] = _now_iso()

    threading.Thread(target=runner, daemon=True).start()
    return job


# ---------- API ROUTES ----------

@app.get("/api/status")
def api_status():
    codex_ok = bool(shutil.which("codex"))
    gh_ok = _ensure_github_token_in_env()
    sandbox_ok = sys.platform == "darwin" and bool(
        shutil.which("sandbox-exec") or Path("/usr/bin/sandbox-exec").is_file()
    )
    return jsonify({
        "codex_cli": codex_ok,
        "github_auth": gh_ok,
        "os_sandbox": sandbox_ok,
        "platform": sys.platform,
    })


@app.get("/api/workspaces")
def api_workspaces():
    items = []
    for child in PROJECT_ROOT.iterdir():
        if child.is_dir() and WORKSPACE_NAME_RE.fullmatch(child.name) and (child / "replay-state.json").is_file():
            try:
                items.append(_workspace_summary(child))
            except Exception:
                continue
    items.sort(key=lambda w: int(w["name"].split("-")[1]), reverse=True)
    return jsonify({"workspaces": items})


@app.get("/api/workspaces/<name>")
def api_workspace_detail(name):
    try:
        ws = _resolve_workspace(name)
    except (ValueError, FileNotFoundError) as exc:
        return jsonify({"error": str(exc)}), 404

    summary = _workspace_summary(ws)
    total_tokens, logs = _read_logs_meta(ws)
    return jsonify({
        "summary": summary,
        "commits": _list_commits(ws),
        "knowledge_base": _read_knowledge_base(ws),
        "defects": _read_defects(ws),
        "logs": logs,
        "total_tokens": total_tokens,
        "report_markdown": build_results_report(ws),
    })


@app.get("/api/workspaces/<name>/diff/<commit_sha>")
def api_workspace_diff(name, commit_sha):
    try:
        ws = _resolve_workspace(name)
    except (ValueError, FileNotFoundError) as exc:
        return jsonify({"error": str(exc)}), 404
    if not COMMIT_HASH_RE.fullmatch(commit_sha):
        return jsonify({"error": "Invalid commit hash."}), 400

    try:
        parents = run_git(ws, "rev-list", "--parents", "-n", "1", commit_sha).split()
        stat = run_git(ws, "show", "--stat", "--format=%H%n%s%n%cI", commit_sha)
        if len(parents) > 1:
            kb_diff = run_git(ws, "diff", f"{commit_sha}^", commit_sha, "--", "knowledge-base/")
            repo_diff = run_git(ws, "diff", f"{commit_sha}^", commit_sha, "--", "repository/")
        else:
            kb_diff = "(Initial workspace snapshot commit)"
            repo_diff = "(Initial workspace snapshot commit)"
    except InitializationError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify({
        "commit": commit_sha,
        "stat": stat,
        "kb_diff": kb_diff or "(No knowledge-base changes in this commit)",
        "repo_diff": repo_diff[:30000] if repo_diff else "(No repository source changes in this commit)",
        "repo_diff_truncated": len(repo_diff) > 30000,
    })


@app.get("/api/workspaces/<name>/logs/<log_name>")
def api_workspace_log(name, log_name):
    try:
        ws = _resolve_workspace(name)
    except (ValueError, FileNotFoundError) as exc:
        return jsonify({"error": str(exc)}), 404
    if not LOG_NAME_RE.fullmatch(log_name):
        return jsonify({"error": "Invalid log filename."}), 400

    git_dir = Path(run_git(ws, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    log_path = (git_dir / "replay-logs" / log_name).resolve()
    if log_path.parent != (git_dir / "replay-logs").resolve() or not log_path.is_file():
        return jsonify({"error": "Log file not found."}), 404
    return jsonify({
        "name": log_name,
        "content": log_path.read_text(encoding="utf-8", errors="replace"),
    })


@app.post("/api/preview")
def api_preview():
    """Estimate how many first-parent commits exist in [start, end] without creating a workspace."""
    body = request.get_json(silent=True) or {}
    repository = str(body.get("repository") or "").strip()
    start = str(body.get("start") or "").strip()
    end = str(body.get("end") or "").strip()
    if not repository or not start or not end:
        return jsonify({"error": "Repository, start date, and end date are required."}), 400
    try:
        repo = normalize_repository(repository)
        start_dt, end_dt = parse_date(start), parse_date(end)
        if end_dt < start_dt:
            raise ValueError("End date must be on or after the start date.")
        _ensure_github_token_in_env()
        api_client = GitHub()
        meta = api_client.get(f"/repos/{repo}")
        if meta.get("private"):
            raise InitializationError("Only public GitHub repositories are supported.")
        branch = meta["default_branch"]
        in_range = []
        baseline = None
        for item in first_parents(api_client, repo, branch):
            dt = parse_date(item["commit"]["committer"]["date"])
            if dt <= start_dt:
                baseline = item
                break
            if dt <= end_dt:
                in_range.append(item)
        if baseline is None:
            raise InitializationError("No commit exists on the default branch on or before the start date.")
        return jsonify({
            "repository": repo,
            "default_branch": branch,
            "baseline_commit": baseline["sha"][:7],
            "baseline_date": baseline["commit"]["committer"]["date"],
            "commit_count": len(in_range),
        })
    except (InitializationError, ValueError, OSError) as exc:
        return jsonify({"error": str(exc)}), 400


@app.post("/api/start-analysis")
def api_start_analysis():
    """One-button workflow: initialize workspace, replay commits, and verify suspected defects."""
    body = request.get_json(silent=True) or {}
    repository = str(body.get("repository") or "").strip()
    start = str(body.get("start") or "").strip()
    end = str(body.get("end") or "").strip()
    max_commits = max(1, min(50, int(body.get("max_commits", 10))))
    auto_verify = bool(body.get("auto_verify", True))
    expected_total = body.get("expected_total")
    if not repository or not start or not end:
        return jsonify({"error": "Repository, start date, and end date are required."}), 400

    job_id = uuid.uuid4().hex[:10]
    job = {
        "id": job_id,
        "kind": "full-analysis",
        "workspace": None,
        "status": "running",
        "lines": [],
        "error": None,
        "result": None,
        "stop_requested": False,
        "started_at": _now_iso(),
        "finished_at": None,
    }
    with _jobs_lock:
        _jobs[job_id] = job

    def add_line(msg):
        with _jobs_lock:
            job["lines"].append({"time": _now_iso(), "text": str(msg)})

    def is_stop():
        with _jobs_lock:
            return job["stop_requested"]

    def runner():
        lock = None
        try:
            _ensure_github_token_in_env()
            add_line(f"Preparing historical snapshot of {repository}…")
            ws = initialize(repository, start, end, output_root=PROJECT_ROOT)
            with _jobs_lock:
                job["workspace"] = ws.name
            lock = _workspace_lock(ws.name)
            lock.acquire()
            add_line(f"Historical workspace ready ({ws.name}). Starting commit-by-commit analysis…")

            total_label = min(max_commits, int(expected_total)) if isinstance(expected_total, int) and expected_total > 0 else max_commits
            replayed = []
            for idx in range(max_commits):
                if is_stop():
                    add_line("Analysis paused safely after the previous commit.")
                    break
                add_line(f"Analyzing change {idx + 1} of {total_label}…")
                sha = advance(ws, report=add_line)
                if sha is None:
                    add_line("Reached the end of the selected date range.")
                    break
                replayed.append(sha)
                if auto_verify:
                    unverified = [
                        f for f in load_findings(ws).get("findings", [])
                        if f.get("verification_status") == "[UNVERIFIED]"
                    ]
                    if unverified:
                        add_line(f"Checking {len(unverified)} suspected bug(s) with a generated regression test…")
                        verify_findings(ws, report=add_line)

            with _jobs_lock:
                job["result"] = {"workspace": ws.name, "replayed": replayed}
                if job["status"] == "running":
                    job["status"] = "stopped" if job["stop_requested"] else "completed"
        except Exception as exc:
            with _jobs_lock:
                job["status"] = "failed"
                job["error"] = str(exc)
                job["lines"].append({"time": _now_iso(), "text": f"Error: {exc}"})
        finally:
            if lock is not None:
                lock.release()
            with _jobs_lock:
                job["finished_at"] = _now_iso()

    threading.Thread(target=runner, daemon=True).start()
    return jsonify({"job": json.loads(json.dumps(job))}), 202


@app.post("/api/init")
def api_init():
    body = request.get_json(silent=True) or {}
    repository = str(body.get("repository") or "").strip()
    start = str(body.get("start") or "").strip()
    end = str(body.get("end") or "").strip()
    if not repository or not start or not end:
        return jsonify({"error": "Repository, start date, and end date are required."}), 400

    def work(report, _stop):
        _ensure_github_token_in_env()
        report(f"Initializing Time Machine for {repository} ({start} → {end})…")
        ws = initialize(repository, start, end, output_root=PROJECT_ROOT)
        report(f"Created {ws.name} at baseline snapshot.")
        with _jobs_lock:
            pass
        return {"workspace": ws.name}

    job = _start_job("init", None, work)
    return jsonify({"job": job}), 202


@app.post("/api/workspaces/<name>/next")
def api_next(name):
    try:
        ws = _resolve_workspace(name)
    except (ValueError, FileNotFoundError) as exc:
        return jsonify({"error": str(exc)}), 404

    lock = _workspace_lock(name)
    if not lock.acquire(blocking=False):
        return jsonify({"error": f"Another operation is already running on {name}."}), 409

    def work(report, _stop):
        try:
            _ensure_github_token_in_env()
            sha = advance(ws, report=report)
            if sha is None:
                report("Replay complete — no more commits in the selected date range.")
                return {"complete": True, "sha": None}
            return {"complete": False, "sha": sha}
        finally:
            lock.release()

    job = _start_job("next", name, work)
    return jsonify({"job": job}), 202


@app.post("/api/workspaces/<name>/auto-replay")
def api_auto_replay(name):
    try:
        ws = _resolve_workspace(name)
    except (ValueError, FileNotFoundError) as exc:
        return jsonify({"error": str(exc)}), 404

    body = request.get_json(silent=True) or {}
    max_commits = max(1, min(25, int(body.get("max_commits", 5))))
    auto_verify = bool(body.get("auto_verify", True))

    lock = _workspace_lock(name)
    if not lock.acquire(blocking=False):
        return jsonify({"error": f"Another operation is already running on {name}."}), 409

    def work(report, stop_requested):
        replayed = []
        try:
            _ensure_github_token_in_env()
            for idx in range(max_commits):
                if stop_requested():
                    report("Auto-replay stopped by user.")
                    break
                report(f"Auto-replay step {idx + 1}/{max_commits}…")
                sha = advance(ws, report=report)
                if sha is None:
                    report("Replay complete — end of date range reached.")
                    break
                replayed.append(sha)
                if auto_verify:
                    unverified = [
                        f for f in load_findings(ws).get("findings", [])
                        if f.get("verification_status") == "[UNVERIFIED]"
                    ]
                    if unverified:
                        report(f"Auto-verifying {len(unverified)} new suspected defect(s)…")
                        verify_findings(ws, report=report)
            return {"replayed": replayed}
        finally:
            lock.release()

    job = _start_job("auto-replay", name, work)
    return jsonify({"job": job}), 202


@app.post("/api/workspaces/<name>/verify")
def api_verify(name):
    try:
        ws = _resolve_workspace(name)
    except (ValueError, FileNotFoundError) as exc:
        return jsonify({"error": str(exc)}), 404

    body = request.get_json(silent=True) or {}
    finding_id = body.get("finding_id") or None
    include_inconclusive = bool(body.get("include_inconclusive", False))

    lock = _workspace_lock(name)
    if not lock.acquire(blocking=False):
        return jsonify({"error": f"Another operation is already running on {name}."}), 409

    def work(report, _stop):
        try:
            results = verify_findings(
                ws,
                finding_id=finding_id,
                report=report,
                include_inconclusive=include_inconclusive,
            )
            return {"verified": results}
        finally:
            lock.release()

    job = _start_job("verify", name, work)
    return jsonify({"job": job}), 202


@app.get("/api/jobs/<job_id>")
def api_job_status(job_id):
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            return jsonify({"error": "Job not found."}), 404
        return jsonify({"job": json.loads(json.dumps(job))})


@app.post("/api/jobs/<job_id>/stop")
def api_job_stop(job_id):
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            return jsonify({"error": "Job not found."}), 404
        job["stop_requested"] = True
        job["lines"].append({"time": _now_iso(), "text": "Stop requested — finishing current step safely…"})
        return jsonify({"job": json.loads(json.dumps(job))})


# ---------- STATIC REACT FRONTEND ----------

@app.get("/")
@app.get("/<path:path>")
def serve_frontend(path=""):
    if FRONTEND_DIST.is_dir():
        target = FRONTEND_DIST / path
        if path and target.is_file():
            return send_from_directory(FRONTEND_DIST, path)
        index = FRONTEND_DIST / "index.html"
        if index.is_file():
            return send_from_directory(FRONTEND_DIST, "index.html")
    return (
        "<h2>Frontend not built yet</h2>"
        "<p>Run <code>cd web/frontend && npm install && npm run build</code>, then reload.</p>",
        503,
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5050"))
    print(f"Lifecycle AI Monitor running at http://127.0.0.1:{port}", flush=True)
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
