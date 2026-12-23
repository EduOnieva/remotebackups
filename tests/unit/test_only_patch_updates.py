"""The script that decides which Dependabot update may merge by itself.

The script and these cases are the ones of the repository pdftunnel, so that both projects
carry one script. The three messages at the end are real ones of this repository:
Dependabot wrote them for its pull requests 1, 18 and 19; the one of 18 is shortened.
"""

import importlib.util
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "only_patch_updates.py"
# The script is a file of its own, outside the package: the workflow runs it by its path
_spec = importlib.util.spec_from_file_location("only_patch_updates", SCRIPT)
assert _spec is not None and _spec.loader is not None
only_patch_updates = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(only_patch_updates)

GOOD = "{} package(s), every one a patch update"


class Answer(NamedTuple):
    passed: bool
    said: list[str]


def entry(name: str, kind: str | None, version: str | None = "1.2.4") -> str:
    """One package in the list. Without a kind it is as Dependabot lists a pulled-in package."""
    lines = [f"- dependency-name: {name}"]
    if version is not None:
        lines.append(f"  dependency-version: {version}")
    lines.append("  dependency-type: " + ("indirect" if kind is None else "direct:production"))
    if kind is not None:
        lines.append(f"  update-type: version-update:semver-{kind}")
    return "\n".join(lines)


def bumps(name: str, old: str = "1.2.3", new: str = "1.2.4") -> str:
    """The sentence of a message about one package."""
    return f"Bumps [{name}](https://example.com/{name}) from {old} to {new}."


def updates(name: str, old: str = "1.2.3", new: str = "1.2.4") -> str:
    """The lines about one package in a message about several, or about a group."""
    return f"Updates `{name}` from {old} to {new}\n- [Commits](https://example.com/{name}/commits)"


def message(*entries: str, text: str = "Bumps pyyaml.") -> str:
    """A commit message as Dependabot writes it: a text, then the list of what it updates."""
    listed = "\n".join(entries)
    return (
        f"build(deps): Bump pyyaml from 1.2.3 to 1.2.4\n\n{text}\n\n---\n"
        f"updated-dependencies:\n{listed}\n...\n\nSigned-off-by: dependabot[bot]\n"
    )


def judge(text: str) -> Answer:
    return Answer(*only_patch_updates.verdict(text))


def refused(text: str) -> bool:
    answer = judge(text)
    return not answer.passed and bool(answer.said) and all(answer.said)


def run(text: str | bytes) -> subprocess.CompletedProcess[bytes]:
    """As the workflow runs it: the message on stdin, the answer in the exit code."""
    sent = text.encode() if isinstance(text, str) else text
    return subprocess.run(
        [sys.executable, str(SCRIPT)], input=sent, capture_output=True, check=False
    )


def test_one_patch_update() -> None:
    assert judge(message(entry("pyyaml", "patch"))) == (True, [GOOD.format(1)])


def test_several_patch_updates() -> None:
    both = message(entry("pyyaml", "patch"), entry("pydantic", "patch"))
    assert judge(both) == (True, [GOOD.format(2)])


@pytest.mark.parametrize("kind", ["minor", "major"])
def test_one_bigger_update_among_patches_is_a_no(kind: str) -> None:
    mixed = message(entry("pyyaml", "patch"), entry("fastapi", kind), entry("ruff", "patch"))
    assert judge(mixed) == (False, [f"fastapi: version-update:semver-{kind}"])


@pytest.mark.parametrize(
    "text",
    [
        "",
        "build(deps): Bump pyyaml\n",  # no list at all
        message(entry("pyyaml", None)),  # the list does not say what kind, and the text no versions
        message(entry("pyyaml", "patch"), entry("fastapi", None)),
        message(entry("pyyaml", "patch")).replace("semver-patch", "semver-patch-ish"),
        message(entry("pyyaml", "patch")).replace("semver-patch", "semver-patch  # semver-major"),
        message(entry("pyyaml", "patch")).replace("semver-patch", "semver-patch\0"),
        # A text that only looks like the list: the words in a sentence, or indented otherwise
        "Bumps pyyaml. update-type: version-update:semver-patch\n",
        "updated-dependencies:\n    - dependency-name: x\n      update-type: "
        "version-update:semver-patch\n",
        # The kind twice for one package, and a kind that belongs to no package
        message(entry("pyyaml", "patch") + "\n  update-type: version-update:semver-patch"),
        message(entry("pyyaml", "patch") + "\n\n  update-type: version-update:semver-patch"),
        message(entry("pyyaml", "patch")).replace("\n", "\r\n"),
    ],
)
def test_whatever_is_unclear_is_a_no(text: str) -> None:
    assert refused(text)


