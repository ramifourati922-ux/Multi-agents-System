"""Client-side rate limiting, shared by every process that uses the same cache directory.

Free tiers allow few requests per minute and per day. Waiting here is cheaper than being refused,
and the time spent waiting is kept out of timeouts and latency figures.
"""

import asyncio
import logging
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel

logger = logging.getLogger(__name__)

WINDOW_S = 60.0
LEARNED_TTL_S = 24 * 3600
T = TypeVar("T")


def _reset_zone() -> tzinfo:
    """Google resets daily quotas at midnight Pacific time."""
    try:
        return ZoneInfo("America/Los_Angeles")
    except ZoneInfoNotFoundError:  # no time zone database; one hour late in summer
        return timezone(timedelta(hours=-8))


RESET_ZONE = _reset_zone()


class QuotaError(RuntimeError):
    """The daily quota is used up.

    Not an LLMError on purpose: agents tolerate those, while a run without quota must pause and
    be resumed the next day.
    """


class Stopwatch:
    """Elapsed time without the waits imposed by rate limits."""

    def __init__(self, on_wait: Callable[[float], None] | None = None) -> None:
        self.on_wait = on_wait
        self._start = time.monotonic()
        self._waited = 0.0
        self._waiting = 0
        self._wait_start = 0.0

    def elapsed(self) -> float:
        now = time.monotonic()
        current = now - self._wait_start if self._waiting else 0.0
        return now - self._start - self._waited - current

    async def wait(self, seconds: float) -> None:
        """Parallel calls that wait at the same time are counted once."""
        if self.on_wait:
            self.on_wait(seconds)
        if not self._waiting:
            self._wait_start = time.monotonic()
        self._waiting += 1
        try:
            await asyncio.sleep(seconds)
        finally:
            self._waiting -= 1
            if not self._waiting:
                self._waited += time.monotonic() - self._wait_start


_stopwatch: ContextVar[Stopwatch | None] = ContextVar("stopwatch", default=None)


@contextmanager
def stopwatch_scope(on_wait: Callable[[float], None] | None = None) -> Iterator[Stopwatch]:
    """Time the current task and the tasks it starts, until the block ends.

    Ending matters: the judge's calls after an answer must not count as the answer's waits,
    nor extend the deadline of an agent run that is over.
    """
    stopwatch = Stopwatch(on_wait)
    token = _stopwatch.set(stopwatch)
    try:
        yield stopwatch
    finally:
        _stopwatch.reset(token)


async def pause(seconds: float) -> None:
    await (_stopwatch.get() or Stopwatch()).wait(seconds)


class QuotaInfo(BaseModel):
    """What a 429 reply says about the limit that was hit."""

    daily: bool = False
    per_minute_requests: int | None = None
    limit: int | None = None
    retry_after_s: float | None = None
    quota_id: str = ""


def parse_quota_error(text: str) -> QuotaInfo:
    """Read Google's QuotaFailure and RetryInfo details out of an error message."""
    text = text.replace('\\"', '"')
    ids = re.findall(r'"quotaId":\s*"([^"]+)"', text)
    values = re.findall(r'"quotaValue":\s*"?(\d+)', text)
    limits = dict(zip(ids, map(int, values), strict=False))
    daily = next((i for i in ids if "PerDay" in i), None)
    minute = next((i for i in ids if "RequestsPerMinute" in i), None)
    delay = re.search(r'"retryDelay":\s*"([\d.]+)s"', text) or re.search(
        r"retry in ([\d.]+)s", text
    )
    quota_id = daily or minute or (ids[0] if ids else "")
    return QuotaInfo(
        daily=daily is not None,
        per_minute_requests=limits.get(minute) if minute else None,
        limit=limits.get(quota_id),
        retry_after_s=float(delay.group(1)) if delay else None,
        quota_id=quota_id,
    )


def day_start(now: float) -> float:
    local = datetime.fromtimestamp(now, UTC).astimezone(RESET_ZONE)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


