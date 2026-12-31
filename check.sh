#!/usr/bin/env bash
# Every check of the CI, side by side. Usage: bash check.sh
cd "$(dirname "$0")" || exit 1
bin=.venv/Scripts; [ -d "$bin" ] || bin=.venv/bin
mkdir -p .cache
"$bin/ruff" format -q . && "$bin/ruff" check --fix -q . || failed=1

slow=(tests/test_graph.py tests/test_eval.py tests/test_ui.py)
"$bin/mypy" settings.py core tools agents export ui eval scripts > .cache/mypy.log 2>&1 & types=$!
"$bin/python" -m pytest "${slow[@]}" > .cache/slow.log 2>&1 & graph=$!
"$bin/python" -m pytest tests "${slow[@]/#/--ignore=}" > .cache/fast.log 2>&1 & units=$!
jobs=("$types:mypy" "$graph:slow" "$units:fast")
# The CrewAI version has its own environment. Install it with: uv sync --project crew
if [ -d "crew/$bin" ]; then
  "crew/$bin/python" -m pytest crew/tests > .cache/crew.log 2>&1 & jobs+=("$!:crew")
fi

for job in "${jobs[@]}"; do
  wait "${job%%:*}" || failed=1
  tail -15 ".cache/${job#*:}.log"
done
[ -z "$failed" ] && echo "All checks passed" || { echo "FAILED: see .cache/*.log"; exit 1; }
