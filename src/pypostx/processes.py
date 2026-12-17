"""Async subprocess runner for long-running RAR/PAR2 work.

The rest of the bot is threaded. Prep workers call `run_process`, which drives
`asyncio.create_subprocess_exec` on a private event loop so stdout can be read
without blocking the monitor, watchdog, or NNTP pool.
"""

from __future__ import annotations

import asyncio
import os
import signal
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path

from pypostx.progress import iter_progress_tokens_async

OnChunk = Callable[[str], None]
OnPoll = Callable[[], None]

_LIVE_PIDS: set[int] = set()
_LIVE_LOCK = threading.Lock()
SHUTDOWN = threading.Event()
# Cap retained subprocess stdout so long RAR/PAR2 runs cannot exhaust RAM.
_MAX_STDOUT_CHARS = 262_144
# Grace period for reading output still buffered after the child exited.
_DRAIN_TIMEOUT_SEC = 10.0


def request_shutdown() -> None:
    """Mark the process as shutting down and kill RAR/PAR2 children."""
    SHUTDOWN.set()
    kill_all_processes()


def reset_shutdown_for_tests() -> None:
    SHUTDOWN.clear()
    with _LIVE_LOCK:
        _LIVE_PIDS.clear()


def _register_pid(pid: int) -> None:
    with _LIVE_LOCK:
        _LIVE_PIDS.add(pid)


def _unregister_pid(pid: int) -> None:
    with _LIVE_LOCK:
        _LIVE_PIDS.discard(pid)


def _kill_pid(pid: int) -> None:
    if pid <= 0:
        return
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        pass
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def kill_all_processes() -> None:
    """SIGKILL every tracked child (RAR/PAR2) so Ctrl+C cannot leave them running."""
    with _LIVE_LOCK:
        pids = list(_LIVE_PIDS)
    for pid in pids:
        _kill_pid(pid)
    with _LIVE_LOCK:
        _LIVE_PIDS.clear()


async def async_run_process(
    cmd: list[str],
    *,
    cwd: Path | str | None = None,
    on_chunk: OnChunk | None = None,
    on_poll: OnPoll | None = None,
    poll_interval_sec: float = 0.25,
    stdin_data: bytes | None = None,
    merge_stderr: bool = True,
) -> tuple[int, str]:
    """Run ``cmd`` (argv list, never a shell) and return ``(returncode, output)``.

    ``stdin_data`` feeds secrets (e.g. a RAR password) through the pipe instead
    of ``argv``, which is world-readable via ``/proc/<pid>/cmdline``. Without
    it the child gets ``/dev/null`` so it can never consume the bot's own
    stdin. With ``merge_stderr=False`` stderr is dropped from the returned
    output, which keeps interactive prompts out of parsed stdout.
    """
    if SHUTDOWN.is_set():
        return -9, ""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE if stdin_data is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT if merge_stderr else asyncio.subprocess.DEVNULL,
        cwd=str(cwd) if cwd is not None else None,
        start_new_session=True,
    )
    pid = proc.pid or 0
    if pid:
        _register_pid(pid)
    if stdin_data is not None and proc.stdin is not None:
        try:
            proc.stdin.write(stdin_data)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass
    chunks: list[str] = []

    async def _read() -> None:
        assert proc.stdout is not None
        async for token in iter_progress_tokens_async(proc.stdout):
            chunks.append(token)
            if on_chunk is not None:
                on_chunk(token)

    reader = asyncio.create_task(_read())
    poller: asyncio.Task[None] | None = None
    if on_poll is not None:

        async def _poll() -> None:
            while not reader.done():
                if SHUTDOWN.is_set():
                    return
                on_poll()
                await asyncio.sleep(poll_interval_sec)

        poller = asyncio.create_task(_poll())
    try:
        while not reader.done():
            if SHUTDOWN.is_set():
                _kill_pid(pid)
                break
            if proc.returncode is not None:
                # The child is gone but its output may still sit in the pipe.
                # Drain it (losing it would silently truncate RAR listings),
                # bounded in case a grandchild kept the write end open.
                try:
                    await asyncio.wait_for(asyncio.shield(reader), timeout=_DRAIN_TIMEOUT_SEC)
                except TimeoutError:
                    pass
                break
            try:
                await asyncio.wait_for(asyncio.shield(reader), timeout=poll_interval_sec)
            except TimeoutError:
                continue
        if not reader.done():
            reader.cancel()
            try:
                await reader
            except asyncio.CancelledError:
                pass
        if SHUTDOWN.is_set() and proc.returncode is None:
            _kill_pid(pid)
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                returncode = await asyncio.wait_for(proc.wait(), timeout=2.0)
            except TimeoutError:
                returncode = proc.returncode if proc.returncode is not None else -9
        elif proc.returncode is None:
            returncode = await proc.wait()
        else:
            returncode = proc.returncode
    except Exception:
        _kill_pid(pid)
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except TimeoutError:
                pass
        raise
    finally:
        if poller is not None:
            poller.cancel()
            try:
                await poller
            except asyncio.CancelledError:
                pass
        if pid:
            _unregister_pid(pid)
    text = "\n".join(chunks)
    if len(text) > _MAX_STDOUT_CHARS:
        text = text[-_MAX_STDOUT_CHARS:]
    return returncode, text


def run_process(
    cmd: list[str],
    *,
    cwd: Path | str | None = None,
    on_chunk: OnChunk | None = None,
    on_poll: OnPoll | None = None,
    poll_interval_sec: float = 0.25,
    stdin_data: bytes | None = None,
    merge_stderr: bool = True,
) -> tuple[int, str]:
    """Run `async_run_process` on a fresh event loop (safe from worker threads)."""

    async def _go() -> tuple[int, str]:
        return await async_run_process(
            cmd,
            cwd=cwd,
            on_chunk=on_chunk,
            on_poll=on_poll,
            poll_interval_sec=poll_interval_sec,
            stdin_data=stdin_data,
            merge_stderr=merge_stderr,
        )

    return _run_isolated(_go())


def _run_isolated(coro: Awaitable[tuple[int, str]]) -> tuple[int, str]:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    # Already inside an event loop (tests / nested async): run in a worker thread.
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()
