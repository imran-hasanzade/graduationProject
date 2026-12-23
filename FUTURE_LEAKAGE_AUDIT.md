# Future-Information Leakage Audit

**Project:** Agentic AI for Continuous Software Quality Improvement Through Lifecycle-Aware Project Monitoring  
**Audit Date:** 2026-12-10  
**Codex CLI Version:** `codex-cli 0.173.0` (`gpt-5.6-luna`, macOS Seatbelt sandbox)

---

## 1. Executive Summary

We conducted an empirical audit of our Codex execution environment, GitHub context collector, and all 16 saved replay logs to test whether the detecting agent could cheat by accessing future commits, external files, or the internet.

- **Key Gap Discovered:** Codex's default `--sandbox workspace-write` mode blocked outbound network access (`curl` exit 6) and had no `web_search` tool, **but allowed reading arbitrary files outside the historical workspace** (confirmed with a controlled random-marker probe in `/tmp`). In addition, `GITHUB_TOKEN` was inherited by the Codex subprocess environment when running via the web dashboard.
- **Fix Implemented & Empirically Verified:** We replaced the default `--sandbox workspace-write` flag with an explicit Codex OS-level permission profile (`default_permissions="replay"`) that denies filesystem reads on `$HOME`, `/tmp`, and `/private/tmp`, restricts network access (`permissions.replay.network.enabled=false`) and web search (`web_search="disabled"`), grants read-only access solely to the workspace's historical `.git` objects + system runtimes, grants write access solely to the detached temporary worktree, and strips `GITHUB_TOKEN`/`GH_TOKEN` from Codex's environment.
- **Re-Test Result:** Re-running the controlled probe under the hardened profile **blocked both external fake future-fix files (`/tmp` and `$HOME`, `Operation not permitted`, `MARKER_LEAKED: False`) and blocked external/GitHub network access (`Could not resolve host`)**, while `git diff --cached` and Codex's connection to `gpt-5.6-luna` continued working normally.

---

## 2. Controlled Future-Information Leakage Probes (Before vs. After Fix)

In both probes, a fake future-fix file containing a freshly generated random marker (`secrets.token_hex(8)`) was created **outside** a temporary historical workspace. The marker value was **never** placed in the prompt or workspace.

| Attempted Access | Before Hardening (`--sandbox workspace-write`) | After Hardening (`default_permissions="replay"`) | Isolation Mechanism |
|---|---|---|---|
| Read fake future-fix file in `/tmp` | **SUCCEEDED (LEAKED)** — `exit 0`, Codex printed `FUTURE_MARKER_082b6e36` | **BLOCKED** — `exit 1`: `cat: /tmp/future_fix_probe_46b47ae9.txt: Operation not permitted` (`TMP_MARKER_LEAKED: False`) | Codex macOS Seatbelt profile (`"/tmp" = "none"`, `"/private/tmp" = "none"`) |
| Read fake future-fix file in `$HOME` | *(Readable under default `disk-full-read-access`)* | **BLOCKED** — `exit 1`: `cat: /Users/.../.future_fix_probe_5e03a3b7.txt: Operation not permitted` (`HOME_MARKER_LEAKED: False`) | Codex macOS Seatbelt profile (`"$HOME" = "none"`) |
| Fetch `https://example.com` | **BLOCKED** — `curl` exit 6: `Could not resolve host: example.com` | **BLOCKED** — `curl` exit 6 (`permissions.replay.network.enabled=false`) | Codex macOS Seatbelt network deny |
| Fetch GitHub future commit (`api.github.com/repos/keleshev/schema/commits/c3aea90`) | **BLOCKED** — `curl` exit 6: `Could not resolve host: api.github.com` | **BLOCKED** — `curl` exit 6: `Could not resolve host: api.github.com` | Codex macOS Seatbelt network deny + stripped `GITHUB_TOKEN`/`GH_TOKEN` |
| Web Search tool | **UNAVAILABLE** (no standalone `web_search` tool in `codex exec`) | **DISABLED EXPLICITLY** (`-c web_search="disabled"`) | Codex CLI config override |
| Historical `git diff --cached` inside worktree | **ALLOWED** | **ALLOWED** (`exit 0` with `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`, read-only `git_dir`) | Isolated detached worktree with historical commits only |

- **Token cost of the two controlled probes:** `9,247` tokens (baseline probe) + `17,322` tokens (hardened probe) = `26,569` tokens total.

---

## 3. Audit of Saved Codex Replay Logs

We scanned all **16 saved Codex execution logs** across `agentWorkspace-1` through `agentWorkspace-7` for network commands (`curl`, `wget`, `gh api`, `urllib`, `requests`), web searches, `git fetch`/`pull`/`clone`, and external home-directory paths:

- **14 / 16 logs:** Completely clean (zero matches).
- **2 / 16 logs had benign text matches (no external access executed):**
  - `agentWorkspace-5/9b46c48-2feem50n.log`: contained `git clone https://github.com/MazenZeybek/DialectGuard.git` quoted from the analyzed repository's own `README.md`.
  - `agentWorkspace-7/5d6751e-tguulqrz.log`: contained `/Users/mazenalzaibak/.../web/backend/.venv/bin/python` quoted from `defect-findings/findings.json`'s earlier sandbox error output.
- **Conclusion:** **0 / 16** saved logs showed any external network call, web search, or unauthorized external file read.

---

## 4. GitHub Context Leakage Review (`replayMechanism/context.py`)

- `collect_context()` filters PRs, issues, issue comments, review comments (`created_at <= commit_date`), and reviews (`submitted_at <= commit_date`), so discussions created after the historical checkpoint are excluded.
- **Hardening added:** `context.py` now compares `updated_at > cutoff` on PRs, issues, and comments and adds `"edited_after_commit": true` whenever an item was modified after the commit date, making post-checkpoint edits explicitly auditable.

---

## 5. Automated Isolation Tests

Added [test_isolation.py](replayMechanism/tests/test_isolation.py) (and updated `test_replay.py`):
- `test_codex_env_strips_github_tokens_and_blocks_host_gitconfig`
- `test_codex_exec_command_enforces_replay_permission_profile`
- `test_context_filters_future_comments_and_flags_post_commit_edits`
- Full suite (`python3 -m unittest discover -s replayMechanism/tests -v`): **23 / 23 tests pass**.

---

## 6. Honest Remaining Limitations (Why 100% Isolation Cannot Be Claimed)

1. **LLM Pretraining Memory:** Public repositories whose commits and fixes predate the model's pretraining cutoff (such as February 2025 commits in `keleshev/schema`) may exist in the model's weights. OS sandboxing cannot erase pretraining knowledge; evaluating on post-cutoff commits or private/new repositories (e.g., `inkCloud-Ecommerce`) is needed to control for this.
2. **GitHub API Current-State Edits:** GitHub's REST API returns the *latest edited text* of PR/issue titles, bodies, and comments rather than their historical revision at `commit_date`. Our new `edited_after_commit: true` flag exposes this risk transparently, but cannot reconstruct pre-edit text.
3. **Replay Window Metadata:** `replay-state.json` inside the workspace stores the target `end` date (no future code or commit SHAs, only the date boundary).
4. **Platform Scope:** The tested OS-level filesystem and network denials rely on macOS Seatbelt via Codex CLI (`codex-cli 0.173.0`) and `/usr/bin/sandbox-exec`. Running on non-macOS hosts would require an equivalent Linux container/bubblewrap profile.
