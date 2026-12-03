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
import xml.etree.ElementTree as ET


DISTROWATCH_URL = "https://distrowatch.com/table.php?distribution=infinity"
SOURCEFORGE_URL = "https://sourceforge.net/projects/infinity-linux/files/"
SOURCEFORGE_BEST_RELEASE_URL = "https://sourceforge.net/projects/infinity-linux/best_release.json"
SOURCEFORGE_RSS_URL = "https://sourceforge.net/projects/infinity-linux/rss?path=/"
OUTPUT = Path(__file__).resolve().parents[1] / "release.json"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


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


def fetch(url, limit=2_000_000, accept="text/html,application/xhtml+xml,application/json,*/*"):
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept, "Referer": "https://sourceforge.net/"})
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
    text, links = page_data(fetch(DISTROWATCH_URL))
    version_pattern = r"((?:19|20)\d{2}(?:[.\-]\d{1,2}){1,2})"
    for pattern in (
        rf"(?:Distribution\s+)?Release\s*:?\s*{version_pattern}",
        rf"(?:Latest\s+)?Version\s*:?\s*{version_pattern}",
        rf"Infinity(?:\s+Linux)?[^\d]{{0,80}}{version_pattern}",
    ):
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1).replace("-", ".")
    for link in links:
        match = re.search(r"[?&]version=((?:19|20)\d{2}(?:[.\-]\d{1,2}){1,2})", link["href"])
        if match:
            return match.group(1).replace("-", ".")
    excerpts = re.findall(r".{0,35}(?:release|version|20\d{2}).{0,55}", text, re.IGNORECASE)
    raise ValueError(f"Could not find the release version; page excerpts: {' | '.join(excerpts[:4]) or 'none'}")


def sourceforge_page_release():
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


def sourceforge_best_release():
    payload = json.loads(fetch(SOURCEFORGE_BEST_RELEASE_URL, accept="application/json"))
    candidates = []

    def visit(value, context=""):
        if isinstance(value, dict):
            file_value = next(
                (value.get(key) for key in ("filename", "name", "file", "path", "url", "download_url")
                 if isinstance(value.get(key), str) and ".iso" in value[key].lower()),
                None,
            )
            if file_value:
                filename_match = re.search(r"([^/?#]+\.iso)", file_value, re.IGNORECASE)
                if not filename_match:
                    filename = ""
                else:
                    filename = filename_match.group(1)
                version_match = re.search(r"((?:19|20)\d{2}(?:[.\-_]\d{1,2}){1,2})", filename)
                if version_match:
                    size = next((value.get(key) for key in ("size", "filesize", "size_bytes") if value.get(key) is not None), None)
                    if isinstance(size, (int, float)):
                        size = f"{size / (1024 ** 3):.1f} GB" if size >= 1024 ** 3 else f"{size / (1024 ** 2):.0f} MB"
                    candidates.append({
                        "version": re.sub(r"[-_]", ".", version_match.group(1)),
                        "date": None,
                        "size": size if isinstance(size, str) else None,
                        "filename": filename,
                        "sha256": value.get("sha256"),
                        "_rank": 1 if "linux" in context.lower() else 0,
                    })
            for key, child in value.items():
                visit(child, f"{context}/{key}")
        elif isinstance(value, list):
            for child in value:
                visit(child, context)

    visit(payload)
    if not candidates:
        raise ValueError("best_release.json did not contain a versioned ISO")
    latest = max(candidates, key=lambda item: (item["_rank"], version_tuple(item["version"])))
    latest.pop("_rank", None)
    return latest


def sourceforge_rss_release():
    feed = ET.fromstring(fetch(SOURCEFORGE_RSS_URL, accept="application/rss+xml,application/xml,text/xml,*/*"))
    releases = []
    for item in feed.findall(".//item"):
        text = " ".join(part.strip() for part in item.itertext() if part.strip())
        match = re.search(r"([^/\\\s<>\"]+\.iso)", text, re.IGNORECASE)
        if not match:
            continue
        filename = match.group(1)
        version_match = re.search(r"((?:19|20)\d{2}(?:[.\-_]\d{1,2}){1,2})", filename)
        if not version_match:
            continue
        size_match = re.search(r"\((\d+(?:\.\d+)?\s*(?:GB|MB))\)", text, re.IGNORECASE)
        date = None
        published = item.findtext("pubDate")
        if published:
            try:
                from email.utils import parsedate_to_datetime
                date = parsedate_to_datetime(published).strftime("%d %b %Y")
            except (TypeError, ValueError):
                pass
        releases.append({
            "version": re.sub(r"[-_]", ".", version_match.group(1)),
            "date": date,
            "size": size_match.group(1) if size_match else None,
            "filename": filename,
            "sha256": None,
        })
    if not releases:
        raise ValueError("release feed did not contain a versioned ISO")
    return max(releases, key=lambda item: version_tuple(item["version"]))


def sourceforge_release():
    errors = []
    releases = []
    for label, reader in (
        ("best_release.json", sourceforge_best_release),
        ("files page", sourceforge_page_release),
        ("release RSS feed", sourceforge_rss_release),
    ):
        try:
            releases.append(reader())
        except Exception as error:
            errors.append(f"{label}: {error}")
    if releases:
        return max(releases, key=lambda item: (version_tuple(item["version"]), bool(item.get("size")), bool(item.get("sha256"))))
    raise RuntimeError("; ".join(errors))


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
        print("Release sources are temporarily unavailable; preserving the existing release.json", file=sys.stderr)
        return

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
