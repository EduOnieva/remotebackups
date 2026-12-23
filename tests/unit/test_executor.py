import asyncio
import os
import sys
from collections.abc import Callable

import pytest

from remotebackups.sync.executor import ProcessRunner, split_lines
from tests.fakes.control import FakeBinaries


def env_with(**extra: str) -> dict[str, str]:
    return {"PATH": os.environ["PATH"], **extra}


async def test_streams_lines_and_returns_the_exit_code(fake_bin: FakeBinaries) -> None:
    lines: list[str] = []
    runner = ProcessRunner(lines.append)
    code = await runner.run(["rsync", "src/", "dst/"], env_with(FAKE_RSYNC_MODE="exit:23"))

    assert code == 23
    assert lines[0] == "sending incremental file list"
    assert any(line.startswith("Number of files:") for line in lines)


async def test_cancel_sends_sigterm_to_the_group(fake_bin: FakeBinaries) -> None:
    lines: list[str] = []
    runner = ProcessRunner(lines.append, grace_seconds=5)
    task = asyncio.create_task(runner.run(["rsync"], env_with(FAKE_RSYNC_MODE="hang")))
    await _wait_for(lambda: "still copying" in lines)

    await runner.cancel()

    assert await task == 20, "the fake exits 20 on SIGTERM like rsync does"


async def test_cancel_escalates_to_sigkill(fake_bin: FakeBinaries) -> None:
    lines: list[str] = []
    runner = ProcessRunner(lines.append, grace_seconds=0.3)
    task = asyncio.create_task(runner.run(["rsync"], env_with(FAKE_RSYNC_MODE="hang-ignore-term")))
    await _wait_for(lambda: "still copying" in lines)

    await runner.cancel()

    assert await task == -9


async def test_a_stop_while_the_process_is_being_started_still_stops_it(
    fake_bin: FakeBinaries,
) -> None:
    lines: list[str] = []
    runner = ProcessRunner(lines.append, grace_seconds=5)
    task = asyncio.create_task(runner.run(["rsync"], env_with(FAKE_RSYNC_MODE="hang")))
    await asyncio.sleep(0)  # run() has begun to start the process and has no handle on it yet

    await runner.cancel()

    async with asyncio.timeout(10):
        assert await task in (20, -15), "stopped by SIGTERM, before or after its handler was set"


async def test_cancel_without_a_process_is_a_no_op(fake_bin: FakeBinaries) -> None:
    runner = ProcessRunner(lambda _: None)
    await runner.cancel()
    code = await runner.run(["rsync"], env_with())
    assert code == 0
    await runner.cancel()


async def _wait_for(condition: Callable[[], bool], timeout: float = 5) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.02)


pytestmark = pytest.mark.usefixtures("fake_bin")


async def test_a_process_whose_output_cannot_be_used_is_stopped_not_left_alone(
    fake_bin: FakeBinaries,
) -> None:
    """Left alone it would go on copying beside the next run, with nobody to stop it."""
    pids: list[int] = []

    def fails(line: str) -> None:
        assert runner._process is not None
        pids.append(runner._process.pid)
        raise ValueError("a bug in whoever reads the lines")

    runner = ProcessRunner(fails, grace_seconds=5)
    with pytest.raises(ValueError, match="a bug in whoever reads the lines"):
        await runner.run(["rsync"], env_with(FAKE_RSYNC_MODE="hang"))

    with pytest.raises(ProcessLookupError):
        os.kill(pids[0], 0)


async def test_a_line_may_be_of_any_length() -> None:
    lines: list[str] = []
    runner = ProcessRunner(lines.append)
    code = await runner.run([sys.executable, "-c", "print('x' * 3_000_000, end='')"], env_with())
    assert code == 0
    assert [len(line) for line in lines] == [3_000_000]


@pytest.mark.parametrize(
    ("data", "lines", "rest"),
    [
        (b"a.txt\nb.txt\nc.t", ["a.txt", "b.txt"], b"c.t"),
        (b"a.txt\n\nsent 5 bytes\n", ["a.txt", "", "sent 5 bytes"], b""),
        # What rsync prints for one file with --progress: an update starts with its return
        (
            b"big.iso\n\r  32,768B   0%  \r  4,292,608B  85%  ",
            ["big.iso", "  32,768B   0%  "],
            b"  4,292,608B  85%  ",
        ),
        (b"\r  5,000,000B 100% (xfr#1)\nb.iso\n", ["  5,000,000B 100% (xfr#1)", "b.iso"], b""),
        (b"a line from elsewhere\r\n", ["a line from elsewhere"], b""),
        (b"caf\xe9.txt\n", ["caf\ufffd.txt"], b""),
    ],
)
def test_a_carriage_return_ends_a_line_too(data: bytes, lines: list[str], rest: bytes) -> None:
    assert split_lines(data) == (lines, rest)
