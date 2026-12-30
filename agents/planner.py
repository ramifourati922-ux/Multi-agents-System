"""Planner: turns a topic into questions, an outline and a list of data to find."""

from typing import Any

from agents.state import LANGUAGE_NAMES, Context, State
from core.models import SECTION_ORDER, SYNTHESIS_SECTIONS, Plan
from core.prompts import load_prompt
from tools.worldbank import INDICATORS


def tidy_plan(plan: Plan, max_questions: int) -> Plan:
    """Make a plan safe to run, whether it comes from the model or from the user's edits."""
    usable = [
        q
        for q in plan.questions
        if q.section not in SYNTHESIS_SECTIONS
        and q.text.strip()
        and any(x.strip() for x in q.queries)
    ]
    questions = [
        q.model_copy(update={"id": f"Q{i}", "queries": [x for x in q.queries if x.strip()][:3]})
        for i, q in enumerate(usable[:max_questions], 1)
    ]
    if not questions:
        raise ValueError("The plan has no question to research")
    country = (plan.country_iso3 or "").strip().upper()
    return plan.model_copy(
        update={
            "questions": questions,
            "sections": [s for s in SECTION_ORDER if s in plan.sections] or list(SECTION_ORDER),
            "indicators": [i for i in dict.fromkeys(plan.indicators) if i in INDICATORS][:8],
            "country_iso3": country if len(country) == 3 and country.isalpha() else None,
        }
    )


async def plan(state: State, ctx: Context, out: dict[str, Any]) -> str:
    messages = load_prompt("planner").messages(
        max_questions=ctx.settings.max_questions,
        indicators=", ".join(INDICATORS),
        language=LANGUAGE_NAMES[state["language"]],
        today=ctx.today.isoformat(),
        topic=state["topic"],
    )
    draft = await ctx.llm.structured(messages, Plan)
    draft.sections = list(SECTION_ORDER)  # only the user removes sections
    out["plan"] = tidy_plan(draft, ctx.settings.max_questions)
    return f"{len(out['plan'].questions)} questions planned"
