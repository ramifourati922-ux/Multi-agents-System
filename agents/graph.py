"""The LangGraph graph. A supervisor written in plain code decides who works next."""

import inspect
from collections.abc import Awaitable, Callable
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send, interrupt

import core.models
from agents import analyst, critic, planner, researcher, writer
from agents.state import WORLD_BANK_ID, Context, ResearchTask, State
from core.budget import Budget, BudgetExceeded
from core.llm import LLMError
from core.models import Analysis, Plan, Question
from core.throttle import with_deadline
from export.files import export_report

Agent = Callable[[Any, Context, dict[str, Any]], Awaitable[str]]

# Classes that a checkpoint may contain. Anything else is refused when a run is loaded.
CHECKPOINT_TYPES = [
    ("core.models", name)
    for name, item in vars(core.models).items()
    if inspect.isclass(item) and item.__module__ == "core.models"
]


def pending_questions(state: State) -> list[Question]:
    plan = state["plan"]
    questions = [*plan.questions, *state.get("followups", [])]
    if plan.indicators and plan.country_iso3:
        world_bank = Question(
            id=WORLD_BANK_ID, text="World Bank indicators", section="context", queries=["-"]
        )
        questions.insert(0, world_bank)
    done = set(state.get("researched", []))
    return [q for q in questions if q.id not in done]


def decide(state: State, budget: Budget) -> tuple[str, dict[str, Any]]:
    """The next agent, and what to record when a limit makes a step impossible.

    Each phase may only use a share of the limits, so the report can always be written.
    """
    update: dict[str, Any] = {}

    def stopped(share: float) -> bool:
        reason = budget.reached(share)
        if reason:
            update["stop_reason"] = reason
        return bool(reason)

    if pending := pending_questions(state):
        if not stopped(0.85 if "draft" in state else 0.6):
            return "researcher", update
        update["researched"] = [q.id for q in pending]
        update["missing"] = [q.text for q in pending]
    if "analysis" not in state or state.get("analysis_stale"):
        if state.get("notes") and not stopped(0.85 if "draft" in state else 0.75):
            return "analyst", update
        update["analysis"] = state.get("analysis") or Analysis()
        update["analysis_stale"] = False
    if "draft" not in state:
        return "writer", update
    status = state.get("draft_status")
    if status == "to_fix" and not stopped(0.9):
        return "writer", update
    if status == "fresh" and state.get("notes") and not stopped(0.95):
        return "critic", update
    return "finalize", update


def build_graph(ctx: Context, checkpointer: BaseCheckpointSaver[Any] | None = None) -> Any:
    def node(name: str, agent: Agent) -> Any:
        """Run an agent within its time limit, and keep its partial work when it is stopped."""

        async def run(state: Any) -> dict[str, Any]:
            ctx.budget.counters.steps += 1
            ctx.emit(name, "start", "", {})
            out: dict[str, Any] = {}
            try:
                summary = await with_deadline(agent(state, ctx, out), ctx.settings.node_timeout_s)
            except (TimeoutError, LLMError, BudgetExceeded) as exc:
                if not out:  # nothing to continue with, for example no plan
                    raise
                reason = "time limit of the step" if isinstance(exc, TimeoutError) else str(exc)
                summary = f"stopped early: {reason}"
                out["missing"] = [*out.get("missing", []), f"{name}: {reason}"]
            ctx.emit(name, "end", summary, ctx.budget.snapshot().model_dump())
            return {**out, "counters": ctx.budget.snapshot()}

        return run

    async def approval(state: State) -> dict[str, Any]:
        """Pause until the user approves the plan, possibly edited."""
        answer = interrupt({"plan": state["plan"].model_dump()})
        plan = planner.tidy_plan(Plan.model_validate(answer), ctx.settings.max_questions)
        ctx.emit("approval", "end", f"Plan approved with {len(plan.questions)} questions", {})
        return {"plan": plan}

    async def supervisor(state: State) -> dict[str, Any]:
        choice, update = decide(state, ctx.budget)
        reason = f" ({update['stop_reason']})" if update.get("stop_reason") else ""
        ctx.emit("supervisor", "decision", f"Next: {choice}{reason}", {})
        return {**update, "next": choice}

    def route(state: State) -> str | list[Send]:
        if state["next"] != "researcher":
            return state["next"]
        plan = state["plan"]
        return [
            Send(
                "researcher",
                ResearchTask(
                    question=question,
                    topic=state["topic"],
                    language=state["language"],
                    country=plan.country_iso3,
                    indicators=plan.indicators,
                ),
            )
            for question in pending_questions(state)
        ]

    async def finalize(state: State) -> dict[str, Any]:
        """Remove what is still rejected, then write the files."""
        draft, analysis, removed = critic.prune(
            state["draft"], state["analysis"], state.get("verdicts", {})
        )
        final: State = {**state, "draft": draft, "analysis": analysis, "removed": removed}
        final["counters"] = ctx.budget.snapshot()
        files = export_report(final, ctx)
        ctx.emit("finalize", "end", f"Report ready, {len(removed)} rejected claims removed", {
            "removed": removed})  # fmt: skip
        return {"draft": draft, "analysis": analysis, "removed": removed, "files": files,
                "counters": ctx.budget.snapshot()}  # fmt: skip

    graph = StateGraph(State)
    graph.add_node("planner", node("planner", planner.plan))
    graph.add_node("approval", approval)
    graph.add_node("supervisor", supervisor)
    graph.add_node("researcher", node("researcher", researcher.research))
    graph.add_node("analyst", node("analyst", analyst.analyze))
    graph.add_node("writer", node("writer", writer.write))
    graph.add_node("critic", node("critic", critic.review))
    graph.add_node("finalize", finalize)
    graph.add_edge(START, "planner")
    graph.add_edge("planner", "approval")
    graph.add_edge("approval", "supervisor")
    workers = ["researcher", "analyst", "writer", "critic"]
    graph.add_conditional_edges("supervisor", route, [*workers, "finalize"])
    for worker in workers:
        graph.add_edge(worker, "supervisor")
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=checkpointer)
