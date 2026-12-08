# Component license review — 8 December 2026

The release uses the SWE-bench Pro distribution approach: replication/evaluation
code is Apache-2.0, while third-party task content retains applicable upstream
terms. No new non-commercial restriction or replacement dataset-content license
is imposed. This review supports the documented distribution approach; it does
not grant unrestricted rights over downstream training, model weights or outputs.

The original audit covered 36 repositories and 1,235 pinned repository/base pairs.
The current release selects 1,513 tasks from 34 repositories. Original audit
findings remain in [license-review.json](license-review.json), with a dated current
resolution section. Excluded Flask and Pylint task-specific assets and notices
are absent from the release. Historical detector labels such as `NOASSERTION`
are not authoritative component terms.

The release ships `source-notices.json` with per-task component terms and source
URLs, exact-base root and ancestor notices, affected-file copyright/license
headers, packaging declarations, changed merge notices where applicable, scoped
file-level overrides and modification provenance. Notice bytes are checksummed.
Full MIT, BSD, Apache, GPL, LGPL, MPL and PSF texts accompany that evidence; their
pinned SPDX upstream URLs and hashes are in `license-texts.json`. These supplement,
not replace, project-specific attribution.

Important scopes remain explicit:

- Lark includes MPL-2.0 files; Pygments includes scoped GPL fixture material.
  The repository label does not override those paths. Source/test changes and
  their corresponding source are supplied as patches against public pinned bases.
- Older Inflect bases replaced a full MIT notice with an SPDX MIT declaration.
  Their exact-base declaration and copyright header, plus the preceding full MIT
  notice and migration commit, are retained. The notice recovery gap is resolved.
- Original PR prose is treated as a contribution under the repository's applicable
  license, based on [GitHub Terms D.6](https://docs.github.com/en/site-policy/github-terms/github-terms-of-service#6-contributions-under-repository-license)
  (observed 8 December 2026). This is an interpretation of the contribution terms,
  not a new grant: separate contributor agreements, quotations and third-party
  linked material retain their own terms and attribution.
- Repo2RLEnv 0.9.5 at `9d8b155766d85f73da6a0c467aec104c821ac49a`
  has Apache-2.0 and MIT package components. The embedded PR-runtime verifier is
  Apache-2.0. The applicable upstream attribution accompanies exported assets;
  see [upstream third-party notices](https://github.com/huggingface/Repo2RLEnv/blob/9d8b155766d85f73da6a0c467aec104c821ac49a/THIRD_PARTY_NOTICES.md).

This release distributes recipes, notices, reports and patches rather than
prebuilt dependency/container images. Users who redistribute built images need
to comply with those components' terms too. Loading the dataset adds no license
click-through; the component manifest and notices travel with the data.

The previous outstanding notice-recovery, component-manifest and report-basis
items are now addressed for this candidate under the chosen approach. This is a
practical distribution review, not an exhaustive authorship audit or legal opinion.
No public upload or visibility change was performed during preparation.
