# Publication and dataset review

The reviewed candidate is `dist/release-v15`, version 0.1.2. Its hashes, private HF
revision and verification receipt are in [RELEASE_SELECTION.json](RELEASE_SELECTION.json).
The replication repository is public at `v0.1.2`; the HF dataset remains private.
Earlier candidates and raw evidence are retained privately. Automatic Kaggle archiving is
suspended; the private review dataset was explicitly requested by the user.

The private review dataset already exists. The following upload command is for a
**new destination**; the publisher will not adopt an existing namesake. Card-only
edits update README and its checksum atomically against the current parent commit,
then verify the exact remote revision.

For a new destination, from the reviewed code checkout:

```bash
uv sync --locked --extra hub
uv run pytest -q
HF_HUB_OFFLINE=1 uv run --extra hub python scripts/repair_tasks/release_preflight.py \
  --folder dist/release-v15 --privacy-review docs/privacy-review.json \
  --load-hf --out results/private-review-preflight.json
uv run python scripts/repair_tasks/hub_dataset.py publish \
  --folder dist/release-v15 --repo-id <namespace>/<new-dataset> --private
```

The uploader creates only the requested visibility, uploads the exact verified
file inventory and verifies downloads at the exact commit. Pending state and
receipts live beside the candidate as `release-v11-hub-pending.json` and
`release-v11-hub-receipt.json`. After interruption, inspect that state before using
`--resume` for the identical candidate and visibility. A lost create response
without a bound creation receipt requires inspection; a namesake is never
silently adopted. Remote visibility mismatches are refused.

The user reviews the private dataset before its public release. The replication
repository was authorized for public release separately. Neither public code nor
the `v0.1.2` tag changes dataset visibility. The uploader never changes the
visibility of an existing destination; promoting the current private dataset
requires a separate explicit instruction.

## Public code maintenance

The public Git history starts with one `v0.1.2` root commit and tag. Earlier private
commits and retired tags are preserved in a private local backup, outside the
published repository. Historical validation records retain their original source
identities; use `v0.1.2` for the published source.

CI runs Ruff and pytest on Python 3.12/3.13. `main` requires all three checks,
an up-to-date PR and resolved conversations, including for administrators. It
blocks force pushes and deletion, requires linear history and uses squash merges.
No reviewer approval is required while there is one maintainer. Public users can
submit PRs; only maintainers with write access can merge them.

The exact settings are versioned in
[branch-protection.json](../.github/branch-protection.json) and
[repository-settings.json](../.github/repository-settings.json). Actions tokens
are read-only and cannot approve PRs; first-time fork contributors need approval
to run workflows. CI receives no HF credentials and performs no task grading,
model inference or publication.

Do not include private controller logs, caches or raw private history in public
assets. Dataset release notes should link the exact HF revision, code tag,
checksums, validation scope and component licensing.
