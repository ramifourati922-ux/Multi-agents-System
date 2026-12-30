"""Optional: passages from documents uploaded to the Agentic RAG project, through its API."""

import json

import httpx

from settings import Settings
from tools.fetch import Page
from tools.search import ToolError


class RagDocuments:
    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.url = settings.rag_api_url.rstrip("/")
        key = settings.rag_api_key
        self.headers = {"X-API-Key": key.get_secret_value()} if key else {}
        self.transport = transport

    async def search(self, question: str) -> list[Page]:
        """Ask the API and keep the passages it cites, not its answer."""
        final: dict[str, list[dict[str, str]]] = {}
        event = ""
        try:
            async with (
                httpx.AsyncClient(timeout=180, transport=self.transport) as client,
                client.stream(
                    "POST", f"{self.url}/chat", json={"message": question}, headers=self.headers
                ) as response,
            ):
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: ") and event == "final":
                        final = json.loads(line[6:])
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            raise ToolError(f"Document search failed: {type(exc).__name__}") from exc
        return [
            Page(
                url=c.get("url") or f"document:{c['source']}#page={c.get('page') or 1}",
                title=c.get("title") or c["source"],
                publisher="Uploaded document",
                text=c["context"],
            )
            for c in final.get("citations", [])
        ]
