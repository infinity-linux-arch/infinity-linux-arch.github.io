#!/usr/bin/env python3
"""Refresh the public release metadata used by the Infinity Linux website."""

from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import Request, urlopen
import json
import re
import sys


DISTROWATCH_URL = "https://distrowatch.com/table.php?distribution=infinity&pkglist=true"
SOURCEFORGE_URL = "https://sourceforge.net/projects/infinity-linux/files/"
OUTPUT = Path(__file__).resolve().parents[1] / "release.json"
USER_AGENT = "InfinityLinuxWebsiteReleaseCheck/1.0 (+https://infinity-linux-arch.github.io/)"


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text = []
        self.links = []
        self._link = None

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._link = {"href": dict(attrs).get("href", ""), "text": []}

    def handle_data(self, data):
        self.text.append(data)
        if self._link is not None:
            self._link["text"].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._link is not None:
            self._link["text"] = " ".join(self._link["text"]).strip()
            self.links.append(self._link)
            self._link = None


def fetch(url, limit=2_000_000):
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*"})
    with urlopen(request, timeout=25) as response:
        return response.read(limit).decode(response.headers.get_content_charset() or "utf-8", "replace")


def page_data(html):
    parser = PageParser()
    parser.feed(html)
    return " ".join(parser.text), parser.links


def version_tuple(version):
    numbers = re.findall(r"\d+", version or "")
    return tuple(int(part) for part in numbers) if numbers else ()


def distrowatch_release():
    text, _ = page_data(fetch(DISTROWATCH_URL))
    match = re.search(
        r"(?:Distribution\s+)?Release\s*:?[\s\-–]{0,20}((?:19|20)\d{2}(?:[.\-]\d{1,2}){1,2})",
        text,
        re.IGNORECASE,
    )
    if not match:
        raise ValueError("DistroWatch page did not expose a release version")
    return match.group(1).replace("-", ".")


def sourceforge_release():
    text, links = page_data(fetch(SOURCEFORGE_URL))
    latest = re.search(
        r"Download\s+Latest\s+Version\s+([^\s()]+\.iso)(?:\s*\(([^)]+)\))?",
        text,
        re.IGNORECASE,
    )
    if not latest:
        # SourceForge sometimes omits the banner from its HTML response.
        latest = re.search(r"(Infinity[_ -]Linux[-_ ]((?:19|20)\d{2}(?:[.\-_]\d{1,2}){1,2})[^\s<>\"]*\.iso)", text, re.IGNORECASE)
        if not latest:
            raise ValueError("SourceForge page did not expose a latest ISO filename")
        filename = latest.group(1)
        size = None
    else:
        filename, size = latest.group(1), latest.group(2)

    version_match = re.search(r"((?:19|20)\d{2}(?:[.\-_]\d{1,2}){1,2})", filename)
    if not version_match:
        raise ValueError("Could not read a release version from the latest ISO filename")
    version = re.sub(r"[-_]", ".", version_match.group(1))
    date = None
    date_parts = version_tuple(version)
    if len(date_parts) == 3:
        try:
            date = datetime(date_parts[0], date_parts[1], date_parts[2]).strftime("%d %b %Y")
        except ValueError:
            pass

    checksum = None
    checksum_names = ("sha256", "sha-256", "checksum")
    checksum_links = list(links)
    for link in links:
        folder_name = link["text"].strip()
        folder_version = re.search(r"(?:19|20)\d{2}(?:[.\-_]\d{1,2}){1,2}", folder_name)
        if folder_name.lower() != "iso" and not (folder_version and folder_version.group(0).replace("-", ".").replace("_", ".") == version):
            continue
        folder_url = urljoin(SOURCEFORGE_URL, link["href"])
        if not folder_url.startswith(SOURCEFORGE_URL) or folder_url == SOURCEFORGE_URL:
            continue
        try:
            _, folder_links = page_data(fetch(folder_url))
            checksum_links.extend(folder_links)
        except Exception as error:
            print(f"SourceForge folder not readable ({error})", file=sys.stderr)

    for link in checksum_links:
        label = f"{link['text']} {link['href']}".lower()
        if any(name in label for name in checksum_names) and link["href"]:
            checksum_url = urljoin(SOURCEFORGE_URL, link["href"])
            try:
                checksum_text, _ = page_data(fetch(checksum_url))
                hash_match = re.search(r"\b([a-f0-9]{64})\s+\*?" + re.escape(filename) + r"\b", checksum_text, re.IGNORECASE)
                if hash_match:
                    checksum = hash_match.group(1).lower()
                    break
            except Exception as error:
                print(f"Checksum file not readable ({error})", file=sys.stderr)

    return {"version": version, "date": date, "size": size, "filename": filename, "sha256": checksum}


def version_date(version):
    parts = version_tuple(version)
    if len(parts) != 3:
        return None
    try:
        return datetime(parts[0], parts[1], parts[2]).strftime("%d %b %Y")
    except ValueError:
        return None


def main():
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    distrowatch_version = None
    sourceforge = None

    try:
        distrowatch_version = distrowatch_release()
    except Exception as error:
        print(f"DistroWatch: {error}", file=sys.stderr)

    try:
        sourceforge = sourceforge_release()
    except Exception as error:
        print(f"SourceForge: {error}", file=sys.stderr)

    if not sourceforge and not distrowatch_version:
        raise RuntimeError("Both release sources failed; keeping the current release.json unchanged")

    if distrowatch_version and (
        not sourceforge or version_tuple(distrowatch_version) >= version_tuple(sourceforge["version"])
    ):
        release = {
            "version": distrowatch_version,
            "date": version_date(distrowatch_version),
            "size": sourceforge["size"] if sourceforge and distrowatch_version == sourceforge["version"] else None,
            "sha256": sourceforge["sha256"] if sourceforge and distrowatch_version == sourceforge["version"] else None,
            "source": "distrowatch",
        }
    else:
        release = {**sourceforge, "source": "sourceforge"}

    previous = {}
    if OUTPUT.exists():
        try:
            previous = json.loads(OUTPUT.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    visible_fields = ("version", "date", "size", "sha256", "source")
    changed = any(release.get(key) != previous.get(key) for key in visible_fields)
    release["updated_at"] = now if changed else previous.get("updated_at", now)
    OUTPUT.write_text(json.dumps(release, indent=2) + "\n", encoding="utf-8")
    print(f"Published release metadata for {release['version']} (source: {release['source']})")


if __name__ == "__main__":
    main()
