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

The audit checks all seven production stages, the seven image slots, the
actual DOCX digest against its manifest, each image digest against the ledger,
minimum image width, and whether the stored RSS body exactly matches a fresh
render from the verified package. The output is a diagnostic only, never an
approval. Missing legacy evidence blocks the audit; it is not reconstructed
or modified.

The launch gate additionally requires the site publication and auto-release
flags, a selected channel, and explicit launch/active flags in the existing
RSS policy. No configuration is changed by this patch.

Remaining work before a live autonomous bridge:
- verify current-version text/quality evidence (including its distinct
  normalized text hash), applicable genre checks, and unresolved escalation;
- bind authorization to an explicit owner launch boundary; exclude archived
  articles unless separately approved and make transfer idempotent;
- wire the verified candidate to the existing publication route and test
  transaction/concurrency, duplicate handling, and RSS build without writing
  real content or dispatching a production job;
- separately verify the actual Dzen import and its native-draft behavior.

Do not enable site publication, submit RSS, issue orders, or resume a
blocked production article as part of this test.
