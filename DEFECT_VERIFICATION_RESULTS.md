# Historical Defect Detection & Verification — Experimental Results

## 1. Real Codex Experiment Results

All real runs used `codex-cli 0.173.0` (`gpt-5.6-luna`) with zero hints about future commits or known bugs.

| Repository | Detected At | Test Before Fix | Fixed At | Test After Fix | Lead Time | Outcome |
|---|---|---|---|---|---|---|
| `keleshev/schema` (`agentWorkspace-4`) | `8f132c4` (2025-02-21) | **FAIL** (`AssertionError`, 2/2 subtests) | `c3aea90` (2025-02-24) | **PASS** (0 skipped) | **1 commit / 3.24 days** | **VERIFIED_DEFECT** (`DEF-001`) |
| `python-semver/python-semver` (`agentWorkspace-3`) | — (not flagged at `fbf1e8f`) | — | `5b3305f` (hidden) | — | N/A | Not detected (intentional 50-char security limit with boundary tests) |
| `python-semver/python-semver` (`agentWorkspace-2`) | — (not flagged at `72734e6`) | — | `0358e49` / `946deac` (hidden) | — | N/A | Not detected (pre-existing bugs in untouched methods; Commit 2 hit unauth API limit) |

---

## 2. Highlighted Verified Defect: `DEF-001` in `keleshev/schema`

- **Workspace:** `agentWorkspace-4` (baseline `24a3045`, window `2024-06-11` → `2025-02-28`)
- **Defect Introduced & Detected At:** `8f132c42b14f494d2b222597946049f3da1bca98` (`2025-02-21T10:30:36Z`, PR `#330`)
- **Suspected Defect (`DEF-001`):** `Schema.json_schema()` assigned Python `None` directly to `return_schema["type"]` in both the single-value `Or(None)` branch and the `COMPARABLE` branch, emitting `{"type": None}` instead of the draft-07 JSON Schema string `{"type": "null"}`.
- **Generated Regression Test:** `agentWorkspace-4/defect-findings/tests/test_def_001.py`
  - Imports `Or, Schema` directly from `repository.schema` (no mocks, no skips, strict `assertEqual` on the full draft-07 JSON Schema dict across both `None` and `Or(None)` subtests).
- **Before Fix (`8f132c4`, macOS `sandbox-exec` Seatbelt):**
  - Status: **`FAIL`** (`exit_code=1`, `FAILED (failures=2)` — both `value=None` and `value=Or(None)` failed with `{'type': None} != {'type': 'null'}`).
  - Run record: `agentWorkspace-4/defect-findings/runs/DEF-001-8f132c4.json`.
- **Fixed At (`c3aea90`, `2025-02-24T16:17:40Z`, PR `#331` `fix/type-null`):**
  - Status: **`PASS`** (`exit_code=0`, `Ran 1 test in 0.000s`, `OK`, `0 skipped`, after 2 repository files changed).
  - Run record: `agentWorkspace-4/defect-findings/runs/DEF-001-c3aea90.json`.
- **Measured Lead Time:** **1 replay commit / 3.24 days** (`2025-02-21T10:30:36Z` → `2025-02-24T16:17:40Z`).

### Summary Counts & Token Usage (`agentWorkspace-4`)
- **Suspected defects recorded:** 1
- **Verified defects:** 1
- **False positives:** 0
- **Inconclusive:** 0
- **Codex tokens (`agentWorkspace-4`):**
  - `8f132c4` (clean replay commit 1): `31,913` tokens
  - `DEF-001` regression test generation: `18,284` tokens
  - `c3aea90` (replay commit 2 + fix tracking): `37,446` tokens
  - **Clean end-to-end subtotal:** **`87,643` tokens**
  - *(Plus `39,640` tokens from the initial retry attempt on `8f132c4` that caught Python's `__pycache__` write before `PYTHONDONTWRITEBYTECODE=1` was added → **`127,283` total tokens** logged in `agentWorkspace-4/.git/replay-logs/`.)*
- **Operational fix discovered during experiment:** Added `PYTHONDONTWRITEBYTECODE=1` to the Codex subprocess environment in `replay.py` and `defects.py` so Python imports run by Codex do not write `__pycache__/*.pyc` inside `repository/`.

---

## 3. Automated Unit-Test Results (Mocked Codex — Mechanics Only)

> **Note:** Automated unit tests use a stand-in mock Codex executable to verify workflow mechanics, validation, fix tracking, lead-time calculations, and safety guardrails. They do **not** measure real LLM defect-detection accuracy.

- **Command:** `python3 -m unittest discover -s replayMechanism/tests -v`
- **Result:** **19 / 19 tests passed** (`test_initialize.py`: 5, `test_replay.py`: 8, `test_defects.py`: 6).

---

## 4. Historical Isolation & Audit Limitations

- **Pretraining cutoff caveat:** `keleshev/schema` commit `8f132c4` is from February 2025, which predates `gpt-5.6-luna`'s pretraining cutoff. Although the workspace contained zero future commits, PRs, or files, model pretraining exposure cannot be mathematically ruled out for pre-cutoff public repositories.
- **GitHub API current-state text:** Comments and reviews are filtered by `created_at`/`submitted_at <= commit date`, but GitHub returns current (latest edited) PR/issue titles and descriptions.
- **OS sandbox scope:** Isolated test execution currently uses macOS `sandbox-exec` (network denied, `$HOME` denied, read-only repository copy, CPU/file-size/timeout limits); non-macOS or nested-sandbox environments safely refuse unsandboxed execution and return `INCONCLUSIVE`.
