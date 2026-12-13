# Read-only private release preflight

This is a preliminary safety gate for the future autonomous RSS bridge, not
an automatic publication implementation. It must remain separate from any
provider call, article generation, private-store mutation, or public-site
write.

Offline tests (synthetic fixtures only):

```sh
python -m unittest tests.test_editorial_release_preflight -v
```

With the existing authorized private-store credential, a single existing
article can be inspected without publication or paid calls:

```sh
python -m src.editorial_release_preflight --article agent:<uuid>/science/1
```

The audit checks all seven production stages, seven or eight image slots, the
actual DOCX digest and canonical visible-text digest against its manifest,
each image digest against the ledger, minimum image width, and whether the
stored RSS body exactly matches a fresh render from the verified package.
It requires all mandatory QA checks, and content-addressed quality reports
bound to the exact text. Unresolved issues, incomplete detectors, unavailable
fact checks and pending image-rights review cannot qualify for automatic release.
Cinema and other private-only provenance cases remain manual until a suitable
release rights gate has explicitly been implemented and approved. The output is a diagnostic only, never an
approval. Missing legacy evidence blocks the audit; it is not reconstructed
or modified.

The launch gate additionally requires the site publication and auto-release
flags, a selected channel, and explicit launch/active flags in the existing
RSS policy. No configuration is changed by this patch.

After launch, classification also requires the explicit owner launch timestamp
(`future_rss_delivery.owner_launch_at`, not set by this patch). Older packages
stay manual. The public index is checked for an exact prior transfer, conflicting
versions and duplicate content. Classification never writes or approves anything.

Remaining work before a live autonomous bridge:
- verify that the real private evidence format and all applicable release gates
  match these checks, including completed escalation where required;
- connect the explicit owner launch boundary to the control plane;
- wire the verified candidate to the existing publication route and test
  transaction/concurrency, idempotent writes, and RSS build without writing
  real content or dispatching a production job;
- separately verify the actual Dzen import and its native-draft behavior.

Do not enable site publication, submit RSS, issue orders, or resume a
blocked production article as part of this test.


## Held transfer bundle

`src/editorial_private_transfer.py` prepares the article record and its
verified images in memory using a per-invocation read snapshot. The record
is explicitly held (`review_pending`, `publication_authorized: false`,
`release_hold: true`). The manifest binds every file to its SHA-256.
`stage_bundle` accepts only a scratch directory outside the repository,
uses an atomic directory rename, and recognizes identical retries. Conflicting
or corrupted existing bundles are refused rather than replaced. No remote
write, model call, publication workflow or actual Dzen import is performed.

Offline test command:

```sh
python -m unittest tests.test_editorial_release_preflight tests.test_editorial_private_transfer -v
```

The remaining activation step needs a separately approved release transaction
with a fresh owner launch check, Git commit compare-and-swap, verified site/RSS
build, and an independently verified Dzen import. Scratch staging is not that
transaction and never sets release authorization.


## Post-launch proposal and isolated build

The private release planner checks the global owner launch, selected channel,
package completion boundary and order's pinned release time and length
policy. The new record is bound to the exact package/text, quality report,
and each image hash. The existing site builder rechecks those bindings and
refuses held or tampered records. The proposal is verified in a disposable
checkout against the existing static site builder, RSS validator, exact
article GUID in both feeds, and copied asset hashes.

`.github/workflows/zen-core-auto-rss-release.yml` is a new, dormant,
manual-dispatch-only adapter. It shares the existing private publication
concurrency group; on main, only after the explicit owner launch, it can read
the existing production ledger, verify and build in an isolated worktree,
commit exactly the verified article and images against an unchanged main,
and request the existing guarded site deployment. No force push, no provider
transport and no scheduler change. Do not execute it before owner launch.
The current production flags and the absent launch timestamp keep it closed.

Local synthetic tests cover the release time, archive boundary, duplicate
identity, asset tampering, exact RSS build and refusing existing-file conflicts.
The existing intake runner's 15-minute scheduled tick now includes a separate
release-due job. It checks the explicit owner launch before dispatching one
batch, independently of the production job. It adds no new cron schedule or
provider calls. The batch selects only completed autonomous scheduled jobs
whose release time has arrived and whose package completion follows launch;
manual orders and earlier archives require separate handling. At most 18
verified proposals are staged in one checkout and committed together. Existing
article identities are skipped, and a failed individual evidence check does
not stop other eligible candidates.

A repeat of an explicit article dispatch can verify and rebuild an already
committed automatic release without rewriting files or changing its release
date. If the deployment dispatch fails after a successful commit, the
existing scheduled site build remains the fallback; an explicit article
dispatch can request deployment again. No deployment-success receipt is
fabricated by the planner. The 15-minute tick is a polling interval, not a
guarantee of publication at an exact minute.

Real private-store compatibility, the protected-main push and deployment,
and actual Dzen import remain to be verified after owner authorization. No
actual release has been attempted. The new job and workflow remain in a
draft branch, and current publication flags are unchanged.

## Integration contract after #291 (still pre-launch)

The held-transfer preview is not an approval path. A new automatic proposal
requires the effective **autonomous** ledger mode, both the package completion
and the due instant on/after the owner launch boundary, and a valid v2 delivery.
For a scheduled article the Moscow slot, channel and item number must agree
with the actual planner key and the pinned due time. A direct ID cannot promote
a held, manual or semi-autonomous order. Dates are compared without flooring
the owner launch time to a millisecond.

The planner and manual publisher share a read-only verifier, not the owner's
approval operation. Exactly two different content-addressed reviews are read
from the delivery manifest. They bind the source Markdown digest, visible
prose, title, ordered reviewed images, DOCX and cached feed to one delivery.
There is no directory scan or fallback to another review for automatic release.
Legacy packages remain eligible only for their existing manual/held routes.

The ledger must have the complete rights check and each approved image must
match both its private sidecar and the ledger fingerprints. Only the public
source/credit fields are retained, never an asset download URL, private grant,
provider model or report body. Unchecked, pending and unsupported rights
evidence stays held. A private cinema still or a generated illustration is
not cleared by this change. Metadata is not independent legal clearance.

The final build rechecks proof dates, both pins, detector references, image
order, bytes and required credits. Both RSS copies must have the exact expected
body and cover, and the HTML page must contain the reviewed credited body.
A changed ledger or launch configuration during audit/build invalidates the
scratch checkout. All checks are offline fixtures; no remote publication,
Dzen import or live compatibility is inferred.

Run from the combined checkout:

```sh
python -m unittest tests.test_editorial_private_release tests.test_editorial_release_runner \
  tests.test_editorial_release_preflight tests.test_editorial_private_transfer \
  tests.test_editorial_release_schedule tests.test_editorial_publish tests.test_editorial_rss_preflight
```

### Local commit comparison

The runner also returns SHA-256 per verified file. The detached-checkout helper
checks the original base, a clean tracked index, expected paths, regular
added blobs and their exact byte hashes, then checks the commit's only parent
and tree. It performs no network operation. The existing dormant adapter
rechecks the remote immediately before the non-force push and verifies the
exact remote SHA before requesting deployment, including recovery. These are
independent guards, not an atomic transaction spanning the private store,
GitHub and Dzen. A changed base or ambiguous delivery must be rechecked.

Offline: python -m unittest tests.test_editorial_release_commit
uses only a fresh local bare repository and file transport for the
non-fast-forward case. No production branch is involved.
