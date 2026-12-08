"""Search for photos that are free to use: Wikimedia Commons and Openverse.

Only CC0, CC BY, CC BY-SA and public domain results are returned. Results whose licence is
missing or something else are counted and reported, never passed off as free.
"""
import html
import logging
import re
import time
from urllib.parse import urlparse

import requests

from . import VERSION

PAGE_SIZE = 20
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
OPENVERSE_API = "https://api.openverse.org/v1/images/"
MAX_DOWNLOAD = 40 * 1024 * 1024


class SourceError(RuntimeError):
    pass


log = logging.getLogger("vb.sources")


def user_agent(contact=""):
    # Deliberately generic: nothing about the person or machine unless they add a contact themselves.
    suffix = f"; {contact}" if contact else ""
    return f"VehicleBuilderLocal/{VERSION} (single-user desktop tool{suffix}) python-requests/{requests.__version__}"


class Client:
    def __init__(self, contact="", session=None, sleep=time.sleep, retries=4):
        self.session = session or requests.Session()
        self.headers = {"User-Agent": user_agent(contact)}
        self.sleep = sleep
        self.retries = retries

    def get(self, url, params=None, headers=None, stream=False):
        """GET with exponential back-off on HTTP 429 and 503."""
        for attempt in range(self.retries + 1):
            started = time.time()
            try:
                response = self.session.get(url, params=params, headers={**self.headers, **(headers or {})},
                                            timeout=30, stream=stream)
            except requests.RequestException as exc:
                log.warning("GET %s failed after %.1f s", url, time.time() - started, exc_info=True)
                raise SourceError(f"network error: {type(exc).__name__}")
            log.info("GET %s %s -> %s in %.1f s (attempt %s)", url, params or "", response.status_code,
                     time.time() - started, attempt + 1)
            if response.status_code not in (429, 503) or attempt == self.retries:
                break
            try:
                wait = float(response.headers.get("Retry-After", ""))
            except ValueError:
                wait = 2.0 ** attempt
            if wait > 30:  # the server asks for a long pause: tell the person instead of hanging
                raise SourceError(f"rate limited; try again in {int(wait)} s")
            self.sleep(max(wait, 1.0))
        if response.status_code == 429:
            raise SourceError("rate limited (HTTP 429); wait a while and try again")
        if response.status_code >= 400:
            raise SourceError(f"HTTP {response.status_code}")
        return response

    def get_json(self, url, params=None, headers=None):
        try:
            return self.get(url, params, headers).json()
        except ValueError:
            raise SourceError("the server did not answer with JSON")

    def download(self, url):
        check_url(url)
        response = self.get(url, stream=True)
        check_url(getattr(response, "url", None) or url)  # after redirects
        data = bytearray()
        for block in response.iter_content(1 << 16):
            data += block
            if len(data) > MAX_DOWNLOAD:
                raise SourceError("file is too large")
        return bytes(data)


def check_url(url):
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    if (parts.scheme != "https" or "." not in host or host == "localhost" or host.endswith((".local", ".localhost"))
            or re.fullmatch(r"[\d.]+", host) or ":" in host):
        raise SourceError("refusing to download from that address")


def plain(value):
    """Commons metadata is HTML; keep the text only."""
    text = html.unescape(re.sub(r"<[^>]*>", " ", str(value or "")))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:300] or None


def web_url(value):
    value = str(value or "").strip()
    if value.startswith("//"):
        value = "https:" + value
    return value if value.startswith(("https://", "http://")) else None


def is_free(licence):
    """True for CC0, public domain, CC BY and CC BY-SA (any version or country port)."""
    text = re.sub(r"[\s_]+", "-", (licence or "").strip().lower())
    if re.search(r"(^|-)(nc|nd)(-|$)", text):
        return False
    return bool(re.match(r"(cc0|cc-zero|pd($|-)|pdm($|-)|public-domain|cc-by(-sa)?($|-\d)|cc-by-sa)", text))


