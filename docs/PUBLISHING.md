# Publication and release maintenance

The public dataset is [Python Repair Tasks v0.1.2](https://huggingface.co/datasets/aismlv/python-repair-tasks/tree/v0.1.2).
It contains 1,513 tasks from 34 repositories. The full and agent-input views load
without an HF account or token; pin `revision="v0.1.2"` for reproducibility.
The code repository is also public. Dataset and code use separate Git histories
and separate `v0.1.2` tags.

The released local candidate is `dist/release-v16`. Exact hashes, public HF
revision and verification are in [RELEASE_SELECTION.json](RELEASE_SELECTION.json).
Before publication, the user authorized squashing the private dataset history
into one `v0.1.2` commit and tag. All release files were verified again after the
squash and downloaded without authentication. Earlier snapshots, raw evidence
and private development metadata remain local; automatic Kaggle archiving is
still suspended for this project.

## Future dataset releases

Prepare a new immutable candidate and version rather than changing published
release tags. Keep original evidence and compare all changed payload files.
Run the local integrity/privacy/HF-loading audit before publication:

```bash
uv sync --locked --extra hub
uv run pytest -q
HF_HUB_OFFLINE=1 uv run --extra hub python scripts/repair_tasks/release_preflight.py \
  --folder <new-candidate> --privacy-review docs/privacy-review.json \
  --load-hf --out results/release-preflight.json
```

The publisher creates a **new destination** only; it refuses to adopt an existing
namesake. Use `publish --private` or `publish --public` explicitly for new
destinations. It binds visibility and exact uploaded files in its receipt, then
downloads and verifies the exact commit. Existing-destination changes require an
explicitly scoped update, an expected parent commit and a fresh remote receipt.
The uploader never changes an existing repository's visibility. Do not squash
public history or move published tags without explicit authorization.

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
