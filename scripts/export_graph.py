"""Write the LangGraph diagram into the README: python -m scripts.export_graph"""

import re
import sys
from typing import Any, cast

from agents.graph import build_graph
from settings import ROOT

START, STOP = "<!-- graph:start -->", "<!-- graph:end -->"


def main() -> int:
    # Drawing the graph uses neither the LLM nor the tools.
    mermaid = build_graph(cast(Any, None)).get_graph().draw_mermaid()
    readme = ROOT / "README.md"
    text = readme.read_text("utf-8")
    if START not in text or STOP not in text:
        print(f"README.md needs the markers {START} and {STOP}")
        return 1
    block = f"{START}\n```mermaid\n{mermaid.strip()}\n```\n{STOP}"
    pattern = re.escape(START) + ".*?" + re.escape(STOP)
    readme.write_text(re.sub(pattern, lambda _: block, text, flags=re.DOTALL), "utf-8")
    print("README.md updated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
