# Working in this repository

Use uv sync --locked and uv run; do not install globally. Keep mining and evaluation in disposable offline Docker containers. Never execute task source on the host. Preserve source references, original reports, hashes, failed attempts and controls. Require fail-to-pass evidence, healthy regressions, reference repeats, source isolation and honest limits remain required. Keep competition-specific policies and tests in the original competition repository. Keep solution/test labels out of agent inputs. Do not overwrite frozen output directories. Run uv run pytest -q after changes. Record architecture and exact tested image identities; do not infer portability or current qualification from old controls. Never include credentials or competition-provided tasks in releases. Source licenses and provenance accompany task data.


## Dataset release scope

- Linux AMD64 is the release target. Retain existing ARM64 results as historical
  evidence; do not run additional ARM64 qualification unless requested.
- Automatic private checkpoints, Kaggle uploads and final archiving are suspended
  for this dataset project at the user's request (6 December 2026). This includes
  qualification outputs located in the competition repository. Keep local raw
  logs, controls, hashes and failed/interrupted attempts. Archive only when the
  user explicitly requests it again; retain existing backups.
- This exception does not apply to unrelated competition work. Keep the repository
  and HF dataset public as authorized. Preserve versioned release tags.

- The initial release applies `docs/release-exclusions.json` (13 task exclusions:
  two Flask tree-warning tasks and 11 semantic-review failures). Require the
  documented source-isolation policy for all retained tasks, including only its
  fixed Werkzeug ancestor author-format handling. Preserve original evidence and
  earlier candidates. This is release selection, not a general repository ban.


## Python checks

- Run `uv run ruff check .`, `uv run ruff format --check .` and
  `uv run pytest -q` before pushing code changes. Use `uv run ruff format .`
  to format edits. Do not format frozen data, results or release directories.
- CI runs the tooling suite on Python 3.12/3.13; it does not replace per-task
  Docker qualification. Do not give CI HF credentials or model/GPU workloads.
- `main` is protected by `.github/branch-protection.json`, including for admins.
  Use PRs with passing checks and resolved conversations; squash merges only.
  No human review approval is required while there is one maintainer. Do not
  weaken protection or rewrite release tags without explicit authorization.
- GitHub Actions uses read-only workflow permissions and cannot approve PRs.
  First-time fork contributors need maintainer approval to run workflows.
- The replication repository and HF dataset are public. Use versioned dataset
  revisions in examples and preserve published release tags.
