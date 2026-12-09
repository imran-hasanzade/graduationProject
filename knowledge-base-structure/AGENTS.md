# Evolving Project Knowledge Base Instructions

You are maintaining a project-specific, evolving knowledge base for the software in `repository/`. Do **not** write generic programming or framework lessons; document **this specific project** as it evolves commit by commit.

## 1. Evidence and Historical Integrity
- Review the staged diff (`git diff --cached -- repository/`), inspect relevant files in `repository/`, read the upstream commit message, and read any linked PR/issue context in `github-data/<commit-sha>.json` when provided.
- Treat source code, commit messages, and GitHub discussions as evidence only.
- Use only information available in the workspace at the current commit. Do not assume future commits, future files, or undocumented external facts.
- Separate verified observations from hypotheses. Whenever you note a potential inconsistency, regression, architectural tension, or quality risk, mark it explicitly as `[UNVERIFIED]` and cite the file paths, symbols, or discussion evidence that raised the concern.

## 2. Incremental Evolution
- Always read existing files in `knowledge-base/` first (`INDEX.md`, `PROJECT_OVERVIEW.md`, `HISTORY.md`, and relevant `components/*.md`).
- Update only the pages affected by the current commit. Do **not** regenerate or rewrite unrelated pages from scratch.
- On the first analyzed commit (when template placeholders are still present), populate `PROJECT_OVERVIEW.md`, `INDEX.md`, `HISTORY.md`, and initial `components/*.md` pages for the relevant parts of the codebase.
- Preserve existing entries in `HISTORY.md`; add a new entry for the current commit without erasing prior history.

## 3. Knowledge Base Structure
Maintain only the following Markdown files under `knowledge-base/`:
- `knowledge-base/INDEX.md`: Top-level map linking to `PROJECT_OVERVIEW.md`, `HISTORY.md`, and every `components/*.md` file with a one-line description of each component.
- `knowledge-base/PROJECT_OVERVIEW.md`: What the software does, its main components, overall architecture and design, key interactions, and system-level `[UNVERIFIED]` quality risks.
- `knowledge-base/HISTORY.md`: Chronological log of analyzed commits recording:
  - What changed in the commit.
  - Why it changed, when supported by evidence (commit message, PR, or issue); otherwise state that the rationale is not documented.
  - How the change affects other components or parts of the software.
  - Any `[UNVERIFIED]` inconsistencies or quality risks introduced, changed, or resolved.
- `knowledge-base/components/<component>.md`: One focused page per major component or subsystem (use concise lowercase kebab-case filenames, e.g., `components/replay-engine.md`). Document the component's responsibility, key files and entry points, design details, dependencies and cross-component effects, notable changes, and `[UNVERIFIED]` quality risks. Create the `components/` directory when adding the first component page.

## 4. Strict Edit Boundaries
- Edit **only** `knowledge-base/INDEX.md`, `knowledge-base/PROJECT_OVERVIEW.md`, `knowledge-base/HISTORY.md`, and `knowledge-base/components/*.md`.
- Do **not** modify `knowledge-base/AGENTS.md`, `repository/`, `github-data/`, `replay-state.json`, or any other file.
- Do **not** delete existing knowledge-base files.
- Do **not** create commits or alter Git history. The replay command stages and commits your updates.