def test_a_real_message_of_a_mixed_group_is_a_no() -> None:
    text = message(
        entry("fastapi", "minor"),
        entry("pydantic", "patch"),
        entry("pyyaml", "patch"),
        entry("ruff", "patch"),
        entry("types-pyyaml", "patch"),
    )
    assert judge(text) == (False, ["fastapi: version-update:semver-minor"])


# A package without the line "update-type": the two versions in the text decide.

SECURITY_FIX = (
    " **This update includes a security fix.**",
    " **This update includes security fixes.**",
)


@pytest.mark.parametrize(
    "text",
    [
        bumps("h11"),
        "Bumps h11 from 1.2.3 to 1.2.4.",  # a package Dependabot finds no address for
        bumps("h11") + SECURITY_FIX[0],
        bumps("h11") + SECURITY_FIX[1],
        "Bumps the python group with 1 update: [h11](https://example.com/h11).\n\n\n"
        + updates("h11"),
    ],
)
def test_a_package_without_a_kind_is_judged_by_its_two_versions(text: str) -> None:
    assert judge(message(entry("h11", None), text=text)) == (True, [GOOD.format(1)])


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("1.2.3", "1.2.4"),
        ("1.2.9", "1.2.10"),
        ("0.0.1", "0.0.2"),
        ("2026.12.0", "2026.12.31"),
        ("1.2.99999999999999999998", "1.2.99999999999999999999"),  # compared exactly
    ],
)
def test_the_last_part_grew(old: str, new: str) -> None:
    assert judge(message(entry("h11", None, new), text=bumps("h11", old, new))).passed
    assert judge(message(entry("h11", None, new), text=updates("h11", old, new))).passed


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("1.2.4", "1.2.4"),
        ("1.2.4", "1.2.3"),
        ("1.2.10", "1.2.9"),  # as numbers, not as text
        ("1.2.3", "1.3.0"),
        ("1.2.3", "1.3.4"),
        ("1.2.3", "2.2.4"),
        ("1.2", "1.3"),
        ("1", "2"),
        ("1.2.3.4", "1.2.3.5"),
        ("1.2.3", "1.2.4.1"),
        ("1.2.3", "1.2.4rc1"),
        ("1.2.3", "1.2.4.post1"),
        ("1.2.3", "1.2.4-1"),
        ("1.2.3", "1.2.4+local"),
        ("v1.2.3", "v1.2.4"),
        ("1.2.3", "v1.2.4"),
        ("1.2.03", "1.2.4"),
        ("1.2.3", "1.2.04"),
        ("01.2.3", "01.2.4"),
        ("1.2.3", "1.2.1e3"),  # a number to awk, not a version
        ("1.2.3", "1.2.0x10"),
        ("1.2.3", "1.2.+4"),
        ("1.2.-4", "1.2.3"),
        ("1.2.3", "1.2."),
        ("1.2.3", "1..4"),
        ("1.2.99999999999999999999", "1.2.99999999999999999998"),
        ("1.2.3", "1.2.\u0664"),  # a digit of another script
        ("\uff11.2.3", "\uff11.2.4"),
        ("1.2.3", "1,2,4"),
        ("0d1b2c3", "4e5f6a7"),  # two commits
        ("1.2.3", "1.2.4\0"),
        ("1.2.3", ""),
        ("", "1.2.4"),
    ],
)
def test_any_other_pair_of_versions_is_a_no(old: str, new: str) -> None:
    assert refused(message(entry("h11", None, new), text=bumps("h11", old, new)))
    assert refused(message(entry("h11", None, new), text=updates("h11", old, new)))


