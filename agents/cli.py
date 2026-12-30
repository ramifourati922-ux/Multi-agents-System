"""Command line: python -m agents.cli "e-commerce in Tunisia" --lang en [--yes]"""

import argparse
import asyncio
import json
import logging
import sys
from typing import Any

from agents.runner import Runner, default_context
from agents.state import Context
from core.budget import Budget
from core.models import Plan
from core.store import Run
from settings import Settings, get_settings


def printing_context(settings: Settings, run: Run, budget: Budget) -> Context:
    def show(node: str, kind: str, message: str, data: dict[str, Any]) -> None:
        if message:
            clock = budget.snapshot().elapsed_s
            print(f"{clock:6.0f}s {node:<11} {kind:<9} {message}", flush=True)

    ctx = default_context(settings, run, budget)
    ctx.emit = show
    return ctx


async def main_async(args: argparse.Namespace) -> int:
    runner = Runner(get_settings(), printing_context)
    if args.resume:
        run = await runner.resume(args.resume)
    else:
        if not args.topic:
            print("Give a topic, or --resume RUN_ID")
            return 1
        run = await runner.start(args.topic, args.lang)
    if run.status == "awaiting_approval":
        plan: Plan = (await runner.state(run.id))["plan"]
        print(json.dumps(plan.model_dump(), ensure_ascii=False, indent=2))
        print(f"Run {run.id}")
        if not args.yes and input("Approve this plan? [y/N] ").strip().lower() != "y":
            print(f"Paused. Continue with: python -m agents.cli --resume {run.id}")
            return 0
        run = await runner.approve(run.id, plan)
    c = run.counters
    print(
        f"{run.status} {run.message}\nRun {run.id}: {c.requests} requests, {c.prompt_tokens} + "
        f"{c.completion_tokens} tokens, {c.searches} searches, {c.pages} pages, "
        f"{c.elapsed_s:.0f} s\nFiles: {runner.output_dir(run.id)}"
    )
    return 0 if run.status == "done" else 2


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    parser = argparse.ArgumentParser(description="Research a market")
    parser.add_argument("topic", nargs="?")
    parser.add_argument("--lang", choices=["fr", "en", "ar"], default="en")
    parser.add_argument("--yes", action="store_true", help="Approve the plan without asking")
    parser.add_argument("--resume", metavar="RUN_ID")
    return asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
