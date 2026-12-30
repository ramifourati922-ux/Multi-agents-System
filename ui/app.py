"""Streamlit UI. Start with: uv run streamlit run ui/app.py"""

import sys
from datetime import datetime
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # Streamlit only adds ui/

import streamlit as st

from core.models import SECTION_ORDER, SYNTHESIS_SECTIONS, Language, Plan, Question, SectionKey
from core.store import Event, Run
from core.throttle import QuotaError
from export.document import Block, Document, ImageBlock, build_document
from export.labels import LABELS
from export.markdown import to_markdown
from settings import get_settings
from tools.worldbank import INDICATORS
from ui.worker import Worker

LANGUAGES: dict[Language, str] = {"fr": "Français", "en": "English", "ar": "العربية"}
STATUS = {
    "planning": "Planning",
    "awaiting_approval": "Waiting for your approval",
    "running": "Running",
    "paused": "Paused",
    "done": "Done",
    "failed": "Failed",
}
AGENTS = {
    "planner": ":material/list_alt:",
    "approval": ":material/how_to_reg:",
    "supervisor": ":material/account_tree:",
    "researcher": ":material/travel_explore:",
    "analyst": ":material/calculate:",
    "writer": ":material/edit_note:",
    "critic": ":material/fact_check:",
    "finalize": ":material/picture_as_pdf:",
}
VERDICTS = {
    "supported": ":green[supported]",
    "partial": ":orange[partial]",
    "unsupported": ":red[unsupported]",
    "contradicted": ":red[contradicted]",
}


@st.cache_resource
def get_worker() -> Worker:
    return Worker(get_settings())


def escape(text: str) -> str:
    """Page titles and claims come from the web: show them as plain text."""
    for mark in "\\`*_[]<>$#:":
        text = text.replace(mark, "\\" + mark)
    return text


def duration(seconds: float) -> str:
    return f"{seconds // 60:.0f} min {seconds % 60:02.0f} s"


def open_run(run_id: str) -> None:
    st.query_params["run"] = run_id


# --- Pages ---


def new_study(worker: Worker) -> None:
    st.title("Market research")
    st.write(
        "Agents plan the study, search the web, check every claim against its source and write a "
        "report. Nothing is searched before you approve the plan."
    )
    with st.form("new"):
        topic = st.text_input("Market to study", placeholder="Food delivery in Sfax")
        language = st.segmented_control(
            "Report language", list(LANGUAGES), default="fr", format_func=LANGUAGES.__getitem__
        )
        if st.form_submit_button("Propose a plan", type="primary"):
            if not topic.strip():
                st.error("Enter a market to study.")
            else:
                open_run(worker.start(topic, language or "fr"))
                st.rerun()


def history(worker: Worker) -> None:
    st.title("Run history")
    runs = worker.runner.store.all()
    if not runs:
        st.info("No study yet. Start one from the “New study” page.")
        return
    rows = [
        {
            "Topic": r.topic,
            "Language": LANGUAGES[r.language],
            "Status": STATUS[r.status],
            "Started": datetime.fromtimestamp(r.created),
            "Duration": duration(r.counters.elapsed_s),
            "Requests": r.counters.requests,
            "Tokens": r.counters.tokens,
            "Searches": r.counters.searches,
            "Pages": r.counters.pages,
            "Cost (USD)": r.counters.cost_usd,
        }
        for r in runs
    ]
    chosen = st.dataframe(
        rows, hide_index=True, on_select="rerun", selection_mode="single-row",
        column_config={"Cost (USD)": st.column_config.NumberColumn(format="%.4f")},
    )  # fmt: skip
    st.caption("Select a row to open the study. The free tier costs nothing.")
    if chosen.selection.rows:
        open_run(runs[chosen.selection.rows[0]].id)
        st.rerun()


def study(worker: Worker, run: Run) -> None:
    st.title(run.topic)
    busy = worker.busy(run.id)
    if run.status == "awaiting_approval" and not busy:
        plan_editor(worker, run)
        return
    if run.status == "done" and not busy:
        report_tab, work_tab = st.tabs(["Report", "How it was made"])
        with report_tab:
            report(worker, run)
        with work_tab:
            totals(run)
            timeline(worker.runner.store.events(run.id))
        return
    if not busy:
        if run.status in ("paused", "failed"):
            show = st.warning if run.status == "paused" else st.error
            show(f"{STATUS[run.status]}: {run.message}")
        else:
            st.warning("This study was interrupted. Its progress is saved.")
        if st.button("Resume", type="primary"):
            worker.resume(run.id)
            st.rerun()
        timeline(worker.runner.store.events(run.id))
        return
    if st.button("Pause"):
        worker.stop(run.id)
    live(worker, run.id)


