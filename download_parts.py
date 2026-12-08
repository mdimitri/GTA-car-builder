"""Download the two weight files of the part segmentation into models-part\, resuming and checking them.

Their licences are not this app's: see "Licence note" in README.md before using them.
"""
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PINS = json.loads((ROOT / "parts-pins.json").read_text(encoding="utf-8"))
ATTEMPTS = 200  # Hugging Face may reset connections again and again; what has arrived is kept


def digest(path):
    hasher = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(block)
    return hasher.hexdigest()


def fetch(item):
    target = ROOT / item["to"]
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and target.stat().st_size == item["bytes"] and digest(target) == item["sha256"]:
        print(f"{item['to']}: already there")
        return
    part = target.with_name(target.name + ".part")
    url = f"https://huggingface.co/{item['repo']}/resolve/{item['revision']}/{item['file']}"
    for attempt in range(1, ATTEMPTS + 1):
        have = part.stat().st_size if part.exists() else 0
        if have >= item["bytes"]:
            break
        try:
            request = urllib.request.Request(url, headers={"Range": f"bytes={have}-", "User-Agent": "model-download"})
            with urllib.request.urlopen(request, timeout=60) as answer:
                if have and answer.status != 206:  # the server started over
                    have = 0
                with open(part, "ab" if have else "wb") as handle:
                    for block in iter(lambda: answer.read(1 << 20), b""):
                        handle.write(block)
        except (OSError, urllib.error.URLError) as exc:
            print(f"{item['to']}: attempt {attempt}: {exc}; {part.stat().st_size if part.exists() else 0} bytes so far")
            time.sleep(5)
    if not part.exists() or part.stat().st_size != item["bytes"] or digest(part) != item["sha256"]:
        sys.exit(f"{item['to']}: not complete or not the expected file; delete {part} and run again")
    part.replace(target)
    print(f"{item['to']}: downloaded")


if __name__ == "__main__":
    for entry in PINS["weights"]:
        fetch(entry)
