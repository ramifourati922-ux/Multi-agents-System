"""Score a draft: citation precision and coverage, hallucinations, sections, expected facts."""

import hashlib
import random
import re

from pydantic import BaseModel, Field

from core.llm import LLMClient
from core.models import Draft, SectionKey, Sentence, Verdict
from core.prompts import load_prompt
from core.throttle import in_parallel

MAX_JUDGED = 40  # cited claims judged per report, drawn at random with a fixed seed
BATCH = 5
EVIDENCE_CHARS = 7000  # source text per claim, the same for every version


class Topic(BaseModel):
    id: str
    topic: str
    language: str
    sections: list[SectionKey]
    facts: list[str]


class Claim(BaseModel):
    """A cited sentence with the source text the judge reads."""

    text: str
    evidence: str
    urls: list[str]


class Verdicts(BaseModel):
    class Item(BaseModel):
        n: int
        verdict: Verdict
        reason: str = ""

    items: list[Item] = Field(default_factory=list)


class Factual(BaseModel):
    class Item(BaseModel):
        n: int
        factual: bool

    items: list[Item] = Field(default_factory=list)


class Found(BaseModel):
    class Item(BaseModel):
        n: int
        found: bool

    items: list[Item] = Field(default_factory=list)


class Score(BaseModel):
    sentences: int
    cited: int
    uncited_factual: int
    judged: int
    supported: int
    partial: int
    unsupported: int  # includes contradicted
    precision: float | None
    coverage: float | None
    hallucinations: float  # estimated for the whole report
    section_coverage: float
    fact_coverage: float
    verdicts: list[dict[str, str]]


def window(page: str, quote: str, size: int = 700) -> str:
    """The quote in its context, so that the judge does not depend on our own note."""
    # PDF text has line breaks and double spaces inside sentences.
    words = [re.escape(w) for w in quote[:60].split()]
    found = re.search(r"\s+".join(words), page, re.IGNORECASE) if words else None
    if not found:
        return quote
    return page[max(0, found.start() - size) : found.start() + len(quote) + size]


def passages(page: str, quotes: list[str], limit: int) -> str:
    """The whole page when it fits, as for the single agent, else the text around each quote."""
    if page and len(page) <= limit:
        return page
    share = limit // len(quotes)
    found = [window(page, q, max(0, share - len(q)) // 2) for q in quotes]
    return "\n[...]\n".join(dict.fromkeys(found))


def claim_text(sentence: Sentence) -> str:
    """Advice may cite the facts behind it. The advice itself is not on any page."""
    if sentence.kind == "fact":
        return sentence.text
    return f"{sentence.text} (This is the author's advice: judge only the facts it states.)"


async def judge_claims(claims: list[Claim], llm: LLMClient) -> list[tuple[Claim, Verdict, str]]:
    """A claim the judge skips is asked once more, then left out of the count."""
    results: dict[int, tuple[Verdict, str]] = {}
    for _ in range(2):
        todo = [i for i in range(len(claims)) if i not in results]

        async def ask(batch: list[int]) -> None:
            items = "\n\n".join(
                f"{n}. Claim: {claims[i].text}\nSource text:\n{claims[i].evidence[:EVIDENCE_CHARS]}"
                for n, i in enumerate(batch, 1)
            )
            reply = await llm.structured(
                load_prompt("judge_claims").messages(items=items), Verdicts
            )
            for item in reply.items:
                if 1 <= item.n <= len(batch):
                    results[batch[item.n - 1]] = (item.verdict, item.reason)

        await in_parallel((ask(todo[i : i + BATCH]) for i in range(0, len(todo), BATCH)), 3)
    return [(claims[i], *results[i]) for i in sorted(results)]


async def count_factual(sentences: list[Sentence], llm: LLMClient) -> int:
    total = 0
    for start in range(0, len(sentences), 25):
        batch = sentences[start : start + 25]
        items = "\n".join(f"{n}. {s.text}" for n, s in enumerate(batch, 1))
        reply = await llm.structured(
            load_prompt("judge_uncited").messages(items=items), Factual, fast=True, think=False
        )
        total += len({i.n for i in reply.items if i.factual and 1 <= i.n <= len(batch)})
    return total


async def score_draft(topic: Topic, draft: Draft, claims: list[Claim], llm: LLMClient) -> Score:
    """`claims` holds one entry per cited sentence of the draft."""
    sentences = [s for _, s in draft.sentences()]
    uncited = [s for s in sentences if not s.refs]
    seed = int(hashlib.sha256(topic.id.encode()).hexdigest()[:8], 16)
    chosen = claims
    if len(claims) > MAX_JUDGED:
        chosen = random.Random(seed).sample(claims, MAX_JUDGED)
    judged = await judge_claims(chosen, llm)
    verdicts = [v for _, v, _ in judged]
    factual = await count_factual(uncited, llm)

    filled = {
        s.key for s in draft.sections if any(x.refs for p in s.paragraphs for x in p)
    }  # a section that only says "no data" does not count
    found = 0
    text = " ".join(s.text for s in sentences)[:28_000]
    if text and topic.facts:
        facts = "\n".join(f"{n}. {f}" for n, f in enumerate(topic.facts, 1))
        reply = await llm.structured(
            load_prompt("judge_facts").messages(facts=facts, report=text), Found
        )
        found = len({i.n for i in reply.items if i.found and 1 <= i.n <= len(topic.facts)})

    supported, partial = verdicts.count("supported"), verdicts.count("partial")
    wrong = len(verdicts) - supported - partial
    cited = len(claims)
    share_wrong = wrong / len(verdicts) if verdicts else 0.0
    return Score(
        sentences=len(sentences),
        cited=cited,
        uncited_factual=factual,
        judged=len(verdicts),
        supported=supported,
        partial=partial,
        unsupported=wrong,
        precision=supported / len(verdicts) if verdicts else None,
        coverage=cited / (cited + factual) if cited + factual else None,
        hallucinations=share_wrong * cited + factual,
        section_coverage=len(filled & set(topic.sections)) / len(topic.sections),
        fact_coverage=found / len(topic.facts) if topic.facts else 0.0,
        verdicts=[
            {"claim": c.text, "verdict": v, "reason": r, "evidence": c.evidence[:3000],
             "url": " ".join(c.urls)}
            for c, v, r in judged
        ],
    )  # fmt: skip
