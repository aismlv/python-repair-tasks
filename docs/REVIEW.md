# Code and public-content review — 8 December 2026

An independent reviewer examined the private replication repository; confirmed
findings were reviewed and fixed. The current suite covers complete nested recipe
closure, exact task/source/control/proof identities, strict process exits, positive
consistent test counters, immutable attempts, clean label boundaries, publication
resume/visibility behavior, public-source checks and per-task qualification limits.
Publication interruption handling is tested with mocks; real remote publication
and download verification remain publication-time operations.

Further review fixed small-collection pilot selection, recovery tooling hashes,
missing or unbound qualification receipts, exact tested-recipe comparisons,
follow-up result roots, full component attribution, and standalone-module copy
scanning. The enhanced image scan exposed one real vendored `typing_extensions`
copy. Its task image was cleaned and all three functional controls and isolation
checks were rerun successfully. Third-party Hypothesis adapters and stub-only
Jedi/typeshed declarations are distinguished from runtime library copies.

Every release file and archive member is scanned for credentials and personal
workspace paths. Reviewed matches are bound to exact member/hash/pattern entries
in [privacy-review.json](privacy-review.json); any new or changed match fails the
preflight. Accepted matches are public upstream fixtures/example paths and inert
original-generation metadata/lock comments. The portable inventory does not
require those historical host paths. No live credentials or private competition
payloads belong in the release. The Git history is separately scanned before
freezing the tag.

Semantic review is a 50-task sample, not an all-task claim: 11 exclusions and
39 retained tasks, including six explicit representative caveats. The current
release removes those 11 and the two earlier Flask exceptions. See
[quality review](quality-review.json), [validation](VALIDATION.md) and
[selection](RELEASE_SELECTION.json).


The subsequent [Astra review](ASTRA_REVIEW.md) led to six confirmed fixes and
a corrected immutable release-v8. The 217-test suite and real private HF upload,
exact-revision download/inventory verification and remote loading are recorded
in [RELEASE_SELECTION.json](RELEASE_SELECTION.json). Both repositories remain
private while the user reviews the dataset.
