# Release validation — 8 December 2026

The released candidate `dist/release-v16` contains **1,513 tasks, 34 repositories,
1,212 repair families and 1,224 pinned repository/base pairs**. The exact release
hashes and final preflight are recorded in [RELEASE_SELECTION.json](RELEASE_SELECTION.json).
Original results and all earlier candidates remain unchanged. Historical private HF
revisions below were retired by the public v0.1.2 squash; use the release tag.

| Check | Coverage and result |
| --- | --- |
| Fresh execution | Every selected task has Linux AMD64 unchanged/reference/repeated-reference controls. At least one required test fails unchanged; regression guards stay healthy; both references pass all declared required/regression tests. |
| Environment | Shared AMD64 bootstraps rebuilt without cache; installed dependency versions match frozen original inventories. The final bundle includes 57 shared recipe layers, their complete parent closure, and actual per-task cleanup. |
| Isolation | All 1,513 pass the documented policy. 1,461 have clean raw Git fsck; 52 Werkzeug tasks use fixed author-format handling for four known ancestor commits, with raw diagnostics and successful ancestry proofs retained. No Flask tree-warning adjudications are included. |
| Source copies | Enhanced explicit-module scan covers every exact selected image. One real vendored standalone `typing_extensions` copy was removed and that task fully regraded. Forty broader-scan adapter/type-declaration findings were rechecked under a narrow distinction; no runtime library copies remain under the documented scan. |
| Fresh installation | Independent local Git clone, separate cold uv cache, `uv sync --locked --extra hub`, Python 3.12.15; pinned Repo2RLEnv built successfully. No preexisting environment or private competition package was needed. |
| HF format | Both dataset configurations load offline through the actual pinned Datasets library; all rows, label boundaries, task/proof/image identities, recipe plans, licenses, checksums and archive members are checked. |
| Real recovery | Mistune359 rebuilt from public pinned source and packaged recipe without cached builds. Dependency versions match; unchanged F2P 0/1 and P2P 11/11; both references 1/1 and 11/11; strict isolation and enhanced scan pass. |
| Additional recovery | Packaging 1024 rebuilt from the final candidate and final tested code: unchanged F2P 0/1 and P2P 5,288/5,288; both references 1/1 and 5,288/5,288; dependency, isolation and enhanced source-copy checks pass. |
| Patch grading | The independently recovered Mistune image passes its known reference patch and rejects an empty patch. These are evaluator controls, not agent solves. |
| Novel mining | New bounded Click discovery/inspection produced Click3902, not present in the release. Unchanged F2P 0/10 and P2P 205/205; both references 10/10 and 205/205; isolation and enhanced image scan pass. Collect → freeze → local export succeeds. Three earlier candidates correctly produced no F2P and were skipped. |
| Semantic review | 50 source tasks sampled: 39 retained, 11 excluded. Six retained representative cases have caveats. The other 1,474 release tasks are outside this manual sample. |
| Public content | Exact-member privacy review accepts only reviewed upstream fixtures, example/stack-trace paths and inert original-generation metadata/comments. New or changed matches fail preflight. Git history is scanned separately before tag freeze. |

All task execution above was Linux AMD64 under ARM64 macOS Docker Desktop
emulation. Native AMD64-host coverage, exhaustive semantic correctness, model
solve rates and pristine held-out status are not established. Related families
are correlated and original public reports can expose implementation hints.

Controls use offline fresh containers without host mounts, 3 GiB memory, four
CPUs and a 256-PID limit. Default outer test allowance is 600 seconds; Pygments3005
uses 1,800 seconds after a preserved unchanged-run timeout. Observed source-isolation allowances are 60 seconds for 1,510 proofs and 300
seconds for Pygments3005, SymPy30512 and typing_extensions333 followups. A separate
recommended 300-second allowance applies to new recovery runs. Test scripts, flags and
internal timeouts are unchanged. Recovery reads matching per-task qualification
limits and rejects mismatched image platforms.

The original 1,526-task sweep and its failures/follow-ups are historical evidence.
The initial sweep recorded 1,522 policy passes, two Flask tree-warning cases,
one Pygments timeout and one SymPy audit timeout. Separate follow-ups resolved
the timeouts; the two Flask tasks and 11 later semantic-review failures are
outside this release. Earlier ARM64 results remain historical; no additional
ARM64 qualification, model/GPU work or competition scoring was performed here.

The final tooling suite passes **217 tests**, including in the independent checkout.
The final offline preflight loads both configurations with 1,513 rows each and
verifies 20 checksummed files and 28,621 archive members, with zero unreviewed privacy
findings. The current Astra fixes and 217-test suite are recorded separately in
[ASTRA_REVIEW.md](ASTRA_REVIEW.md). Exact receipts are bound in the selection manifest.

