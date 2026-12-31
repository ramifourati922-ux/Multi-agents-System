"""Baseline: one ReAct agent with the same tools, models and limits, and no team."""

import asyncio
from typing import Any

from pydantic import BaseModel, Field

from agents.state import LANGUAGE_NAMES, Context
from core.budget import BudgetExceeded
from core.llm import LLMError, Message, ToolCall
from core.models import SECTION_ORDER, Draft, Language, Section, SectionKey, Sentence
from core.prompts import load_prompt
from tools.fetch import Page, relevant_passages
from tools.guard import strip_injections, wrap_untrusted
from tools.sandbox import SandboxError, run_python
from tools.search import ToolError

MAX_TURNS = 25
HISTORY_CHARS = 30_000  # what fits in one request on the free tier
PAGES_CHARS = 30_000
MAX_REMINDERS = 2
REMINDER = (
    "You have not read any page yet, so the report would have no evidence. Open the most "
    "trustworthy results with read_page first."
)


def _tool(name: str, description: str, **parameters: str) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {k: {"type": "string", "description": v}
                               for k, v in parameters.items()},
                "required": list(parameters),
            },
        },
    }  # fmt: skip


TOOLS = [
    _tool("search_web", "Search the web. Returns titles, URLs and snippets.", query="3 to 8 words"),
    _tool("read_page", "Read the parts of a page that answer a question.",
          url="Address from a search result", question="What you want to know"),
    _tool("run_python", "Run Python (math, statistics, numpy). Assign `result`.", code="The code"),
]  # fmt: skip


class SectionOut(BaseModel):
    key: SectionKey
    paragraphs: list[list[Sentence]] = Field(default_factory=list)


class ReportOut(BaseModel):
    sections: list[SectionOut]


class SingleAgentResult(BaseModel):
    draft: Draft
    pages: dict[str, dict[str, str]]  # page ID -> url and the text the agent saw
    turns: int
    stopped: str = ""


class SingleAgent:
    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.pages: dict[str, dict[str, str]] = {}
        self.sources: dict[str, Page] = {}

    def page_id(self, url: str, question: str) -> str:
        return f"P{len(self.pages) + 1}"

    async def use(self, call: ToolCall) -> str:
        ctx, arguments = self.ctx, {k: str(v) for k, v in call.arguments.items()}
        try:
            if call.name == "search_web":
                query = arguments["query"]
                if not ctx.searcher.cached(query) and not ctx.budget.take_search():
                    return "Error: search limit reached"
                found = await ctx.searcher.search(query)
                rows = [f"{r.title} | {r.url} | {r.tier} | {r.snippet[:200]}" for r in found]
                return wrap_untrusted(strip_injections("\n".join(rows))[0] or "No results")
            if call.name == "read_page":
                page = await ctx.fetcher.fetch(arguments["url"])
                ctx.budget.counters.pages += 1
                text, removed = strip_injections(page.text)
                ctx.budget.counters.blocked_injections += len(removed)
                text = relevant_passages(text, arguments["question"], ctx.settings.page_chars)
                if not text:
                    return "Nothing on this page answers the question"
                page_id = self.page_id(arguments["url"], arguments["question"])
                self.sources[page_id] = page
                about = f"{page.title} ({page.publisher}, {page.date or 'undated'})"
                self.pages[page_id] = {"url": page.url, "text": f"{about}\n{text}"}
                return f"Page {page_id}: " + wrap_untrusted(f"{about}\n{text}")
            if call.name == "run_python":
                run = await asyncio.to_thread(run_python, arguments["code"], strict_constants=False)
                return f"result = {run.result}"
            return f"Error: unknown tool {call.name}"
        except KeyError as exc:
            return f"Error: missing argument {exc}"
        except (ToolError, SandboxError) as exc:
            return f"Error: {exc}"

    async def run(self, topic: str, language: Language) -> SingleAgentResult:
        ctx, name = self.ctx, LANGUAGE_NAMES[language]
        messages: list[Message] = [
            *load_prompt("single_agent").messages(
                language=name, topic=topic, today=ctx.today.isoformat()
            )
        ]
        turns, stopped, reminders = 0, "", 0
        try:
            while turns < MAX_TURNS and not (stopped := ctx.budget.reached(0.8)):
                turns += 1
                text, calls = await ctx.llm.with_tools(shorten(messages), TOOLS)
                if not calls and not self.pages and reminders < MAX_REMINDERS:
                    # Seen live: ten searches, then a report from memory that cites nothing.
                    reminders += 1
                    messages += [{"role": "assistant", "content": text or "DONE"},
                                 {"role": "user", "content": REMINDER}]  # fmt: skip
                    continue
                if not calls:
                    break
                messages.append({"role": "assistant", "content": text, "tool_calls": [
                    {"id": c.id, "type": "function", "function": {
                        "name": c.name, "arguments": c.model_dump_json(include={"arguments"})[13:-1]
                    }} for c in calls]})  # fmt: skip
                for call in calls:
                    reply = await self.use(call)
                    messages.append({"role": "tool", "tool_call_id": call.id, "name": call.name,
                                     "content": reply})  # fmt: skip
                    ctx.emit("single", "tool", f"{call.name}: {str(call.arguments)[:120]}", {})
        except (LLMError, BudgetExceeded) as exc:
            stopped = str(exc)
        return SingleAgentResult(
            draft=await self._report(topic, name), pages=self.pages, turns=turns, stopped=stopped
        )

    async def _report(self, topic: str, language: str) -> Draft:
        if not self.pages:
            return Draft()
        share = PAGES_CHARS // len(self.pages)
        listing = "\n\n".join(f"{i}: {p['url']}\n{p['text'][:share]}"
                              for i, p in self.pages.items())  # fmt: skip
        prompt = load_prompt("single_agent_report").messages(
            language=language, sections=", ".join(SECTION_ORDER), topic=topic,
            pages=wrap_untrusted(listing),
        )  # fmt: skip
        raw = await self.ctx.llm.structured(prompt, ReportOut)
        for section in raw.sections:
            for sentence in (s for p in section.paragraphs for s in p):
                sentence.refs = [r for r in sentence.refs if r in self.pages]
        return Draft(sections=[Section(key=s.key, paragraphs=s.paragraphs) for s in raw.sections])


def shorten(messages: list[Message]) -> list[Message]:
    """Cut the oldest tool results first, so that the history fits in one request."""
    result = [dict(m) for m in messages]
    excess = sum(len(str(m.get("content") or "")) for m in result) - HISTORY_CHARS
    for message in result:
        if excess <= 0:
            break
        content = message.get("content") or ""
        if message["role"] == "tool" and len(content) > 600:
            message["content"] = content[:500] + "\n[shortened]"
            excess -= len(content) - len(message["content"])
    return result