class RateLimiter:
    """Counts requests and input tokens per model in SQLite. A limit of 0 means "none"."""

    def __init__(
        self, path: Path, per_minute: int = 0, per_day: int = 0, tokens_per_minute: int = 0
    ) -> None:
        self.path = path
        self.per_minute = per_minute
        self.per_day = per_day
        self.tokens_per_minute = tokens_per_minute
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.execute("CREATE TABLE IF NOT EXISTS requests (model TEXT, at REAL, tokens INTEGER)")
            db.execute("CREATE INDEX IF NOT EXISTS by_model ON requests (model, at)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS learned (model TEXT PRIMARY KEY, rpm INTEGER, at REAL)"
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=30, isolation_level=None)

    def learn(self, model: str, per_minute: int) -> None:
        """Remember a limit reported by the provider, for a day in case the plan changes."""
        with closing(self._connect()) as db:
            db.execute(
                "INSERT OR REPLACE INTO learned VALUES (?, ?, ?)", (model, per_minute, time.time())
            )

    def used_today(self, model: str) -> int:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT count(*) FROM requests WHERE model = ? AND at >= ?",
                (model, day_start(time.time())),
            ).fetchone()
        return int(row[0])

    def settle(self, ticket: int, tokens: int) -> None:
        """Replace the estimate of a finished request with the tokens it really used."""
        with closing(self._connect()) as db:
            db.execute("UPDATE requests SET tokens = ? WHERE rowid = ?", (tokens, ticket))

    def reserve(self, model: str, tokens: int = 0) -> tuple[float, int]:
        """Record a request and return (0, ticket), or (seconds to wait first, 0)."""
        now = time.time()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                if self.per_day:
                    used = db.execute(
                        "SELECT count(*) FROM requests WHERE model = ? AND at >= ?",
                        (model, day_start(now)),
                    ).fetchone()[0]
                    if used >= self.per_day:
                        raise QuotaError(f"{model}: daily limit of {self.per_day} requests reached")
                learned = db.execute(
                    "SELECT rpm FROM learned WHERE model = ? AND at > ?",
                    (model, now - LEARNED_TTL_S),
                ).fetchone()
                recent = db.execute(
                    "SELECT at, tokens FROM requests WHERE model = ? AND at > ? ORDER BY at",
                    (model, now - WINDOW_S),
                ).fetchall()
                delay = 0.0
                # The stricter of the configured limit and the one the provider reported.
                limit = min((x for x in (self.per_minute, learned and learned[0]) if x), default=0)
                if limit and len(recent) >= limit:
                    delay = recent[-limit][0] + WINDOW_S - now + 0.1
                if self.tokens_per_minute:
                    excess = sum(r[1] for r in recent) + tokens - self.tokens_per_minute
                    for at, spent in recent:  # wait until enough old tokens leave the window
                        if excess <= 0:
                            break
                        excess -= spent
                        delay = max(delay, at + WINDOW_S - now + 0.1)
                if delay > 0:
                    return delay, 0
                row = db.execute("INSERT INTO requests VALUES (?, ?, ?)", (model, now, tokens))
                return 0.0, int(row.lastrowid or 0)
            finally:
                db.execute("COMMIT")

    async def acquire(self, model: str, tokens: int = 0) -> int:
        while True:
            delay, ticket = self.reserve(model, tokens)
            if delay <= 0:
                return ticket
            logger.info("Rate limit: waiting %.0f s for %s", delay, model)
            await pause(delay)


async def in_parallel(work: Iterable[Awaitable[T]], limit: int) -> list[T]:
    """Run jobs a few at a time and return their results in order.

    When one fails, the others finish first, so that their work is kept; then its error is raised.
    """
    slots = asyncio.Semaphore(limit)

    async def one(job: Awaitable[T]) -> T:
        async with slots:
            return await job

    results = await asyncio.gather(*(one(job) for job in work), return_exceptions=True)
    done: list[T] = []
    for result in results:
        if isinstance(result, BaseException):
            raise result
        done.append(result)
    return done


async def with_deadline(work: Awaitable[T], seconds: float) -> T:
    """Like `asyncio.wait_for`, but waits imposed by rate limits do not count."""
    with stopwatch_scope() as watch:
        task = asyncio.ensure_future(work)
        try:
            while not task.done():
                left = seconds - watch.elapsed()
                if left <= 0:
                    raise TimeoutError
                await asyncio.wait({task}, timeout=min(left, 1.0))
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
