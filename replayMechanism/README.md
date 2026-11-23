# Repository replay

Requires Python 3.12+ and Git. No Python packages, GitHub account, or token are needed.
Run from the project root:

```sh
python3 -m replayMechanism init owner/repository --start 2026-11-20 --end 2026-11-23
```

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

When a commit has a pull request, `github-data/<upstream-sha>.json` holds its
title, description, conversation, reviews, inline review comments, and referenced
issues with their descriptions and comments. Replay checks both GitHub’s commit
association and explicit PR references in the commit message. It follows issue
references such as `#42`, `owner/repo#42`, and GitHub issue URLs in the PR title,
description, or discussion. The workspace accumulates these per-commit records.

Start with a clean workspace. A replay prepares its files, context, and commit
in a temporary Git worktree before advancing the workspace. A failed download
can be retried by running the same command. Existing initialized workspaces can
use `next` when their starting SHA lies on the saved branch’s first-parent chain.

## Historical limitations

Discussion is filtered by creation or review submission time. GitHub returns
the current text of titles, descriptions, and comments, so later edits to
earlier material can appear. Deleted or inaccessible references can be missing.

First-parent discovery pages through default-branch history to the workspace
commit. Older ranges and large discussions can require many unauthenticated
GitHub API requests. If the rate limit is reached, retry after the reported
reset time. Submodule contents and Git LFS objects are not fetched separately.

## Verification

```sh
python3 -m unittest discover -s replayMechanism/tests -v
```

Tests use a fake GitHub API and real local Git repositories.