At the private review checkpoint, the code repository was private. See the selection manifest for the private HF review upload and exact revision. The private HF revision `1d748838f39866b917da964cca6831e7cc40b2ce` passed exact remote inventory
and download verification for all 21 files. Both configurations also load from this real private HF revision with 1,513 rows
each. Public visibility has not been enabled. Automatic
private checkpointing and Kaggle archiving remain suspended for this project.


The dataset-card revision `bff17b2a59f687e06aae26c3dec2d32ea4437163` changes only README.md and
checksums.json. Its tables cover all 34 source repositories, task intents, patch
and test statistics; source attribution links the pinned Repo2RLEnv pipeline.
Task tables and assets are byte-identical to the verified data revision above.
HF configuration metadata is unchanged; all 21 remote files verify at the new
revision. The card generator is covered by the existing 217-test suite.


Python tooling now uses Ruff 0.17.6 for lint/import/format checks. GitHub CI passed
all 217 tests independently on Linux Python 3.12 and 3.13, alongside lint/format.
The change was a mechanical Python cleanup; embedded SCAN/PROBE program bytes
are unchanged. This is tooling coverage, not new dataset-task grading. The
main-branch policy is prepared but GitHub returned 403 because the repository
is private on the current plan. No visibility or collaborator grants changed.


## HF interface naming — 8 December 2026

Release-v13 uses configurations `full` (default) and `agent_inputs`, each with a
single `train` split containing all 1,513 tasks. There is no supplied validation
or test split. Both configurations and default loading were verified locally and
from the real private HF revision `bd8c7c99c9429b5c5dc270fa0bb1880a549c7f2d`.
All 21 remote files verify; only README/configuration metadata and its checksum
changed. Task records, IDs, patches, controls and the asset archive are unchanged.
The naming regression test brings the suite to 218 tests; Linux CI passed on
Python 3.12 and 3.13. Older validation receipts retain their original names.


## Selection criteria and competition provenance — 8 December 2026

The card and replication README now link the Kaggle competition and describe
bounded repository/date retrieval, structural filters, inherited synchronous-edit
screening and historical subset targets, execution gates and partial semantic
review. Candidate `dist/release-v14` changes only README.md and its checksum
relative to v13. Both local HF views still load 1,513 tasks; all 28,621 archive
members and all 21 remote files verify. The private HF revision is
`144d62361b506e7782a98c8a0c8a17de20a81ed8`. Ruff checks and all 218 tests pass.
No task data, configuration metadata, qualification evidence or visibility changed.


## Card introduction cleanup — 8 December 2026

Candidate `dist/release-v15` replaces the repeated generator paragraph with the
replication-repository link. Repo2RLEnv attribution remains in the summary;
version 0.9.5, pinned source and runtime link remain in the references. Only
README.md and its checksum changed. All 28,621 archive members and 21 remote
files verify at private HF revision `fbc1782b39246c6353c324ead29bfbb27a26913d`.
Ruff and all 218 tests pass; task data and configuration metadata are unchanged.


## Public replication code — 8 December 2026

The user authorized squashing private development history into one public
`v0.1.2` root commit and tag, publishing the replication code and activating the
prepared CI/branch policy. The final tracked snapshot has no unreviewed credential
or personal-workspace-path findings. Earlier history is retained only in a private
local backup; the public refs contain no earlier development tags.

CI runs Ruff and pytest on Python 3.12/3.13. The protected main branch requires
an up-to-date PR, all three checks, linear history and resolved conversations,
including for admins; force pushes and deletion are blocked. Reviewer approvals
remain zero for the sole maintainer. Repository merge settings permit squash only.
The HF dataset remains private at its verified revision; code publication adds no
new task grading or portability claim.


## Public dataset v0.1.2 — 8 December 2026

The user authorized dataset publication and squashing its private development
history. The public HF repository has one commit named `v0.1.2`,
`57ad9e92cd5a54e89215cde39239c23d81865cab`, and tag `v0.1.2` resolves to it.
The annotated tag's object ID differs from the commit ID; resolution is checked
through the tag revision rather than by comparing the tag object's SHA.

Release-v16 changes only public card wording and its checksum relative to v15.
Task tables, asset archive and configuration metadata are unchanged. The full
local privacy/integrity audit verifies 1,513 records and 28,621 archive members.
All 21 public files download with matching hashes without authentication; both
views load 1,513 rows using `token=False`, with `full` still the default. There is
no access gate. Ruff and all 218 tooling tests pass; no new task grading or model
work was performed. The replication README links the dataset and uses the public
release tag in its loading examples.
