"""Web search: Tavily when a key is set, otherwise (or when it fails) the free `ddgs` engines."""

import asyncio
import logging
from typing import Protocol

import httpx
from pydantic import BaseModel

from core.models import Tier
from settings import Settings
from tools.cache import DiskCache
from tools.sources import RANK, classify

logger = logging.getLogger(__name__)


class ToolError(RuntimeError):
    """A tool could not do what was asked. The message is shown in the trace."""


class SearchResult(BaseModel):
    url: str
    title: str
    snippet: str = ""
    tier: Tier = "other"


class Provider(Protocol):
    name: str

    async def search(self, query: str, limit: int) -> list[SearchResult]: ...


class Tavily:
    name = "tavily"

    def __init__(self, api_key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.transport = transport

    async def search(self, query: str, limit: int) -> list[SearchResult]:
        try:
            async with httpx.AsyncClient(timeout=20, transport=self.transport) as client:
                response = await client.post(
                    "https://api.tavily.com/search",
                    json={"query": query[:400], "max_results": limit},
                    headers=self.headers,
                )
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise ToolError(f"Tavily failed: {type(exc).__name__}") from exc
        return [
            SearchResult(url=r["url"], title=r.get("title") or "", snippet=r.get("content") or "")
            for r in response.json().get("results", [])
        ]


class DuckDuckGo:
    """`ddgs`: when DuckDuckGo refuses, other public engines answer. An empty reply is often a
    refusal in disguise, so it is confirmed by a second and a third engine."""

    name = "ddgs"
    backends = ("auto", "yahoo", "brave")

    async def search(self, query: str, limit: int) -> list[SearchResult]:
        def run(backend: str) -> list[dict[str, str]]:
            from ddgs import DDGS

            return DDGS(timeout=12).text(query, max_results=limit, backend=backend)

        rows: list[dict[str, str]] = []
        failure = ""
        for backend in self.backends:
            try:
                rows = await asyncio.wait_for(asyncio.to_thread(run, backend), 30)
            except Exception as exc:  # the library raises many undocumented types
                failure = "" if "No results" in str(exc) else type(exc).__name__
            if rows:
                break
        if failure and not rows:
            raise ToolError(f"DuckDuckGo search failed: {failure}")
        return [
            SearchResult(url=r["href"], title=r.get("title", ""), snippet=r.get("body", ""))
            for r in rows
            if r.get("href")
        ]


class Searcher:
    def __init__(self, settings: Settings, providers: list[Provider] | None = None) -> None:
        self.settings = settings
        self.cache = DiskCache(settings.cache_dir / "search")
        if providers is None:
            providers = [DuckDuckGo()]
            if settings.tavily_api_key:
                providers.insert(0, Tavily(settings.tavily_api_key.get_secret_value()))
        self.providers = providers

    def cached(self, query: str) -> bool:
        return self.cache.get(self._key(query)) is not None

    def _key(self, query: str) -> str:
        return f"{self.settings.search_results}|{' '.join(query.lower().split())}"

    async def search(self, query: str) -> list[SearchResult]:
        """Results with official sources first, then media. Raises if every provider failed."""
        saved = self.cache.get(self._key(query))
        if saved is not None:
            return [SearchResult(**r) for r in saved]
        errors = []
        for provider in self.providers:
            try:
                results = await provider.search(query, self.settings.search_results)
            except ToolError as exc:
                logger.warning("%s", exc)
                errors.append(str(exc))
                continue
            if results:
                for result in results:
                    result.tier = classify(result.url)
                results.sort(key=lambda r: RANK[r.tier])
                self.cache.set(self._key(query), [r.model_dump() for r in results])
                return results
        if errors:
            raise ToolError("; ".join(errors))
        return []  # not cached: the engines may answer later
