# Repository replay

Requires Python 3.12+ and Git. To replay commits, install the Codex CLI and sign in
with access to `gpt-5.6-luna`. GitHub requests use public, unauthenticated access.
Run from the project root:

```sh
python3 -m replayMechanism init owner/repository --start 2026-11-20 --end 2026-11-23
```

example: python3 -m replayMechanism init https://github.com/excalidraw/excalidraw --start 2026-11-24 --end 2026-11-26

A repository can also be supplied as `https://github.com/owner/repository`.
Dates mean midnight UTC; ISO timestamps with offsets are also accepted. The end
must be at or after the start. Both commands use the upstream committer timestamp. The end is inclusive.

Each invocation creates the next available numbered folder at the project root:

```text
agentWorkspace-1/
  .git/
  github-data/
  knowledge-base/
  repository/
  replay-state.json
```

The source snapshot is the first commit on the default branch’s first-parent walk whose date is at or before the start timestamp. It has no nested Git repository. The
knowledge base copies `knowledge-base-structure/`, including hidden files, empty
directories, file permissions, and symlinks. Git itself does not track empty
directories. The whole workspace receives one initial commit on `main`, with no
remote. The initializer supplies its own commit identity and disables signing and
hooks for its Git commands. Upstream ignored files are included in that commit.
Workspaces are ignored by the enclosing project's Git repository.

The `github-data/` folder starts completely empty. Initialization does not list
issues or PRs or download their comments, reviews, or events. `replay-state.json`
stores the source repository, branch, starting commit, date range, and intended
on-demand GitHub data mode.

## Replay one commit

Initialization prints a ready-to-run command for the new workspace. From the
project root, run it once per iteration.

```sh
python3 -m replayMechanism next agentWorkspace-1
```

Each invocation follows the next first-parent edge. A merge applies the changes
between the merge and its first parent in one step. The tool compares upstream
trees and downloads only changed file contents, including binary files. It
handles removals, renames, symlinks, and executable bits. It creates one local
commit with the upstream message and records the upstream SHA in
`replay-state.json`. Once the range is exhausted, it prints “Replay complete.”

When a commit has a linked pull request or issue, `github-data/<upstream-sha>.json`
holds the PR titles, descriptions, conversations, reviews, inline review comments,
and any linked issues with their descriptions and comments. Replay checks GitHub’s
commit association and explicit PR or issue references in the commit message. It also follows issue
references such as `#42`, `owner/repo#42`, and GitHub issue URLs in the PR title,
description, or discussion. The workspace accumulates these per-commit records.

Start with a clean workspace. In a temporary Git worktree, replay stages the
source changes and runs `codex exec -m gpt-5.6-luna`. Codex reads
`knowledge-base/AGENTS.md` and existing knowledge-base pages, inspects the staged
diff and repository files, and uses the commit message and available GitHub
context. It incrementally updates project-specific documentation in:

- `knowledge-base/INDEX.md`
- `knowledge-base/PROJECT_OVERVIEW.md`
- `knowledge-base/HISTORY.md`
- `knowledge-base/components/*.md`

After Codex succeeds, replay validates that only those allowed knowledge-base
Markdown files were added or modified, then commits the source, context,
knowledge-base updates, and replay state together. If the download or agent run
fails, rerun `next` to retry the same upstream commit.

`next` shows the short commit SHA while working, then lists the updated
knowledge-base files or reports that there were no knowledge-base updates. Each
Codex run saves its full output in `.git/replay-logs/` inside the agent
workspace. Errors after the log opens include its path. Each retry gets its own
log.

## Historical limitations

Discussion is filtered by creation or review submission time. GitHub returns
the current text of titles, descriptions, and comments, so later edits to
earlier material can appear. Deleted or inaccessible references can be missing.

First-parent discovery pages through default-branch history to the workspace
commit. Older ranges and large discussions can require many unauthenticated
GitHub API requests. If the rate limit is reached, retry after the reported
reset time. Submodule contents and Git LFS objects are not fetched separately.

## Defect verification and fix tracking

During `next`, Codex may also append concrete, evidence-backed suspected defects
(initially marked `[UNVERIFIED]`) to `defect-findings/findings.json`. To generate
targeted `unittest` regression tests under `defect-findings/tests/` and execute
them inside an isolated macOS `sandbox-exec` environment (no network, read-only
repository copy, CPU/file-size/timeout limits):

```sh
python3 -m replayMechanism verify agentWorkspace-1
```

Subsequent `next` calls automatically rerun preserved failing regression tests
against later historical commits to detect the first fixing commit and compute
lead time (replay commits and historical days). To generate a Markdown summary
report:

```sh
python3 -m replayMechanism report agentWorkspace-1 --output RESULTS.md
```

## Verification

```sh
python3 -m unittest discover -s replayMechanism/tests -v
```

Tests use a fake GitHub API, a stand-in Codex executable, and real local Git repositories.