def plan_editor(worker: Worker, run: Run) -> None:
    plan = worker.state(run.id)["plan"]
    st.subheader("Proposed plan")
    st.write("Edit anything, add or delete rows, then approve.")
    title = st.text_input("Title", plan.title)
    scope = st.text_area("Scope", plan.scope, height=80)
    keys = [k for k in SECTION_ORDER if k not in SYNTHESIS_SECTIONS]
    edited = st.data_editor(
        [
            {"Question": q.text, "Section": q.section, "Searches": " | ".join(q.queries)}
            for q in plan.questions
        ],
        num_rows="dynamic",
        key=f"plan-{run.id}",
        column_config={
            "Question": st.column_config.TextColumn(width="large", required=True),
            "Section": st.column_config.SelectboxColumn(options=keys, required=True),
            "Searches": st.column_config.TextColumn(
                width="large", required=True, help="Up to 3 searches, separated by |"
            ),
        },
    )
    labels = LABELS[run.language]
    sections = st.multiselect(
        "Report sections", SECTION_ORDER, plan.sections, format_func=labels.__getitem__
    )
    left, right = st.columns([1, 3])
    country = left.text_input("Country code", plan.country_iso3 or "", help="Three letters: TUN")
    indicators = right.multiselect(
        "World Bank data", list(INDICATORS), plan.indicators,
        format_func=lambda k: INDICATORS[k][1],
    )  # fmt: skip
    if plan.data_needed:
        st.caption("Data to look for: " + escape("; ".join(plan.data_needed)))
    if st.button("Approve and start", type="primary"):
        questions = [
            Question(
                text=row["Question"],
                section=cast(SectionKey, row["Section"]),
                queries=[x.strip() for x in row["Searches"].split("|") if x.strip()][:3],
            )
            for row in edited
            if row.get("Question") and row.get("Section") and (row.get("Searches") or "").strip()
        ]
        if not questions or not sections:
            st.error("Keep at least one complete question and one section.")
            return
        approved = Plan(
            title=title, scope=scope, country_iso3=country or None, questions=questions,
            sections=sections, data_needed=plan.data_needed, indicators=indicators,
        )  # fmt: skip
        worker.approve(run.id, approved)
        st.rerun()


@st.fragment(run_every=2)
def live(worker: Worker, run_id: str) -> None:
    run = worker.runner.store.get(run_id)
    if run is None or not worker.busy(run_id):
        st.rerun()  # finished, paused, or waiting for the approval
        return
    events = worker.runner.store.events(run_id)
    working = [e.node for e in events if e.kind == "start"]
    ended = [e.node for e in events if e.kind == "end"]
    current = sorted({n for n in working if working.count(n) > ended.count(n)})
    names = ", ".join(n.capitalize() for n in current) or "Supervisor"
    st.info(f"Working now: {names}. The free quota makes a study take a while.")
    timeline(events)


def totals(run: Run) -> None:
    c = run.counters
    items: dict[str, str | int] = {
        "Duration": duration(c.elapsed_s), "Requests": c.requests, "Tokens": f"{c.tokens:,}",
        "Searches": c.searches, "Pages": c.pages, "Cost": f"${c.cost_usd:.3f}",
    }  # fmt: skip
    for column, (name, value) in zip(st.columns(len(items)), items.items(), strict=True):
        column.metric(name, value)


def timeline(events: list[Event]) -> None:
    """Newest first, so the current step stays in view."""
    for event in reversed(events):
        if not event.message:
            continue
        clock = datetime.fromtimestamp(event.at).strftime("%H:%M:%S")
        icon = AGENTS.get(event.node, ":material/circle:")
        st.markdown(f"{icon} `{clock}` **{event.node}** {escape(event.message)}")
        if event.kind == "verdicts":
            with st.expander("Verdicts"):
                for item in event.data["verdicts"]:
                    verdict = VERDICTS.get(item["verdict"], item["verdict"])
                    st.markdown(f"- {verdict} {escape(item['claim'])}")
        elif event.kind == "source" and event.data["url"].startswith("http"):
            st.link_button(event.data["title"][:90] or "Open the page", event.data["url"],
                           type="tertiary")  # fmt: skip
        elif event.kind == "calculation":
            with st.expander("Code"):
                st.code(event.data["code"], language="python")
        elif event.data.get("removed"):
            with st.expander("Removed"):
                for text in event.data["removed"]:
                    st.markdown(f"- {escape(text)}")


def report(worker: Worker, run: Run) -> None:
    state = worker.state(run.id)
    files = state.get("files", {})
    for column, (kind, name) in zip(
        st.columns(3), (("pdf", "PDF"), ("docx", "Word"), ("md", "Markdown")), strict=True
    ):
        path = Path(files.get(kind, ""))
        if path.is_file():
            column.download_button(f"Download {name}", path.read_bytes(), path.name)
    made = datetime.fromtimestamp(run.updated).date()
    document = build_document(state, get_settings(), made)
    if run.language == "ar":
        st.html("<style>.stMarkdown {direction: rtl; text-align: right}</style>")
    # Images are local files, which Markdown cannot show: they are drawn between the texts.
    pending: list[Block] = []
    for block in document.blocks:
        if isinstance(block, ImageBlock):
            show_blocks(document, pending)
            pending = []
            if Path(block.path).is_file():
                st.image(block.path, caption=block.title)
        else:
            pending.append(block)
    show_blocks(document, pending)


def show_blocks(document: Document, blocks: list[Block]) -> None:
    text = to_markdown(document.model_copy(update={"blocks": blocks}))
    body = text.partition("\n")[2]  # the title is already on the page
    # The only HTML is the anchor of each source: `to_markdown` escapes everything else.
    st.markdown(body, unsafe_allow_html=True)


def main() -> None:
    table = st.session_state.get("menu") == "History" and "run" not in st.query_params
    st.set_page_config(
        "Market research", ":material/query_stats:", layout="wide" if table else "centered"
    )
    worker = get_worker()
    page = st.sidebar.radio("Menu", ["New study", "History"], label_visibility="collapsed",
                            key="menu", on_change=st.query_params.clear)  # fmt: skip
    if not get_settings().gemini_api_key:
        st.sidebar.warning("GEMINI_API_KEY is not set.")
    run_id = st.query_params.get("run")
    run = worker.runner.store.get(run_id) if run_id else None
    try:
        if run:
            if st.sidebar.button("Close this study"):
                st.query_params.clear()
                st.rerun()
            study(worker, run)
        elif page == "History":
            history(worker)
        else:
            new_study(worker)
    except QuotaError as exc:
        st.error(str(exc))


main()
