import logging
from io import FileIO
from pathlib import Path
from typing import Any

import pytest

from remotebackups.sync.log import CAP_MESSAGE, RunLog
from tests.fakes.clock import FakeClock


def test_events_are_stamped_and_output_is_raw(tmp_path: Path, clock: FakeClock) -> None:
    log = RunLog(tmp_path / "run.log", max_bytes=10_000, now=clock.now)
    log.event("INFO", "started")
    log.output("file.bin\n")
    log.close()

    lines = (tmp_path / "run.log").read_text().splitlines()
    assert lines[0].endswith(" [INFO] started")
    assert lines[1] == "file.bin"


def test_lines_of_a_folder_start_with_its_name(tmp_path: Path, clock: FakeClock) -> None:
    log = RunLog(tmp_path / "run.log", max_bytes=10_000, now=clock.now)
    log.event("INFO", "Run started")
    log.folder = "my documents"
    log.event("INFO", "Folder my documents: /data/docs -> /mnt/backup/docs")
    log.output("taxes/2026.pdf")
    log.folder = None
    log.event("INFO", "Run finished")
    log.close()

    lines = (tmp_path / "run.log").read_text().splitlines()
    assert lines[0].endswith(" [INFO] Run started"), "the run's own lines carry no name"
    assert lines[1].startswith("my documents | 20")
    assert lines[1].endswith(" [INFO] Folder my documents: /data/docs -> /mnt/backup/docs")
    assert lines[2] == "my documents | taxes/2026.pdf"
    assert not lines[3].startswith("my documents")


def test_the_name_counts_toward_the_cap_and_the_cap_line_carries_it(
    tmp_path: Path, clock: FakeClock
) -> None:
    log = RunLog(tmp_path / "run.log", max_bytes=30, now=clock.now)
    log.folder = "docs"
    log.output("a-line-of-twenty-chr")  # 7 for "docs | ", 20, and the newline: 28 bytes
    log.output("b")  # 9 more would pass the cap
    log.close()

    lines = (tmp_path / "run.log").read_text().splitlines()
    assert lines[0] == "docs | a-line-of-twenty-chr"
    assert lines[1].startswith("docs | ") and lines[1].endswith(CAP_MESSAGE)
    assert log.lines_dropped == 1


def test_cap_drops_output_but_never_events(tmp_path: Path, clock: FakeClock) -> None:
    log = RunLog(tmp_path / "run.log", max_bytes=40, now=clock.now)
    for index in range(10):
        log.output(f"line-{index}-xxxxxxxxxxxxxx")
    log.event("INFO", "finished")
    log.close()

    text = (tmp_path / "run.log").read_text()
    assert text.count("line-") == 1
    assert text.count(CAP_MESSAGE) == 1
    assert "[INFO] finished" in text
    assert log.lines_dropped == 9


def test_cap_counts_bytes_not_characters(tmp_path: Path, clock: FakeClock) -> None:
    log = RunLog(tmp_path / "run.log", max_bytes=12, now=clock.now)
    log.output("ééééé")  # five characters, ten bytes, plus the newline
    log.output("é")
    log.close()

    assert (tmp_path / "run.log").read_text().count("é") == 5
    assert log.lines_dropped == 1


def test_a_full_disk_costs_the_lines_and_is_said_once(
    clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    log = RunLog(Path("/dev/full"), max_bytes=10_000, now=clock.now)
    with caplog.at_level(logging.ERROR, logger="remotebackups.sync.log"):
        log.event("INFO", "started")
        log.output("file.bin")
        log.close()

    assert log.lines_dropped == 2
    assert [entry.getMessage() for entry in caplog.records] == [
        "The run goes on, but its log cannot be written: [Errno 28] No space left on device"
    ]


class AlmostFull(FileIO):
    """Takes the first five bytes of a line, as a disk does with the last of its room."""

    def write(self, data: Any) -> int:
        return super().write(bytes(data)[:5])


def test_a_line_the_disk_took_in_part_is_taken_back(tmp_path: Path, clock: FakeClock) -> None:
    path = tmp_path / "run.log"
    log = RunLog(path, max_bytes=10_000, now=clock.now)
    log.output("whole")
    with AlmostFull(path, "ab") as tight:
        log._file, roomy = tight, log._file
        log.output("only a part of this fits")
    log._file = roomy
    log.output("whole again")
    log.close()

    assert path.read_text() == "whole\nwhole again\n"
    assert log.lines_dropped == 1


def test_a_log_that_could_not_be_opened_begins_once_it_can(
    tmp_path: Path, clock: FakeClock
) -> None:
    path = tmp_path / "runs" / "run.log"
    log = RunLog(path, max_bytes=10_000, now=clock.now)
    log.output("lost")
    path.parent.mkdir()
    log.output("kept")
    log.close()

    assert path.read_text() == "kept\n"
    assert log.lines_dropped == 1