@pytest.mark.parametrize(
    "text",
    [
        "Bumps [h11](https://example.com/h11).",  # no versions at all
        bumps("h2"),  # the versions of another package
        updates("h2"),
        bumps("h11-extra"),
        updates("h1"),
        updates("H11"),
        updates("h11") + "\n\n" + updates("h11", "1.2.3", "1.2.5"),  # two stories
        bumps("h11") + "\n\n" + updates("h11", "1.2.2", "1.2.4"),
        updates("h11") + "\n\nUpdates `h11` to 1.2.4",  # one line of the two cannot be read
        # One line to this script; several to a reader that also cuts at rarer characters
        "See:\x0c" + updates("h11"),
        "See:\u2028" + updates("h11"),
        "See:\r" + updates("h11"),
        # Not the sentence and not the line, only words like theirs
        "  " + updates("h11"),
        "See: " + updates("h11"),
        "See: " + bumps("h11"),
        "Updates `h11` from 1.2.3 to 1.2.4 and more",
        "Updates `h11` to 1.2.4",
        "Updates h11 from 1.2.3 to 1.2.4",
        "updates `h11` from 1.2.3 to 1.2.4",
        "Removes `h11`",
        "Bumps [h11](https://example.com/h11) from 1.2.3 to 1.2.4",  # no full stop
        "Bumps [h11](https://example.com/h11) to 1.2.4.",
        "Bumps [h11](https://example.com/h11) from 1.2.3 to 1.2.4. More words.",
        bumps("h11") + " This release includes the previously tagged commit.",
        bumps("h11") + SECURITY_FIX[0] + SECURITY_FIX[0],
        "Bumps [h11](https://example.com/h11 x) from 1.2.3 to 1.2.4.",
        "Bumps `h11` from 1.2.3 to 1.2.4.",
        bumps("h11").replace("\n", "\r\n") + "\r",
    ],
)
def test_a_text_that_does_not_give_the_two_versions_once_is_a_no(text: str) -> None:
    assert refused(message(entry("h11", None), text=text))


def test_the_same_two_versions_told_twice_count_once() -> None:
    # Dependabot names a package once for each folder that pins it
    twice = updates("h11") + "\n\n" + updates("h11")
    listed = (entry("h11", None), entry("h11", None))
    assert judge(message(*listed, text=twice)) == (True, [GOOD.format(2)])
    assert judge(message(entry("h11", None), text=twice)) == (True, [GOOD.format(1)])


def test_the_versions_are_read_above_the_list_only() -> None:
    below = message(entry("h11", None), text="Bumps h11.") + "\n" + updates("h11") + "\n"
    assert refused(below)
    inside = message(entry("h11", None) + "\n" + updates("h11"), text="Bumps h11.")
    assert refused(inside)


@pytest.mark.parametrize(
    "broken",
    [
        lambda good: good.replace("updated-dependencies:\n", ""),
        lambda good: good.replace("updated-dependencies:", "updated-dependencies: "),
        lambda good: good.replace("...\n", ""),
        lambda good: good.replace("...\n", "....\n"),
        lambda good: good + good,  # two lists
        lambda good: good.replace("- dependency-name: h11", "-dependency-name: h11"),
        lambda good: good.replace("- dependency-name: h11", "- dependency-name:h11"),
        lambda good: good.replace("- dependency-name: h11", "- dependency-name: "),
        lambda good: good.replace("- dependency-name: h11", "- dependency-type: indirect"),
        lambda good: good.replace("  dependency-version", "    dependency-version"),
        lambda good: good.replace("  dependency-version", " dependency-version"),
        lambda good: good.replace("  dependency-version", "dependency-version"),
        lambda good: good.replace("  dependency-type: indirect", "  a word"),
        lambda good: good.replace("  dependency-type: indirect", ""),  # an empty line
        lambda good: good.replace("\n", "\r\n"),
        lambda good: good.replace("h11\n", "h11\0\n"),
    ],
)
def test_a_list_that_is_not_as_dependabot_writes_it_is_a_no(broken: Callable[[str], str]) -> None:
    good = message(entry("h11", None), text=bumps("h11"))
    assert judge(good).passed
    assert refused(broken(good))


def test_a_name_is_compared_letter_by_letter_and_is_not_a_pattern() -> None:
    assert refused(message(entry("a.b", None), text=updates("axb")))
    assert refused(message(entry("h.*", None), text=updates("h11")))
    assert judge(message(entry("a.b[c]", None), text=updates("a.b[c]"))).passed


@pytest.mark.parametrize("version", ["1.2.5", "1.2.3", "1.2.40", "", " 1.2.4", "1.2.4 ", None])
def test_the_list_and_the_text_must_name_the_same_new_version(version: str | None) -> None:
    assert refused(message(entry("h11", None, version), text=bumps("h11")))
    assert refused(message(entry("h11", None, version), text=updates("h11")))


def test_two_new_versions_in_the_list_for_one_package_is_a_no() -> None:
    listed = entry("h11", None) + "\n  dependency-version: 1.2.4"
    assert refused(message(listed, text=bumps("h11")))