def _commons_info(page):
    info = (page.get("imageinfo") or [{}])[0]
    meta = {k: v.get("value") for k, v in (info.get("extmetadata") or {}).items()}
    return info, meta


def commons_item(page):
    info, meta = _commons_info(page)
    licence = plain(meta.get("LicenseShortName")) or plain(meta.get("License"))
    if not info or not (is_free(plain(meta.get("License"))) or is_free(licence)):
        return None
    if str(meta.get("NonFree", "")).lower() in ("true", "1"):
        return None
    return {
        "key": f"commons:{page['pageid']}",
        "source": "commons",
        "title": page.get("title", "").removeprefix("File:"),
        "file_title": page.get("title"),
        "thumb_url": info.get("thumburl") or info.get("url"),
        "file_url": info.get("url"),
        "page_url": info.get("descriptionurl"),
        "author": plain(meta.get("Artist")) or plain(meta.get("Credit")),
        "licence": licence,
        "licence_url": web_url(meta.get("LicenseUrl")),
        "width": info.get("width"),
        "height": info.get("height"),
    }


def search_commons(client, query, page=0):
    """Return (items, has_more, number skipped for licence or type)."""
    data = client.get_json(COMMONS_API, params={
        "action": "query", "format": "json", "formatversion": "2",
        "generator": "search", "gsrsearch": f"{query} filetype:bitmap", "gsrnamespace": "6",
        "gsrlimit": str(PAGE_SIZE), "gsroffset": str(page * PAGE_SIZE),
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": "330",
        "iiextmetadatalanguage": "en",
    })
    if "error" in data:
        raise SourceError(str(data["error"].get("info", "Commons API error"))[:200])
    pages = sorted((data.get("query") or {}).get("pages") or [], key=lambda p: p.get("index", 0))
    items = [item for item in map(commons_item, pages) if item]
    return items, "continue" in data, len(pages) - len(items)


def commons_download_url(client, item, width=1920):
    """A scaled copy is plenty for the cutout and much kinder to the server than the original."""
    data = client.get_json(COMMONS_API, params={
        "action": "query", "format": "json", "formatversion": "2", "titles": item["file_title"],
        "prop": "imageinfo", "iiprop": "url|mime", "iiurlwidth": str(width)})
    pages = (data.get("query") or {}).get("pages") or [{}]
    info = (pages[0].get("imageinfo") or [{}])[0]
    return info.get("thumburl") or info.get("url") or item["file_url"]


def openverse_item(result):
    code = str(result.get("license") or "").lower()
    version = str(result.get("license_version") or "").strip()
    names = {"cc0": "CC0", "pdm": "Public domain", "by": "CC BY", "by-sa": "CC BY-SA"}
    if code not in names or not result.get("url") or not result.get("id"):
        return None
    licence = names[code] + (f" {version}" if version and code != "pdm" else "")
    return {
        "key": f"openverse:{result['id']}",
        "source": "openverse",
        "title": plain(result.get("title")) or "untitled",
        "thumb_url": web_url(result.get("thumbnail")) or web_url(result.get("url")),
        "file_url": web_url(result.get("url")),
        "page_url": web_url(result.get("foreign_landing_url")),
        "author": plain(result.get("creator")),
        "licence": licence,
        "licence_url": web_url(result.get("license_url")),
        "width": result.get("width"),
        "height": result.get("height"),
    }


def search_openverse(client, query, page=0, token=""):
    headers = {"Authorization": f"Bearer {token}"} if token else None
    data = client.get_json(OPENVERSE_API, params={
        "q": query, "license": "cc0,pdm,by,by-sa", "page": str(page + 1), "page_size": str(PAGE_SIZE),
    }, headers=headers)
    results = data.get("results") or []
    items = [item for item in map(openverse_item, results) if item]
    return items, page + 1 < int(data.get("page_count") or 0), len(results) - len(items)
