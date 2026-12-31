"""python -m crew.main "E-commerce in Tunisia" --lang en, from the root, with crew/.venv"""

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

# Before CrewAI is imported: it reports usage to its makers unless told otherwise.
os.environ["OTEL_SDK_DISABLED"] = "true"
os.environ["CREWAI_TRACING_ENABLED"] = "false"
os.environ["CREWAI_DISABLE_VERSION_CHECK"] = "true"

from agents.state import Context
from core.budget import Budget
from core.llm import LiteLLMClient
from crew.pipeline import run
from settings import get_settings
from tools.fetch import Fetcher
from tools.search import Searcher
from tools.worldbank import WorldBank


async def main_async(args: argparse.Namespace) -> None:
    settings = get_settings()
    budget = Budget(settings)

    def show(node: str, kind: str, message: str, data: dict[str, Any]) -> None:
        print(f"{budget.snapshot().elapsed_s:6.0f}s {node:<11} {kind:<9} {message}", flush=True)

    ctx = Context(
        settings=settings, llm=LiteLLMClient(settings, budget, args.id), budget=budget,
        searcher=Searcher(settings), fetcher=Fetcher(settings), worldbank=WorldBank(settings),
        emit=show,
    )  # fmt: skip
    result = await run(ctx, args.topic, args.lang)
    counters = budget.snapshot()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    data = {"result": result.model_dump(), "counters": counters.model_dump()}
    args.out.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    print(f"CrewAI: {len(result.draft.sentences())} sentences, {counters.requests} requests, "
          f"{counters.tokens} tokens, {counters.elapsed_s:.0f} s\n{args.out}")  # fmt: skip


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    parser = argparse.ArgumentParser(description="The pipeline with CrewAI")
    parser.add_argument("topic")
    parser.add_argument("--lang", choices=["fr", "en", "ar"], default="en")
    parser.add_argument("--id", default=f"crewai-{int(time.time())}")
    parser.add_argument("--out", type=Path, default=Path("data/crew/result.json"))
    asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    main()
