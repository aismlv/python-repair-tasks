# Python Repair Tasks

Mine, verify and reproduce executable Python software-change tasks from public
GitHub pull requests. This repository is the replication code for a Hugging Face
dataset release. It also supports mining new tasks without competition software,
model weights, Kaggle credentials or organizer wheels.

**Dataset:** [Python Repair Tasks v0.1.2 on Hugging Face](https://huggingface.co/datasets/aismlv/python-repair-tasks).

Mining preserves the original title and body. Tasks contain a pinned base commit,
reference source patch, hidden-test verifier, dependency recipes and qualification
evidence. Bug fixes, features, compatibility changes and async code are supported.
Linux AMD64 is the release target; existing ARM64 results are historical evidence.
Original reports can contain implementation suggestions; these are not guaranteed
issue-only or contamination-free tasks.

## What a task contains

A task asks an agent to change a real Python repository at a specific commit.
Its reference patch comes from a merged PR; its executable tests determine
whether a proposed change solves the task. The reference is one known solution,
not a requirement that the agent reproduce the same diff.

The HF release supplies these pieces:

| Artifact | Contents and use |
| --- | --- |
| `data/agent-inputs.jsonl` (`agent_inputs` configuration) | Task ID, repository, pinned base commit and original problem statement. Give this view and a clean base checkout to the agent. |
| `data/tasks.jsonl` (`full`, default configuration) | Full records: the input fields, reference `patch`, `test_patch`, verifier script, F2P/P2P test IDs, source URL, family/intent metadata, license attribution, isolation status and fresh AMD64 qualification. Use for training or evaluator setup. |
| `task-assets.tar.gz` | Native task directories with `instruction.md`, `task.toml`, `environment/Dockerfile`, `solution/patch.diff`, `solution/solve.sh` and `tests/test.sh`; the actual tested AMD64 bootstrap Dockerfiles, dependency locks and per-task cleanup, original source snapshots, fresh controls and isolation evidence. |
| `manifest.json`, `checksums.json` | Release hashes and an inventory of exact asset files. |
| This repository | Code to mine more tasks, reconstruct environments, run controls, grade candidate patches and prepare a release. |

Docker **build recipes and dependency locks** are supplied. Prebuilt Docker
images and complete source checkouts are not included. Recovery fetches the
pinned public source, rebuilds the shared bootstrap and per-task image, and
records the resulting image IDs. A Dockerfile that refers to an old local tag
is not usable on its own; `recovery.py` resolves and rebuilds that parent from
the portable recipe inventory.

Reference patches and grading tests belong to the evaluator during evaluation.
They are copied into a separate grading container after the agent environment
has been created. Original PR wording can itself mention a solution; selecting
`agent_inputs` removes evaluator fields, but cannot make the original wording
free of such hints.

## Selection criteria

This collection grew out of our work on Kaggle’s
[Google – The Gemma 4 Developer Agent Competition](https://www.kaggle.com/competitions/gemma-4-developer-agent).
We independently mined tasks from public GitHub pull requests, then requalified
them for general Python-agent training and evaluation.

- **Source scope:** merged PRs from selected public repositories, explicit date windows and bounded per-repository retrieval. This is not an exhaustive or random sample of Python development.
- **Change scope:** require nonempty source and test patches; limit source changes to 50 files. Heuristics exclude backports, cherry-picks, reverts, release/version chores, branch syncs and CI-only source changes. Identical normalized source edits are deduplicated within a repository.
- **Historical choices:** the original collection screened for synchronous edits. Earlier training subsets used repository caps and date, intent and report-length targets; this release also retains supplementary family variants, so those subset quotas do not describe the full collection.
- **Execution gates:** require a failing unchanged baseline, healthy regression guards and two passing reference controls, plus dependency, source-isolation and external library-copy checks on the recorded AMD64 environment.
- **Release review:** exclude confirmed statement/reference/test mismatches and tasks failing the release isolation policy. Manual semantic review covers only the disclosed sample in [the validation record](docs/VALIDATION.md).

These criteria favor changes covered by reproducible targeted tests. Original PR
wording is preserved and may contain solution hints. New mining permits valid
async changes and has no competition sampling caps; it cannot restore previously
skipped tasks.

## How the pipeline works

```text
repositories + dates + dependency locks
  → discover merged PRs → freeze reports/diffs → split source and test changes
  → mine fail/pass tests in Docker → materialize original-wording tasks
  → verify controls and source isolation → review/annotate → freeze → HF export
```

| Stage | Filters and checks actually applied |
| --- | --- |
| Discover | Explicit repositories, merge-date interval and per-repository retrieval limit. Prior discovery records can be skipped. GitHub search limitations and incomplete results are recorded; this is bounded retrieval, not an exhaustive or random sample. |
| Inspect | Freeze the PR response and diff. Require a public source repository and a merged, non-draft PR with changed files in the requested date range. Retain the pinned upstream title filter excluding backports, cherry-picks, reverts, release/version chores and branch syncs; it is heuristic and can produce false exclusions. Split test files by the upstream path heuristic (test directories including `test`, `tests`, `e2e`, `testing`, `__tests__`, and pytest-style filenames, with docs/examples exclusions). Require nonempty source and test patches, reject CI-only source changes, and limit source patches to 50 files. Deduplicate identical normalized source edits within a repository. Errors and exclusion reasons are retained. |
| Mine | Run the pinned native Repo2RLEnv PR-runtime verifier in an offline Docker sandbox at the PR base, first with test changes and then with source plus test changes. Require a fail-to-pass test. Preserve the original PR title/body when materializing the task. The default validation timeout is 180 seconds. |
| Verify | Build the task image and run three fresh containers: unchanged (`nop`), reference (`oracle`) and repeated reference. Require parsed, consistent, positive F2P/P2P totals; at least one required failure unchanged; all required and regression tests passing in both reference runs; healthy regression guards throughout. Extra failures outside declared guards are allowed in the unchanged run only. Each grading container has no network or host mounts, 3 GiB memory, four CPUs and a 256-PID limit. |
| Source isolation | Before evaluator labels are copied, require the exact clean base checkout, only the base branch, no remotes or recorded PR head/merge fix objects, valid Git-object checks and explicit library imports from `/workspace`. Task, source, instruction, control and image identities are hash-bound. Missing, failed or contradictory proof prevents qualification. The current policy allows four fixed Werkzeug ancestor author-format errors only with ancestry evidence; separately adjudicated Flask tree warnings are excluded from this release. |
| Review and collect | Require a recorded family and intent annotation before a task becomes eligible. Review whether the report describes the behavior exercised by the tests and fixed by the reference. Compute patch size, report indicators and codebase footprint; these describe the collection rather than prove correctness. A metadata annotation does not automate semantic review. |
| Freeze | Recheck source/report/patch/control/proof hashes and task identity. Preserve every eligible reviewed variant, portable recipe files and parent dependencies. Verify recipe hashes and resolve the complete build graph. Optional repository holdout keeps related families together. No competition quotas or sampling caps are applied. |
| Export | Recheck every task and its bound evidence, attach exact-source license notices, separate agent inputs from evaluator labels, package assets, and write checksums. Local verification hashes the release files and archive members; remote publication additionally downloads and verifies the exact uploaded commit. |

New mining allows valid async changes, module/class-level edits and features.
It has no minimum report-word count, no requirement to add a new test function,
and no single-source-file restriction. Async classification, report-length/size
indicators and optional comparison-corpus overlaps are recorded without excluding
records. Native filters listed above still shape what is collected. The existing
1,513-task release collection also inherits earlier competition-era selection; relaxed
new defaults do not recover tasks that were never mined.

`qualify.py` and `recovery.py` also scan explicit import modules for runtime
library copies outside the intended checkout, including installed, cached,
vendored and bytecode copies. Cleanup must precede fresh controls. Third-party
adapters and stub-only type declarations are distinguished from runtime source.
Standalone modules are audited as well as packages. Passing targeted tests,
Git/import isolation and source-copy hygiene are separate checks.

## Example input and output

This is a synthetic illustration of the format, not a released task. Starting
with a merged PR whose title/body say “Trim surrounding whitespace when
normalizing a name”, mining separates the source change from its regression
tests. The agent-facing output is:

```json
{
  "instance_id": "example__names-42-original",
  "repo": "example/names",
  "base_commit": "<pinned 40-character Git commit>",
  "problem_statement": "Trim surrounding whitespace when normalizing a name\n\nNormalizing \" Alice \" should return \"alice\"."
}
```

The evaluator's reference patch could be:

```diff
diff --git a/names.py b/names.py
--- a/names.py
+++ b/names.py
@@ -1,2 +1,2 @@
 def normalize_name(text):
-    return text.lower()
+    return text.strip().lower()
```

The full record also carries a hidden test patch checking whitespace and test
IDs used as F2P and P2P guards. An illustrative successful qualification is
`nop: F2P 0/1, P2P 3/3`, then `oracle: F2P 1/1, P2P 3/3` twice, with a strict
source-isolation pass. The native task directory contains:

```text
evaluator-tasks/example__names-42-original/
  instruction.md
  task.toml
  environment/Dockerfile
  solution/patch.diff
  solution/solve.sh
  tests/test.sh
provenance/                         # source, controls, proofs, shared recipes
task-index.jsonl
```

The agent edits the clean base checkout and returns its own patch. Evaluation
applies that patch in a fresh container, adds the hidden tests and runs the
verifier. The score comes from test outcomes rather than diff similarity.

## Install and load

Python 3.12 or 3.13, uv, Git and Docker are required. Mining public PRs also uses
an authenticated GitHub CLI. No model, GPU, Kaggle account or organizer wheel is
required. Repo2RLEnv is pinned to commit
`9d8b155766d85f73da6a0c467aec104c821ac49a` (0.9.5).

```bash
uv sync --locked --extra hub
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
```

The public dataset is [aismlv/python-repair-tasks](https://huggingface.co/datasets/aismlv/python-repair-tasks).
Load version `v0.1.2` without an HF account or token:

```python
from datasets import load_dataset

inputs = load_dataset(
    "aismlv/python-repair-tasks",
    "agent_inputs",
    split="train",
    revision="v0.1.2",
)
full = load_dataset(
    "aismlv/python-repair-tasks",
    "full",
    split="train",
    revision="v0.1.2",
)
```

`full` is the default configuration; omitting its name loads the same full view.
Both configurations contain all 1,513 tasks in a single `train` split. No separate
validation/test split is supplied. Keep related families and repositories together
when creating your own evaluation split.

## Rebuild and evaluate a task

Download the complete HF snapshot, including tables, manifest, checksums and asset
archive, into `dist/release`. Then:

```bash
uv run python scripts/repair_tasks/hub_dataset.py verify --folder dist/release
mkdir -p data/tasks
# Extract only the verified archive into a fresh directory.
tar -xzf dist/release/task-assets.tar.gz -C data/tasks
uv run python scripts/repair_tasks/recovery.py plan \
  --bundle data/tasks --out results/recovery-plan.json
uv run python scripts/repair_tasks/recovery.py recover \
  --bundle data/tasks --task-id lepture__mistune-359-original \
  --out results/mistune-recovery-v1
```

Recovery fetches pinned public commits, resolves the complete portable parent
recipe graph, builds without cache, compares installed dependency versions, and
runs unchanged/reference/repeated-reference controls, isolation and source-copy
checks. It records new image identities. Builds need network; grading uses fresh
offline containers without host mounts. Task code executes only inside Docker.
Historical local metadata paths in `task.toml` are inert generation provenance;
the portable recipe inventory supplies recovery inputs. Later qualification
receipts record the tested platform, image and limits.

Give an agent the four-field input and the clean task image produced by recovery.
Do not expose this repository's evaluator bundle, source snapshot of the PR,
reference patch or hidden tests. Grade the agent's patch with the recovered image
ID from the recovery receipt:

```bash
uv run python scripts/repair_tasks/workflow.py evaluate \
  --task data/tasks/evaluator-tasks/lepture__mistune-359-original \
  --image <recovered-image-id> --patch candidate.diff \
  --platform linux/amd64 --test-timeout 600 --out results/candidate-v1
```

Passing tests measures the declared change and regression guards. It does not
prove all behavior correct. Requalification after rebuilding is required; image
build success alone is insufficient. For the exceptional Pygments3005 task, use
the recorded 1,800-second outer timeout instead of 600 seconds. Internal verifier
flags and timeouts are preserved. Observed source-isolation allowances were 60
seconds for 1,510 tasks and 300 seconds for three followups. Recovery uses a
separate recommended 300-second allowance; both are bound to the original proofs.
See `qualification-settings.json` in the archive.

## Mine new tasks

All outputs use fresh versioned directories. Pick the date range and repositories
explicitly; no hidden competition cutoffs, quotas or async exclusions are applied.

1. Clone source repositories into `data/sources/<owner>__<repo>` and pin the
   bootstrap checkout. Create a version-and-hash dependency lock for each project.
   Example inputs and locks for Click and Starlette are in `scripts/repair_tasks/`.
2. Build a Docker bootstrap. Dependencies and checkout installation execute in
   Docker, not on the host:

```bash
uv run python scripts/repair_tasks/workflow.py build \
  --repo pallets/click --source data/sources/pallets__click \
  --dependencies scripts/repair_tasks/click-dependencies.lock \
  --module click --platform linux/amd64 --out results/click-bootstrap-v1
uv run python scripts/repair_tasks/expansion.py discover \
  --repos pallets/click --after 2026-11-08 --until 2026-12-08 \
  --limit 50 --out results/discovery-v1
uv run python scripts/repair_tasks/expansion.py inspect \
  --discovery results/discovery-v1/discovery.json --sources data/sources \
  --out results/inspection-v1
uv run python scripts/repair_tasks/expansion.py mine \
  --catalog results/inspection-v1/catalog.json \
  --image results/click-bootstrap-v1/image.json --limit 12 \
  --out results/mining-v1
uv run python scripts/repair_tasks/expansion.py verify \
  --run results/mining-v1 --module click --out results/controls-v1 --platform linux/amd64
```

Native Repo2RLEnv prefilters, source/test separation and execution verification
remain active. Limits bound resource use and can be changed explicitly; they are
not claims about an optimal mining distribution. Use `--previous` on discovery
and mining to avoid repeated completed candidates. Interrupted/error cases retain
logs and need a diagnosed retry rather than silent replacement.

3. Review task/report/reference alignment and assign repair-family identifiers.
   Passing targeted tests alone does not establish reference correctness. Supply
   annotations as `{"tasks": {"task-id": {"family": "...", "intent": "bug_fix"}}}`.
   A collection policy only needs each repository's `library_paths`, for example
   `{"library_paths": {"pallets/click": ["src/click"]}}`.
4. Inventory bootstrap recipes, collect control evidence and freeze:

```bash
uv run python scripts/repair_tasks/inventory.py \
  --image results/click-bootstrap-v1/image.json --out results/environments-v1.json
uv run python scripts/repair_tasks/expansion.py collect \
  --inspection results/inspection-v1/catalog.json --runs results/mining-v1 \
  --controls results/controls-v1 --sources data/sources \
  --annotations annotations.json --policy collection-policy.json \
  --environments results/environments-v1.json --out results/collection-v1
uv run python scripts/repair_tasks/expansion.py freeze \
  --catalog results/collection-v1/candidates.json \
  --review results/collection-v1/review.json --out results/frozen-v1
```

All qualified reviewed records are retained. `--validation-repos` optionally
holds out entire repositories and related families; no competition sampling caps
apply. `--comparison-corpus` on inspection/collection records overlap evidence
without silently dropping records. A reviewed validation set is not blind.

## Release scope and evidence

The prepared initial release is **1,513 tasks from 34 repositories**. Every task
has fresh Linux AMD64 unchanged/reference/repeated-reference controls, matching
bootstrap dependency versions, source-isolation evidence and source-copy checks
on its exact tested image. The recipes and evidence are included, rather than
only the older generation metadata. Prebuilt Docker images are not shipped.

The sweep ran under AMD64 emulation on ARM64 macOS Docker Desktop. Native AMD64
host execution and agent solve rates have not been measured. Of the 1,513 source
isolation proofs, 1,461 have clean raw `git fsck`; 52 Werkzeug tasks meet the
policy using a fixed four-ancestor author-format exception, with raw diagnostics
and ancestry proofs retained. The two separately adjudicated Flask tree-warning
tasks are excluded.

A manual semantic sample covered 50 tasks: 39 retained and 11 excluded because
reports did not specify the tested behavior or references were defective. Six
retained representative tasks have explicit caveats. The remaining 1,474 release
tasks have not received that manual review. Targeted controls cannot establish
exhaustive semantic correctness. See [quality review](docs/quality-review.json)
and [exclusions](docs/release-exclusions.json). All 13 exclusions are absent from
both tables, per-task assets and task-specific notice records.

The collection inherits earlier competition-era synchronous-edit and sampling
choices. General mining here allows valid async tasks and does not require
competition data. The original reports can contain solution hints, tasks and
variants are correlated, and historical partitions have been exposed during
experimentation. They are provenance, not a pristine benchmark split. Competition
policies and tests remain in the original project; see
[migration provenance](docs/MIGRATION.json).

The replication code is Apache-2.0. Task components retain applicable upstream
licenses and notices, following
[SWE-bench Pro's tooling/content separation](https://huggingface.co/datasets/ScaleAI/SWE-bench_Pro#license).
The release includes per-task component terms, exact-base/affected-file notices,
file-level overrides, full standard license texts, original-report contribution
basis, and the embedded verifier's attribution. No new non-commercial restriction
or blanket task-content license is imposed. Copyleft and file-level obligations
still apply where recorded; this is not an unrestricted grant for downstream
models. See [license review](docs/LICENSE_REVIEW.md).

[Validation](docs/VALIDATION.md) records the fresh locked installation, real task
recovery, patch grading, successful new-task mining and limits.
[Statistics](docs/DATASET_STATS.md) and [selection manifest](docs/RELEASE_SELECTION.json)
describe the exact candidate. Recompute statistics without executing task code:

```bash
uv run python scripts/repair_tasks/dataset_stats.py --folder dist/release-v16
```

The replication code and
[HF dataset](https://huggingface.co/datasets/aismlv/python-repair-tasks/tree/v0.1.2)
are public at **v0.1.2**. The dataset passed exact inventory and download-hash
verification and loads without authentication. [Independent Astra review](docs/ASTRA_REVIEW.md) records the applied
fixes; the current tooling suite has **218 passing tests**. The released dataset
candidate is `dist/release-v16`; earlier candidates and raw results are retained
privately. See [publication instructions](docs/PUBLISHING.md) for release verification
and future dataset publication. Automatic private checkpoints and Kaggle archiving remain
suspended for this dataset project.

## Development checks and CI

Ruff provides linting, import sorting and formatting; pytest covers the tooling.
Run `uv run ruff format .` to format edits. Generated data, results and frozen
release directories are excluded from formatting.

[CI](.github/workflows/ci.yml) runs lint/format checks and the unit suite on Linux
with Python 3.12 and 3.13 for pushes and pull requests. Actions are pinned to
commit hashes and use read-only permissions. CI does not grade dataset tasks,
call models or publish artifacts.

The [main-branch policy](.github/branch-protection.json) requires an up-to-date PR,
all three CI checks and resolved conversations. It applies to administrators,
requires linear history and blocks force pushes and branch deletion. Merges use
squash commits. Zero reviewer approvals are required while there is one maintainer;
raise that to one when another reviewer joins.

Contributors can fork the repository and open PRs. Public visibility does not
grant write or merge access: a maintainer merges after the required checks pass.
GitHub Actions uses a read-only token and cannot approve PRs; workflows from
first-time fork contributors require maintainer approval before running.

The public history starts with one `v0.1.2` commit. Earlier private development
history is retained outside this repository. Historical validation receipts may
identify those earlier commits; use the release tag to access the published code.
