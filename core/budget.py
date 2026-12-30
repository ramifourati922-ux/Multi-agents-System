"""The hard limits of a run, shared by all its agents."""

import time

from core.models import Counters, Usage
from settings import Settings


class BudgetExceeded(RuntimeError):
    """A hard limit was reached. The report is then written from what exists."""


class Budget:
    """Live counters. Seeded from the checkpoint when a run resumes."""

    def __init__(self, settings: Settings, counters: Counters | None = None) -> None:
        self.settings = settings
        self.counters = (counters or Counters()).model_copy()
        self._base = self.counters.elapsed_s
        self._start = time.monotonic()

    def snapshot(self) -> Counters:
        self.counters.elapsed_s = self._base + time.monotonic() - self._start
        return self.counters.model_copy()

    def add_usage(self, usage: Usage) -> None:
        self.counters.requests += usage.requests
        self.counters.prompt_tokens += usage.prompt_tokens
        self.counters.completion_tokens += usage.completion_tokens
        self.counters.cost_usd += usage.cost_usd

    def reached(self, share: float = 1.0, steps: bool = True) -> str:
        """Name the limit of which `share` is used up, or return an empty string.

        Early phases stop at a share below 1, which keeps enough for writing the report.
        """
        now, s = self.snapshot(), self.settings
        checks = (
            ("token budget", now.tokens, s.token_budget),
            ("total time limit", now.elapsed_s, s.total_timeout_s),
            ("step limit", now.steps, s.max_steps),
        )
        for name, used, limit in checks[: 3 if steps else 2]:
            if used >= limit * share:
                return f"{name} ({limit * share:.0f} of {limit:.0f})" if share < 1 else name
        return ""

    def check(self) -> None:
        """Before each request. The step limit is left to the supervisor: a step may finish."""
        if reason := self.reached(steps=False):
            raise BudgetExceeded(reason)

    def take_search(self) -> bool:
        if self.counters.searches >= self.settings.max_searches:
            return False
        self.counters.searches += 1
        return True
