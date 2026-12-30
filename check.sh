#!/usr/bin/env bash
# Every check of the CI, side by side. Usage: bash check.sh
cd "$(dirname "$0")" || exit 1
bin=.venv/Scripts; [ -d "$bin" ] || bin=.venv/bin
"$bin/ruff" format -q . && "$bin/ruff" check --fix -q . || failed=1
dirs=(settings.py); for d in core tools agents export ui eval scripts; do ls "$d"/*.py >/dev/null 2>&1 && dirs+=("$d"); done
"$bin/mypy" "${dirs[@]}" > .cache/mypy.log 2>&1 & types=$!
"$bin/python" -m pytest -n 4 "$@" 2>&1 | tail -40; [ "${PIPESTATUS[0]}" -eq 0 ] || failed=1
wait "$types" || failed=1
tail -25 .cache/mypy.log
exit "${failed:-0}"
