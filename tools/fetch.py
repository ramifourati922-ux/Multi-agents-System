"""Download a page politely, and keep only its readable text.

robots.txt and a delay per domain are respected. There is no login and no paywall bypass: a page
that refuses is skipped. Private addresses are refused, because URLs come from the web.
"""

import asyncio
import ipaddress
import logging
import re
import socket
import threading
import time
from collections import Counter, defaultdict
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from pydantic import BaseModel, field_validator

from settings import Settings
from tools.cache import DiskCache
from tools.search import ToolError
from tools.sources import domain

logger = logging.getLogger(__name__)

FAILURE_TTL_S = 24 * 3600
MAX_REDIRECTS = 5
MAX_PDF_PAGES = 80
_pdf_lock = threading.Lock()  # PyMuPDF is not thread-safe


class Page(BaseModel):
    url: str
    title: str = ""
    publisher: str = ""
    date: str | None = None
    text: str

    @field_validator("date")
    @classmethod
    def drop_guessed_date(cls, date: str | None) -> str | None:
        """The extractor writes 1 January when it only finds a year, often a copyright notice."""
        return None if date and date.endswith("-01-01") else date


def resolves_to_public(host: str) -> bool:
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError:
        return False
    return bool(addresses) and all(ipaddress.ip_address(a).is_global for a in addresses)


def parse_html(html: bytes, url: str) -> Page:
    import trafilatura

    document = trafilatura.bare_extraction(
        html, url=url, include_comments=False, include_tables=True, with_metadata=True
    )
    if document is None or isinstance(document, dict) or not document.text:
        raise ToolError("No readable text")
    return Page(
        url=url,
        title=document.title or "",
        publisher=document.sitename or domain(url),
        date=document.date,
        text=document.text,
    )


def parse_pdf(data: bytes, url: str) -> Page:
    import pymupdf

    with _pdf_lock, pymupdf.open(stream=data, filetype="pdf") as pdf:
        pages = [pdf[i].get_text() for i in range(min(len(pdf), MAX_PDF_PAGES))]
        meta = pdf.metadata or {}
    text = "\n\n".join(pages)
    if len(text.strip()) < 100:
        raise ToolError("The PDF has no text layer")
    made = re.match(r"D:(\d{4})(\d{2})(\d{2})", meta.get("creationDate") or "")
    title = (meta.get("title") or "").strip() or url.rsplit("/", 1)[-1]
    date = "-".join(made.groups()) if made else None
    return Page(url=url, title=title, publisher=domain(url), date=date, text=text)