def test_the_sentence_about_one_package_does_not_count_among_several() -> None:
    # "Bumps ... from A to B." is written for one package alone; among several each has a line
    both = message(entry("h11", None), entry("pyyaml", "patch"), text=bumps("h11"))
    assert refused(both)


def test_packages_with_and_without_a_kind_in_one_message() -> None:
    text = updates("pyyaml", "6.0.3", "6.0.4") + "\n\n" + updates("h11")
    both = message(entry("pyyaml", "patch", "6.0.4"), entry("h11", None), text=text)
    assert judge(both) == (True, [GOOD.format(2)])


def test_one_bigger_update_among_them_is_a_no_whichever_way_it_is_told() -> None:
    text = updates("pyyaml", "6.0.3", "6.1.0") + "\n\n" + updates("h11")
    by_kind = judge(message(entry("pyyaml", "minor", "6.1.0"), entry("h11", None), text=text))
    assert by_kind == (False, ["pyyaml: version-update:semver-minor"])

    text = updates("pyyaml", "6.0.3", "6.0.4") + "\n\n" + updates("h11", "1.2.3", "1.3.0")
    listed = (entry("pyyaml", "patch", "6.0.4"), entry("h11", None, "1.3.0"))
    by_versions = judge(message(*listed, text=text))
    assert by_versions == (False, ["h11: 1.2.3 to 1.3.0 is not a patch update"])


def test_every_problem_gets_its_own_line() -> None:
    text = updates("h11", "1.2.3", "2.0.0")
    result = run(message(entry("fastapi", "major"), entry("h11", None, "2.0.0"), text=text))
    assert (result.returncode, result.stdout) == (1, b"")
    assert result.stderr.decode().splitlines() == [
        "not a patch update: fastapi: version-update:semver-major",
        "not a patch update: h11: 1.2.3 to 2.0.0 is not a patch update",
    ]


def test_the_kind_in_the_list_decides_when_it_is_there() -> None:
    # The text may say what it likes: a package that has the line is judged by the line
    assert judge(message(entry("pyyaml", "patch"), text=bumps("pyyaml", "1.2.3", "9.0.0"))).passed
    assert refused(message(entry("pyyaml", "minor"), text=bumps("pyyaml")))


def test_the_shape_of_a_real_message_for_a_pulled_in_package() -> None:
    # As Dependabot wrote one for a security fix: no update-type, and links under the sentence
    text = (
        "build(deps): bump h11 from 0.16.0 to 0.16.1\n\n"
        "Bumps [h11](https://example.com/h11) from 0.16.0 to 0.16.1.\n"
        "- [Release notes](https://example.com/h11/releases)\n"
        "- [Changelog](https://example.com/h11/blob/main/CHANGELOG.md)\n"
        "- [Commits](https://example.com/h11/compare/v0.16.0...v0.16.1)\n\n"
        "---\nupdated-dependencies:\n- dependency-name: h11\n  dependency-version: 0.16.1\n"
        "  dependency-type: indirect\n...\n\nSigned-off-by: dependabot[bot]\n"
    )
    assert judge(text) == (True, [GOOD.format(1)])
    assert judge(text.replace("to 0.16.1.", "to 0.17.0.")) == (
        False,
        ["h11: 0.16.0 to 0.17.0 is not a patch update"],
    )
    assert judge(text.replace("version: 0.16.1", "version: 0.16.2")) == (
        False,
        ["h11: the text says 0.16.1, the list says 0.16.2"],
    )
    assert judge(text.replace("to 0.16.1.", "to 0.16.1.post1.")) == (
        False,
        ["h11: 0.16.0 to 0.16.1.post1 is not a pair of plain three-part versions"],
    )


def test_the_script_answers_with_its_exit_code_as_the_workflow_reads_it() -> None:
    yes = run(message(entry("h11", None), text=bumps("h11")))
    assert (yes.returncode, yes.stdout, yes.stderr) == (0, GOOD.format(1).encode() + b"\n", b"")
    for text in ("", "build(deps): Bump pyyaml\n", message(entry("h11", None))):
        no = run(text)
        assert (no.returncode, no.stdout) == (1, b"")
        assert no.stderr.startswith(b"not a patch update: ")


