from pathlib import Path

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
