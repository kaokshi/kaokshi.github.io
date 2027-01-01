"""Local, offline derivation from the *independent* provider admin inventory.

No HTTP client, CLI credential, GitHub write or permission to spend. The input
is an existing JSON response of the admin list endpoint, never a bearer token
or the self-description of the key under test. Never send the inventory to CI.
"""
import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import period


def inventory_pin(raw, project):
    payload = period.parse(raw)
    # The documented KeysList and an array of KeysList both carry data[].
    pages = [payload] if type(payload) is dict else payload
    period.require(type(project) is str and project and project == project.strip()
                   and type(pages) is list and bool(pages))
    rows = []
    for page in pages:
        period.require(type(page) is dict and set(page) == {"data"} and type(page["data"]) is list)
        for row in page["data"]:
            period.require(type(row) is dict and type(row.get("name")) is str
                           and type(row.get("hash")) is str and not any(
                               key in row for key in ("key", "token", "api_key", "secret")))
            rows.append(row)
    period.require(len({row["hash"] for row in rows}) == len(rows))
    matches = [row for row in rows if row["name"].strip().casefold() == project.casefold()]
    period.require(len(matches) == 1)
    row = matches[0]
    period.require(row["name"] == project and row.get("disabled") is False
                   and row.get("limit_reset") == "daily" and period.rub(row["limit"]) > 0
                   and not any(c in row["hash"] for c in ("*", "…", "•", "...")))
    return period.inventory_id_fingerprint(row["hash"])


def save_pin(pin, path):
    directory = path.parent.resolve(strict=True)
    period.require(not directory.is_relative_to(Path(__file__).resolve().parents[2])
                   and not any((p / ".git").exists() for p in (directory, *directory.parents)))
    # O_EXCL also refuses a symlink. Only the derived fingerprint is written.
    with os.fdopen(os.open(directory / path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(pin)


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        pin = inventory_pin(sys.stdin.buffer.read(524289), args.project)
        save_pin(pin, args.out)
    except Exception:
        print("Independent project pin not saved.", file=sys.stderr)
        return 1
    print("Local project pin saved. No authentication or approval performed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
