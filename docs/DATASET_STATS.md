# Dataset statistics — 8 December 2026

Computed from the exact `dist/release-v16` candidate. [Machine-readable statistics](dataset-stats.json)
retain full repository counts and distributions; [selection](RELEASE_SELECTION.json)
binds the release hashes.

| Measure | Value |
| --- | ---: |
| Tasks | 1,513 |
| Source repositories | 34 |
| Repair families | 1,212 |
| Additional variants within families | 301 |
| Pinned repository/base pairs | 1,224 |
| Median source patch | 16 changed lines across 2 files |
| Median report | 912 characters |
| Required fail-to-pass test occurrences | 7,661 |
| Regression test occurrences | 888,476 |
| Matching Linux AMD64 qualification | 1,513 / 1,513 |
| Shared AMD64 recipe layers | 57 |
| Total files / archive members verified | 20 / 28,621 |
| Release size / compressed asset archive | 162.8 MiB / 47.0 MiB |

Merged-source dates span **2023-07-02 to 2026-11-07**.
Original generation dates and historical partitions are preserved provenance.

| Annotated intent | Tasks |
| --- | ---: |
| bug_fix | 1,059 |
| feature | 278 |
| compatibility | 48 |
| refactor | 47 |
| performance | 34 |
| deprecation | 27 |
| compatibility_deprecation | 12 |
| presentation_change | 4 |
| typing | 2 |
| maintenance | 1 |
| testing | 1 |

The largest sources are SymPy 184, Pytest 171, Astroid 169, Packaging 117,
Platformdirs 108, Pygments 104, Click 90 and More-itertools 76. Families stay within
repositories; variants are correlated observations. Historical partitions are
not new recommended splits, and 166 families span historical partitions. Keep
whole families/repositories together when creating splits.

Every selected task has fresh unchanged/reference/repeated-reference controls,
source-isolation evidence under the documented policy, matching dependency
versions and enhanced source-copy checks on the exact tested AMD64 image. The
execution used ARM64-host AMD64 emulation; native AMD64 hosts and agent solve
rates have not been measured. The 52 Werkzeug author-format cases are disclosed
in [qualification](qualification-amd64.json). Thirty-eight unchanged controls
also have failures outside the declared F2P/P2P guards; both references are clean
under the qualification policy.

Manual statement/reference/test review covered 50 source tasks: 39 retained and 11
excluded, alongside the earlier 2 Flask exclusions. The release has 1,474 tasks
outside that manual sample. Six representative retained tasks have explicit
caveats and three short reports have limitation notes. Original reports can
contain solution hints. Targeted tests do not guarantee exhaustive correctness.

All 1,513 records have per-task component terms and retained notice evidence.
Detector labels (`NOASSERTION` included) are descriptive; the component manifest,
exact-source notices and file-level overrides govern the recorded license scope.
See [license review](LICENSE_REVIEW.md).

F2P/P2P counts are task-test occurrences, not unique tests across repositories.
Patch counts include documentation/changelog paths. The newly mined Click 3902
pipeline smoke is separate and is not added to the frozen 1,513-task release.
