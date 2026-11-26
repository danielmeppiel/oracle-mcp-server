"""Thick mode's blocking driver calls stay off the event loop."""

import asyncio
import threading
import time
from types import SimpleNamespace

from db_context.database import POOL_MAX, DatabaseConnector

QUERY_SECONDS = 0.3


class _BlockingCursor:
    """A Thick cursor: every call blocks the calling thread."""

    description = [("ONE", SimpleNamespace(name="DB_TYPE_NUMBER"))]
    outputtypehandler = None

    def execute(self, sql, **params):
        time.sleep(QUERY_SECONDS)

    def fetchmany(self, n):
        return [(1,)]


class _BlockingPool:
    """A Thick pool of POOL_MAX connections; acquire blocks while all are out."""

    def __init__(self):
        self._free = threading.Semaphore(POOL_MAX)
        self.busy = 0
        self.most_busy = 0
        self._lock = threading.Lock()

    def acquire(self):
        self._free.acquire()
        with self._lock:
            self.busy += 1
            self.most_busy = max(self.most_busy, self.busy)
        return SimpleNamespace(cursor=_BlockingCursor)

    def release(self, conn):
        with self._lock:
            self.busy -= 1
        self._free.release()


def _thick_connector():
    connector = DatabaseConnector("u/p@db:1521/svc", use_thick_mode=True)
    connector._pool = _BlockingPool()
    return connector


async def test_loop_answers_while_thick_queries_run():
    connector = _thick_connector()
    queries = [
        asyncio.create_task(
            connector.execute_sql_query("SELECT 1 FROM dual", max_rows=1)
        )
        for _ in range(4)
    ]
    # On the loop, the four would run one after another inside this sleep.
    started = time.monotonic()
    await asyncio.sleep(0.05)
    assert time.monotonic() - started < QUERY_SECONDS

    await asyncio.gather(*queries)


async def test_thick_queries_run_side_by_side_up_to_the_pool_size():
    connector = _thick_connector()

    started = time.monotonic()
    await asyncio.gather(
        *(
            connector.execute_sql_query("SELECT 1 FROM dual", max_rows=1)
            for _ in range(POOL_MAX)
        )
    )

    assert time.monotonic() - started < 2 * QUERY_SECONDS
    assert connector._pool.most_busy == POOL_MAX


async def test_more_callers_than_connections_wait_instead_of_deadlocking():
    # Callers waiting inside the pool's blocking acquire would hold every
    # executor thread, and the holders could never give their connection back.
    connector = _thick_connector()

    results = await asyncio.wait_for(
        asyncio.gather(
            *(
                connector.execute_sql_query("SELECT 1 FROM dual", max_rows=1)
                for _ in range(3 * POOL_MAX)
            )
        ),
        timeout=10 * QUERY_SECONDS,
    )

    assert len(results) == 3 * POOL_MAX
    assert connector._pool.most_busy == POOL_MAX
    assert connector._pool.busy == 0
