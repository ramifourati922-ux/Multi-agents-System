# Market research agents

**Problem.** Ask an LLM for a market study and you get fluent text with figures that nobody can trace.
**Solution.** A team of LangGraph agents that plans the study, asks for your approval, searches the web, computes in a sandbox, and checks every claim against its source before you read it.
**Result.** A report in French, English or Arabic (Markdown, PDF, Word) where each fact links to a source and shows the exact quote behind it.

**[Read a sample report](docs/sample-report.pdf)**: e-commerce in Tunisia, written in one run and not edited by hand.

<!-- demo GIF: docs/demo.gif, to be recorded -->

## How it works

Generated from the code with `python -m scripts.export_graph`.

<!-- graph:start -->
```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	planner(planner)
	approval(approval)
	supervisor(supervisor)
	researcher(researcher)
	analyst(analyst)
	writer(writer)
	critic(critic)
	finalize(finalize)
	__end__([<p>__end__</p>]):::last
	__start__ --> planner;
	analyst --> supervisor;
	approval --> supervisor;
	critic --> supervisor;
	planner --> approval;
	researcher --> supervisor;
	supervisor -.-> analyst;
	supervisor -.-> critic;
	supervisor -.-> finalize;
	supervisor -.-> researcher;
	supervisor -.-> writer;
	writer --> supervisor;
	finalize --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```
<!-- graph:end -->

| Agent | What it does | What keeps it honest |
| --- | --- | --- |
| **Planner** | Turns the topic into questions, searches and an outline | Its plan goes to you: nothing is searched before you approve it |
| **Supervisor** | Decides who works next, enforces the limits | Plain code, not an LLM: predictable, testable, free |
| **Researcher** | One per question, in parallel: search, read, take notes | A note is kept only if its quote is on the page and its figure is in the text |
| **Analyst** | Tables, calculations, charts, TAM/SAM/SOM, SWOT, PESTEL, Porter | Cannot type a number: values come from note IDs, anything else is a declared assumption |
| **Writer** | Writes sentences, each with the IDs of its evidence | A sentence with a figure counts as a fact, and a fact needs a source |
| **Critic** | Checks figures by code, then meaning with the other model | Sends work back twice at most, then rejected claims are deleted |

## Design decisions

**Why a supervisor?** Agents that call each other are hard to stop and to debug. Here every step returns to one function, [`decide`](agents/graph.py), which reads the state and the remaining budget. Each phase may use only a share of the limits, so there is always enough left to write the report. When a limit is hit, the report is written from what exists and lists what is missing.

**Why notes instead of raw pages?** The free tier allows 16,000 input tokens per minute, and one web page can use them all. Each page is cut to its relevant passages and turned into notes: claim, exact quote, figure, year, place, URL. In the first live run, notes were 4.4 times smaller than the readable text of their pages, and every later check compares against a quote, not against a summary.

**Why a critic, and why in two layers?** Comparing figures needs no LLM: code finds that “12.3 million” matches 12,348,573 and that “15%” matches nothing, in three languages. The LLM then judges meaning, such as a claim about one company presented as true for the whole market. Only rejected sentences are rewritten, so verified ones cannot get worse.

**Why keep the first draft?** It is what the system would publish without a critic. Scoring it gives the value of the critic on the same evidence, at no extra cost.

**Security.** Web pages are untrusted.
- Paragraphs that address an AI are removed, and the rest is wrapped in random delimiters.
- The Python sandbox has four layers: a syntax allow-list, a separate process without environment variables, an audit hook that blocks files, network and processes, and time and memory limits. The tests attack the second and third layers directly.
- The fetcher respects `robots.txt`, waits between requests to a site, never logs in, and refuses private addresses.

## Run it

You need Python 3.11, [uv](https://docs.astral.sh/uv/) and a free [Gemini API key](https://aistudio.google.com/apikey) in `GEMINI_API_KEY`. A `TAVILY_API_KEY` is optional but improves the search.

```bash
uv sync
uv run streamlit run ui/app.py                              # http://127.0.0.1:8501
uv run python -m agents.cli "E-commerce in Tunisia" --lang en   # or in the terminal
docker compose up --build                                   # or in Docker
```

A run can be paused and resumed at any point: the state is checkpointed in SQLite, and searches, pages and model replies are cached. See [.env.example](.env.example) for the limits, Langfuse tracing, and searching documents uploaded to [Agentic RAG](https://github.com/ramifourati922-ux/Agentic-Rag).

## Evaluation

Three versions, same models, tools and limits: the team, the team without its critic, and a single ReAct agent.

<!-- results:start -->
No result yet.
<!-- results:end -->

[10 topics](eval/topics.yaml) are defined, each with a checklist of sections and facts. The first four were chosen for the measured runs, two in French and two in English: a report takes about 40 minutes on the free tier. To reproduce:

```bash
uv run python -m eval.run --limit 4    # resumable: run it again after a quota stop
uv run python -m eval.injection        # a page that tries to give orders to the models
uv run python -m eval.manual sample    # 30 claims to check by hand, then `score`
```

## The same pipeline with CrewAI

[`crew/`](crew) rebuilds the pipeline with CrewAI, in its own environment. The tools, the limits, the checks made by code and nearly all prompts are the same files, so the comparison is about the framework. CrewAI runs the agents, the research loop and the order of the steps: a `Flow` whose router sends work back from the critic.

| | LangGraph | CrewAI |
| --- | --- | --- |
| **Research** | Fixed steps: search, read, take notes. The LLM never picks a tool | An agent picks its own searches and pages |
| **Bad evidence** | The code only offers pages it has read | Live, the agent quoted pages it had never opened. A task guardrail now sends the work back once |
| **Pause for approval, resume** | Built in: the state is checkpointed at every step | Not used here. An interrupted run replays its cached replies |
| **Prompts** | Exactly what is in `prompts/` | CrewAI adds the role, the goal and the expected output around them |

```bash
uv sync --project crew
uv run python -m eval.run --limit 4 --variants crewai
```

## Limitations

- **Sources limit quality.** The system proves that a page says something, not that the page is right. Free pages by market research firms often give growth stories without figures.
- **An old page can be wrong today.** An early report called Jumia Food a leading player, quoting a 2024 page, although the service had closed. The planner now asks about launches and closures, but nothing guarantees that a page saying so is found.
- **Two runs differ.** The same topic run twice found different competitors, because the plan, the searches and the pages change. A single report is a starting point, not a complete survey.
- **One cost is slightly understated.** The PC restarted during the Sfax run. Some model replies were replayed from the cache, and the counters do not include them.
- **Tunisian statistics are sparse.** For a city or a niche there may be no market size at all. The report then says so instead of estimating.
- **The checks are automatic.** The critic and the judge are Gemma models too, and can share the writer's mistakes. That is why a manual check of 30 claims is part of the evaluation.
- **Free tier.** Gemma is often overloaded and the token limit is low, so a report takes a while. Requests are retried and moved to the other model when one is busy.
- **The sandbox is not a virtual machine.** It is built for code written by the analyst agent, not for hostile users.

## Development

```bash
bash check.sh    # ruff, mypy and pytest side by side; no key or network needed
```

Tests use a scripted LLM and a recorded web. They cover the approval, the critic loop, each limit, resuming, the sandbox, the injection page and the three exports. Prompts are versioned files in [prompts/](prompts), and their versions are printed in each report.

Rate limiting and the LiteLLM client come from my [Agentic RAG](https://github.com/ramifourati922-ux/Agentic-Rag) project.