class Fetcher:
    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.settings = settings
        self.cache = DiskCache(settings.cache_dir / "pages")
        self.transport = transport
        self.check_address = transport is None  # recorded pages in tests have no real address
        self._robots: dict[str, RobotFileParser | None] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._last: dict[str, float] = {}

    async def fetch(self, url: str) -> Page:
        saved = self.cache.get(url)
        if saved and "error" not in saved:
            return Page(**saved)
        if saved and self.cache.get(url, FAILURE_TTL_S):
            raise ToolError(saved["error"])
        try:
            page = await self._download(url)
        except ToolError as exc:
            self.cache.set(url, {"error": str(exc)})
            raise
        for address in {url, page.url}:  # they differ after a redirect
            self.cache.set(address, page.model_dump())
        return page

    async def _download(self, url: str) -> Page:
        s = self.settings
        async with httpx.AsyncClient(
            timeout=s.fetch_timeout_s,
            transport=self.transport,
            headers={"User-Agent": s.user_agent, "Accept-Language": "fr,en;q=0.8,ar;q=0.6"},
        ) as client:
            for _ in range(MAX_REDIRECTS + 1):
                parts = urlsplit(url)
                if parts.scheme not in ("http", "https") or not parts.hostname:
                    raise ToolError("Not a web address")
                if self.check_address and not await asyncio.to_thread(
                    resolves_to_public, parts.hostname
                ):
                    raise ToolError("The address is private or unknown")
                async with self._locks[parts.hostname]:  # one request at a time per site
                    await self._polite(client, url)
                    try:
                        status, headers, body = await self._get(client, url)
                    except httpx.HTTPError as exc:
                        raise ToolError(f"Download failed: {type(exc).__name__}") from exc
                    finally:
                        self._last[parts.hostname] = time.monotonic()
                if status in (301, 302, 303, 307, 308) and headers.get("location"):
                    url = urljoin(url, headers["location"])
                    continue
                if status != 200:
                    raise ToolError(f"HTTP {status}")
                kind = headers.get("content-type", "").lower()
                parse = parse_pdf if "pdf" in kind or body[:5] == b"%PDF-" else parse_html
                if parse is parse_html and not any(k in kind for k in ("html", "text", "xml")):
                    raise ToolError(f"Unsupported content type {kind[:40]}")
                try:
                    return await asyncio.to_thread(parse, body, url)
                except ToolError:
                    raise
                except Exception as exc:  # broken files from the web must not stop a run
                    raise ToolError(f"Unreadable page: {type(exc).__name__}") from exc
        raise ToolError("Too many redirects")

    async def _get(self, client: httpx.AsyncClient, url: str) -> tuple[int, httpx.Headers, bytes]:
        body = bytearray()
        async with client.stream("GET", url) as response:
            async for part in response.aiter_bytes():
                body += part
                if len(body) > self.settings.fetch_max_bytes:
                    raise ToolError("The page is too large")
            return response.status_code, response.headers, bytes(body)

    async def _polite(self, client: httpx.AsyncClient, url: str) -> None:
        """Refuse what robots.txt forbids, then wait for this site's turn."""
        parts = urlsplit(url)
        host = parts.hostname or ""
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            self._robots[origin] = await self._load_robots(client, origin)
        robots = self._robots[origin]
        agent = self.settings.user_agent.split("/")[0]
        if robots is None or not robots.can_fetch(agent, url):
            raise ToolError("robots.txt does not allow it")
        delay = max(self.settings.domain_delay_s, min(float(robots.crawl_delay(agent) or 0), 10.0))
        wait = self._last.get(host, -1e9) + delay - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)

    async def _load_robots(self, client: httpx.AsyncClient, origin: str) -> RobotFileParser | None:
        """No file means everything is allowed. None: the server failed, so stay away."""
        parser = RobotFileParser()
        try:
            response = await client.get(f"{origin}/robots.txt", follow_redirects=False)
        except httpx.HTTPError:
            return None
        if response.status_code >= 500:
            return None
        lines = response.text.splitlines() if response.status_code == 200 else []
        parser.parse(lines)
        return parser


# --- Passage selection: only the relevant parts of a page reach a prompt ---

_STOP = set(
    "the and for with from that this what which how are is of in on to a an les des une dans pour "
    "par sur est sont que qui quel quelle quels quelles et de du la le un en au aux avec".split()
)


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"\w{2,}", text.lower()) if w not in _STOP]


def relevant_passages(text: str, query: str, limit: int, size: int = 900) -> str:
    """The passages that share the most words with the query, in reading order."""
    passages: list[str] = []
    for line in (x.strip() for x in text.splitlines()):
        pieces = [line[i : i + size] for i in range(0, len(line), size)]
        for piece in pieces:
            if passages and len(passages[-1]) + len(piece) < size:
                passages[-1] += "\n" + piece
            else:
                passages.append(piece)
    wanted = set(_words(query))
    counts = [Counter(_words(p)) for p in passages]
    rarity = {w: 1 / (1 + sum(w in c for c in counts)) for w in wanted}

    def score(i: int) -> float:
        words = sum(min(counts[i][w], 3) * (0.2 + rarity[w]) for w in wanted)
        return words * (1.3 if re.search(r"\d{2}", passages[i]) else 1.0)

    scores = [score(i) for i in range(len(passages))]
    chosen: list[int] = []
    used = 0
    for i in sorted(range(len(passages)), key=lambda i: -scores[i]):
        if scores[i] <= 0 or used + len(passages[i]) > limit:
            continue
        chosen.append(i)
        used += len(passages[i])
    return "\n\n".join(passages[i] for i in sorted(chosen))
