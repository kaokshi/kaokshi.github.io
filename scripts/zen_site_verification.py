"""Rebuild the last known published site and add one Dzen verification file.

Fail closed if known live pages differ or contain feed items. No article data is
read or released, and no existing publication configuration is changed.
"""
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.request import urlopen
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
COMMIT = "9484e389da30bb3e82d76e6e571fb40dc32d558e"
BASE = "https://kaokshi.github.io/"
NAME = "zen_kD1vSU7R6BW4mdoszq5EoDlR1h3qYApJnoTy63JS1qEynlACiV6SwvD7hluAFqa8.html"
CONTENT = b'<meta name="zen-verification" content="kD1vSU7R6BW4mdoszq5EoDlR1h3qYApJnoTy63JS1qEynlACiV6SwvD7hluAFqa8" />\n'
FILES = ("index.html", "styles.css", "cinema/index.html", "legends/index.html",
         "science/index.html", "rss/index.html", "about/index.html", "sitemap.xml",
         "robots.txt", "feeds/cinema.xml", "feeds/legends.xml", "feeds/science.xml")


def normalize(data):
    data = data.replace(b"\r\n", b"\n")
    return re.sub(rb"<lastBuildDate>.*?</lastBuildDate>", b"<lastBuildDate/>", data)


def main():
    verification = (ROOT / NAME).read_bytes().replace(b"\r\n", b"\n")
    if verification != CONTENT:
        raise SystemExit("verification_file_mismatch")
    destination = ROOT / "verification-site"
    if destination.exists():
        # The staging directory is generated output, never a source of truth.
        # A stale copy from an interrupted run must not block a rerun, but an
        # unexpected tracked file would mean this script stopped owning it.
        if subprocess.run(["git", "ls-files", "--error-unmatch", "verification-site"],
                          cwd=ROOT, capture_output=True).returncode == 0:
            raise SystemExit("staging_directory_is_tracked")
        shutil.rmtree(destination)
    with tempfile.TemporaryDirectory(prefix="zen-pages-baseline-") as temp:
        work = Path(temp)
        for name in ("src/build.py", "config/site.json"):
            path = work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(subprocess.check_output(["git", "show", COMMIT + ":" + name], cwd=ROOT))
        subprocess.run(["python", str(work / "src/build.py")], check=True, cwd=work)
        site = work / "site"
        expected = set(FILES) | {".nojekyll"}
        actual = {str(p.relative_to(site)).replace("\\", "/") for p in site.rglob("*") if p.is_file()}
        if actual != expected:
            raise SystemExit("unexpected_historical_build_files")
        for name in FILES:
            with urlopen(BASE + name, timeout=20) as response:
                if response.status != 200:
                    raise SystemExit("live_baseline_unavailable")
                live = response.read(2_000_001)
            if len(live) > 2_000_000 or normalize(live) != normalize((site / name).read_bytes()):
                raise SystemExit("live_baseline_mismatch:" + name)
            if name.startswith("feeds/") and ET.fromstring(live).findall("./channel/item"):
                raise SystemExit("live_feed_not_empty")
            # Preserve the current live bytes, including RSS timestamps.
            (site / name).write_bytes(live)
        (site / NAME).write_bytes(CONTENT)
        shutil.copytree(site, destination)
    print("Verified known live pages, empty feeds and one verification file; no articles added.")


if __name__ == "__main__":
    main()
