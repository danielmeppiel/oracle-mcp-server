"""A caller cancelled while acquiring gives its slot and its connection back."""

import asyncio
import threading
import time

import pytest

from db_context.database import POOL_MAX, DatabaseConnector

ACQUIRE_SECONDS = 0.2


class _Pool:
    """Counts connections out of the pool; acquiring one takes a while."""

    def __init__(self):
        self.out = 0
        self.most_out = 0
        self._lock = threading.Lock()

    def _take(self):
        with self._lock:
            self.out += 1
            self.most_out = max(self.most_out, self.out)
            return object()

    def _give(self):
        with self._lock:
            self.out -= 1


class _ThickPool(_Pool):
    def acquire(self):
        time.sleep(ACQUIRE_SECONDS)
        return self._take()

    def release(self, conn):
        self._give()


class _ThinPool(_Pool):
    async def acquire(self):
        await asyncio.sleep(ACQUIRE_SECONDS)
        return self._take()

    async def release(self, conn):
        self._give()


async def _hold_all_at_once(connector):
    """Take POOL_MAX connections side by side, then give them back."""

    async def hold():
        conn = await connector.get_connection()
        await asyncio.sleep(ACQUIRE_SECONDS)
        await connector._close_connection(conn)

    await asyncio.wait_for(
        asyncio.gather(*(hold() for _ in range(POOL_MAX))),
        timeout=10 * ACQUIRE_SECONDS,
    )


@pytest.mark.parametrize("thick", [True, False], ids=["thick", "thin"])
async def test_cancelled_acquires_leave_the_whole_pool_usable(thick):
    connector = DatabaseConnector("u/p@db:1521/svc", use_thick_mode=thick)
    connector._pool = _ThickPool() if thick else _ThinPool()

    # Every slot is taken by a caller that is cancelled mid-acquire.
    callers = [
        asyncio.ensure_future(connector.get_connection()) for _ in range(POOL_MAX)
    ]
    await asyncio.sleep(ACQUIRE_SECONDS / 4)
    for caller in callers:
        caller.cancel()
    await asyncio.gather(*callers, return_exceptions=True)

    # The acquires finish after their callers left; what they brought goes back.
    await asyncio.sleep(2 * ACQUIRE_SECONDS)
    assert connector._pool.out == 0

    connector._pool.most_out = 0
    await _hold_all_at_once(connector)
    assert connector._pool.most_out == POOL_MAX
    assert connector._pool.out == 0
