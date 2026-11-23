# Repository replay initialization

Requires Python 3.12+ and Git. No Python packages, GitHub account, or token are needed.
Run from the project root:

```sh
python3 -m replayMechanism init owner/repository --start 2026-11-20 --end 2026-11-23
```

A repository can also be supplied as `https://github.com/owner/repository`.
Dates mean midnight UTC; ISO timestamps with offsets are also accepted. The end
must be at or after the start. Initialization saves the end for the future replay
stage; it does not advance the repository or download data up to the end.

Each invocation creates the next available numbered folder at the project root:

```text
agentWorkspace-1/
  .git/
  github-data/
  knowledge-base/
  repository/
  replay-state.json
```

The source snapshot is the latest commit returned by GitHub on the current default
branch at or before the start timestamp. It has no nested Git repository. The
knowledge base copies `knowledge-base-structure/`, including hidden files, empty
directories, file permissions, and symlinks. Git itself does not track empty
directories. The whole workspace receives one initial commit on `main`, with no
remote. The initializer supplies its own commit identity and disables signing and
hooks for its Git commands. Upstream ignored files are included in that commit.
Workspaces are ignored by the enclosing project's Git repository.

The `github-data/` folder starts completely empty. Initialization does not list
issues or PRs or download their comments, reviews, or events. `replay-state.json`
stores the source repository, branch, starting commit, date range, and intended
on-demand GitHub data mode. Initialization makes two metadata requests (repository
details and starting commit), plus the source archive download.

Git does not track the empty `github-data/` directory. It exists in the initialized
workspace; a future replay command must recreate it if working from a fresh clone.

## Future commit replay

Commit replay and on-demand GitHub collection are not implemented yet. The planned
approach is to look up PRs associated with each commit and follow explicit issue
references in the commit and PR. Only related content will be fetched, filtered
to the replay timestamp. This cannot identify issues with no explicit relationship.

## Historical limitations

GitHub's public API is not a complete historical archive: previous versions of
edited text and deleted content may be unavailable. On-demand fetching will still
need historical filtering to avoid showing future content to the agent.

Unauthenticated GitHub access has a small API budget (normally 60 requests per
hour per IP). Initialization still requires an available API budget. If exhausted,
wait until the reset timestamp reported in the error and retry. No token is read
or used by this version. Future on-demand collection will also consume requests.
Failed or
cancelled initialization removes the newly created incomplete workspace and
preserves existing workspaces. There is no resumable download cache yet.

Submodule contents and Git LFS object contents are not fetched separately; the
snapshot contains what GitHub includes in the source archive.

## Verification

```sh
python3 -m unittest discover -s replayMechanism/tests -v
```

Tests use a fake GitHub API and real local Git repositories. They verify that
initialization makes no issue/PR requests and leaves `github-data/` empty, plus
archive extraction safety, pagination, failure cleanup, template copying,
workspace numbering, tracked source files, and the initial commit.

Commit replay and agent execution are intentionally not implemented yet.
