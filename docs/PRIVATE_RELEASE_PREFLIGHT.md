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
