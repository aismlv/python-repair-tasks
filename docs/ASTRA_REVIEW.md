# Astra code review — 8 December 2026

The user requested an independent Astra review before a private HF upload. The
parent assessed each finding against the code and retained evidence; all six
confirmed issues below were fixed. A new release-v8 preserves every task's
original report, source/test/verifier bytes and existing passing controls/proofs.
Release-v7 and its earlier metadata remain unchanged historical evidence.

| Finding | Resulting behavior |
| --- | --- |
| Wildcard uploads and incomplete inventory checks | Upload exactly the checksummed filenames plus checksums.json. Reject extra local files, links, unlisted archive members and unexpected files in the exact remote commit. Only HF-managed .gitattributes may be additional. |
| Interrupted repository creation | Persist creating and successful-but-unbound creation states. Resume a bound successful creation only while empty; refuse ambiguous lost-create responses and pre-existing namesakes instead of adopting/overwriting them. |
| Earlier dependency drift masked by a matching leaf | Require every rebuilt bootstrap layer to match its saved versions before task controls. Preserve per-layer observations and an all-layer verdict. |
| Cached verification scope mismatch | Cached controls/proofs must match the requested architecture and exact canonical import scope. Existing evidence is preserved on mismatch. |
| Batch verification hardcoded ARM64 and hid failures | Derive architecture from the image receipt, reject contradictory job settings, record per-task/job failures and report a failed batch. |
| Recommended audit limit mislabeled as observed | Bind actual observed limits to every proof: 1,510 at 60 seconds and Pygments3005, SymPy30512, typing_extensions333 at 300 seconds. Record the recommended 300-second recovery limit separately. |

Astra independently checked all 1,513 settings/proof identities and source-evidence
hashes, plus F2P/P2P totals, public source identities and 1,137 distinct notice
blobs. The parent reviewed the changes and regression cases. The locked suite
passes **217 tests**, including real checksum/archive verification with a mocked
Hub, private visibility/resume behavior and proof-bound settings. No task source
ran on the host. Existing task execution evidence remains the AMD64 emulation
coverage and disclosed semantic sample in [VALIDATION.md](VALIDATION.md).

Private creation requires an explicit `--private`; public creation requires
`--public`. Visibility is bound in pending state and download receipts. The
publisher never changes an existing repository's visibility. GitHub was private
at this review checkpoint; the replication code is now public at v0.1.2. The exact dataset release commit and download verification are recorded
in [RELEASE_SELECTION.json](RELEASE_SELECTION.json).
