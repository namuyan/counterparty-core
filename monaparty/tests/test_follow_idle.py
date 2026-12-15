"""Monaparty: the blockchain watcher must not busy-loop without the mempool.

Monacoin Core v0.20.4 has no `pubsequence`, so the node always runs as
--no-mempool. Then the watcher's handle() loop skips the blocking `sequence`
receive and only polls `rawblock` (NOBLOCK) every few seconds; without an idle
wait it spun at 100% CPU between block checks.
"""

import asyncio
import threading
import time

from counterpartycore.lib import config
from counterpartycore.lib.parser import follow


def run_handle(monkeypatch, no_mempool, seconds=0.5):
    monkeypatch.setattr(config, "NO_MEMPOOL", no_mempool, raising=False)
    monkeypatch.setattr(config, "NETWORK_NAME", "mainnet", raising=False)

    watcher = object.__new__(follow.BlockchainWatcher)
    watcher.stop_event = threading.Event()
    watcher.last_block_check_time = time.time()  # no block check during the test
    watcher.last_protocol_check_time = time.time()  # no protocol check during the test
    watcher.is_late = lambda: False

    async def no_message(socket, topic_name):
        return None

    watcher.receive_multipart = no_message
    watcher.zmq_sub_socket_sequence = None
    watcher.zmq_sub_socket_rawblock = None

    real_sleep = asyncio.sleep
    calls = []

    async def counting_sleep(delay, *args, **kwargs):
        calls.append(delay)
        await real_sleep(delay, *args, **kwargs)

    monkeypatch.setattr(follow.asyncio, "sleep", counting_sleep)

    async def main():
        task = asyncio.ensure_future(watcher.handle())
        await real_sleep(seconds)
        watcher.stop_event.set()
        await task

    asyncio.run(main())
    return calls


def test_no_mempool_loop_waits(monkeypatch):
    calls = run_handle(monkeypatch, no_mempool=True)
    assert calls
    assert all(delay == follow.NO_MEMPOOL_IDLE_SLEEP for delay in calls)
    # 0.5 s / 0.1 s = about 5 iterations (a busy loop makes tens of thousands)
    assert len(calls) <= 10


def test_idle_sleep_is_short():
    # Short enough that block checks (every 10 s on mainnet, 0.5 s on testnet)
    # and shutdown are not delayed noticeably.
    assert 0 < follow.NO_MEMPOOL_IDLE_SLEEP <= 0.5
