"""A pretend database that behaves like a real one: a connection pool and a query timeout."""

import asyncio
import random
import time

# How long a healthy query takes, in milliseconds.
QUERY_MS_RANGE = (20, 100)


class QueryTimeout(Exception):
    pass


class Database:
    def __init__(self, pool_size: int, timeout_ms: int) -> None:
        # Only this many queries can run at once. The rest wait their turn.
        self.pool = asyncio.Semaphore(pool_size)
        self.timeout_ms = timeout_ms

    async def query_many(self, count: int, extra_ms: int = 0) -> tuple[float, float]:
        """Run `count` queries at the same time. Returns the longest wait and longest query."""
        results = await asyncio.gather(
            *(self.query(extra_ms) for _ in range(count)), return_exceptions=True
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result  # after all have finished, so none is left running
        return max(wait for wait, _ in results), max(took for _, took in results)

    async def query(self, extra_ms: int = 0) -> tuple[float, float]:
        """Run one query. Returns (time waiting for a connection, time querying) in ms."""
        asked = time.perf_counter()
        async with self.pool:
            wait_ms = (time.perf_counter() - asked) * 1000
            query_ms = random.uniform(*QUERY_MS_RANGE) + extra_ms
            await asyncio.sleep(min(query_ms, self.timeout_ms) / 1000)
            if query_ms > self.timeout_ms:
                raise QueryTimeout
        return round(wait_ms, 1), round(query_ms, 1)