def test_bytes_that_are_no_text_are_a_no_and_not_an_error() -> None:
    good = message(entry("h11", None), text=bumps("h11")).encode()
    assert run(good).returncode == 0
    for sent in (
        good.replace(b"name: h11", b"name: h11\xff"),
        good.replace(b"to 1.2.4.", b"to 1.2.4\xff."),
        good.replace(b"updated-dependencies:", b"updated-dependencies:\x80"),
        b"\xff\xfe",
    ):
        result = run(sent)
        said = result.stderr.decode(errors="replace")
        assert (result.returncode, result.stdout) == (1, b"")
        assert said.startswith("not a patch update: ") and "Traceback" not in said


# Real messages of this repository.

# A security update of a package that only another package asks for: no update-type
INDIRECT = """build(deps): bump opentelemetry-api from 1.45.1 to 1.45.2

Bumps [opentelemetry-api](https://github.com/open-telemetry/opentelemetry-python) from 1.45.1 to 1.45.2.
- [Release notes](https://github.com/open-telemetry/opentelemetry-python/releases)
- [Changelog](https://github.com/open-telemetry/opentelemetry-python/blob/main/CHANGELOG.md)
- [Commits](https://github.com/open-telemetry/opentelemetry-python/compare/v1.45.1...v1.45.2)

---
updated-dependencies:
- dependency-name: opentelemetry-api
  dependency-version: 1.45.2
  dependency-type: indirect
...

Signed-off-by: dependabot[bot] <support@github.com>
"""  # noqa: E501


# Two patches and one minor update in one group
GROUP = """build(deps): bump the python group across 1 directory with 3 updates

Bumps the python group with 3 updates in the / directory: [fastapi](https://github.com/fastapi/fastapi), [uvicorn](https://github.com/Kludex/uvicorn) and [types-pyyaml](https://github.com/python/typeshed).


Updates `fastapi` from 0.165.1 to 0.165.2
- [Release notes](https://github.com/fastapi/fastapi/releases)
- [Commits](https://github.com/fastapi/fastapi/compare/0.165.1...0.165.2)

Updates `uvicorn` from 0.55.0 to 0.56.0
- [Release notes](https://github.com/Kludex/uvicorn/releases)
- [Changelog](https://github.com/Kludex/uvicorn/blob/main/CHANGELOG.md)
- [Commits](https://github.com/Kludex/uvicorn/compare/0.55.0...0.56.0)

Updates `types-pyyaml` from 6.0.12.20261122 to 6.0.12.20261206
- [Commits](https://github.com/python/typeshed/commits)

---
updated-dependencies:
- dependency-name: fastapi
  dependency-version: 0.165.2
  dependency-type: direct:production
  update-type: version-update:semver-patch
  dependency-group: python
- dependency-name: uvicorn
  dependency-version: 0.56.0
  dependency-type: direct:production
  update-type: version-update:semver-minor
  dependency-group: python
- dependency-name: types-pyyaml
  dependency-version: 6.0.12.20261206
  dependency-type: direct:development
  update-type: version-update:semver-patch
  dependency-group: python
...

Signed-off-by: dependabot[bot] <support@github.com>
"""  # noqa: E501


# The same package named once for each file that pins it, every one a patch
ALL_PATCHES = """build(deps): bump the images group across 2 directories with 1 update

Bumps the images group with 1 update in the / directory: astral/uv.
Bumps the images group with 1 update in the /compose directory: astral/uv.


Updates `astral/uv` from 0.13.12 to 0.13.13

Updates `astral/uv` from 0.13.12 to 0.13.13

---
updated-dependencies:
- dependency-name: astral/uv
  dependency-version: 0.13.13
  dependency-type: direct:production
  update-type: version-update:semver-patch
  dependency-group: images
- dependency-name: astral/uv
  dependency-version: 0.13.13
  dependency-type: direct:production
  update-type: version-update:semver-patch
  dependency-group: images
...

Signed-off-by: dependabot[bot] <support@github.com>
"""


def test_a_real_security_update_of_a_pulled_in_package_passes() -> None:
    assert judge(INDIRECT) == (True, [GOOD.format(1)])
    bigger = INDIRECT.replace("to 1.45.2.", "to 1.46.0.").replace(
        "version: 1.45.2", "version: 1.46.0"
    )
    assert judge(bigger) == (False, ["opentelemetry-api: 1.45.1 to 1.46.0 is not a patch update"])


def test_a_real_group_with_one_minor_update_is_a_no_and_names_it() -> None:
    assert judge(GROUP) == (False, ["uvicorn: version-update:semver-minor"])


def test_a_real_group_of_patches_passes() -> None:
    assert judge(ALL_PATCHES) == (True, [GOOD.format(2)])
