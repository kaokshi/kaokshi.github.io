"""Run the fixed three-channel synthetic rehearsal: python -I -B scripts/zen_private_batch_offline.py

No order IDs, paths or approval inputs are accepted. No credentials are forwarded. This is not
a production entry point. The isolated worker imports only the test fixtures,
executes the real private coordinator, and discards its in-memory ledger.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


EXPECTED = {
    "schema": "zen-core/private-rehearsal-v1", "synthetic": True,
    "sealed": {"cinema": 7, "legends": 7, "science": 7},
    "parallelReaders": 3, "simulatedCharges": 44, "authorizedReviewRetries": 1,
    "newCallsOnResume": 0, "externalRequests": 0, "publicationAuthorized": False,
}
BLOCKED = {"schema": EXPECTED["schema"], "synthetic": True, "status": "blocked"}


def clean_environment():
    return (sys.flags.isolated and sys.dont_write_bytecode and __debug__
            and not any(k.upper().startswith(("ZEN_CORE_", "ROUTERAI_", "TELEGRAM_", "CLAUDY_", "EDITORIAL_"))
                        or k.upper() in {"GH_TOKEN", "GITHUB_TOKEN"} for k in os.environ))


def main():
    if len(sys.argv) != 1 or not clean_environment():
        return False
    # The test worker installs its audit hook before project imports. Give it
    # neither the parent's environment nor access to its stdin or working dir.
    fixture = Path(__file__).resolve().parents[1] / "tests/test_editorial_three_channels.py"
    with tempfile.TemporaryDirectory() as work:
        env = dict(HOME=work, USERPROFILE=work, TMPDIR=work, TEMP=work, TMP=work)
        if os.name == "nt":
            env["SystemRoot"] = os.environ["SystemRoot"]
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(fixture), "private-offline"],
            cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=150)
        return result.returncode == 0 and result.stdout.strip() == json.dumps(EXPECTED, sort_keys=True).encode()


if __name__ == "__main__":
    try:
        ok = main()
    except (OSError, subprocess.SubprocessError):
        ok = False
    # Never forward worker output, stack traces, logs, or document content.
    print(json.dumps(EXPECTED if ok else BLOCKED, sort_keys=True))
    raise SystemExit(0 if ok else 1)
