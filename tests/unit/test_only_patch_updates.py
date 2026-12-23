"""The script that decides which Dependabot update may merge by itself.

The messages are real ones of this repository: Dependabot wrote them for its pull requests
1, 18 and 19. The one of 18 is shortened: it named the same image four times.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "only_patch_updates.py"
_spec = importlib.util.spec_from_file_location("only_patch_updates", SCRIPT)
assert _spec is not None and _spec.loader is not None
only_patch_updates = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(only_patch_updates)
verdict = only_patch_updates.verdict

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


def test_a_message_whose_every_update_is_a_patch_passes() -> None:
    assert verdict(ALL_PATCHES) == (True, "2 package(s), every one a patch update")


def test_one_minor_update_among_patches_is_a_no_and_is_named() -> None:
    assert verdict(GROUP) == (False, "uvicorn: version-update:semver-minor")


def test_a_package_another_package_asks_for_is_judged_by_its_two_versions() -> None:
    assert verdict(INDIRECT) == (True, "1 package(s), every one a patch update")


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        ("1.45.1", "1.46.0", "1.45.1 to 1.46.0 is more than a patch"),
        ("1.45.1", "2.0.0", "1.45.1 to 2.0.0 is more than a patch"),
        ("1.45.2", "1.45.1", "1.45.2 to 1.45.1 is more than a patch"),
        ("1.45", "1.45.1", "1.45 to 1.45.1 is not a pair of plain three-part versions"),
        ("1.45.1", "1.45.2rc1", "1.45.1 to 1.45.2rc1 is not a pair of plain three-part versions"),
    ],
)
def test_such_a_package_passes_only_as_a_plain_patch(old: str, new: str, why: str) -> None:
    # Through a marker, so that swapping the two versions does not undo itself
    message = INDIRECT.replace("1.45.1", "<old>").replace("1.45.2", new).replace("<old>", old)
    assert verdict(message) == (False, f"opentelemetry-api: {why}")


def test_whatever_is_unclear_is_a_no() -> None:
    no_list = INDIRECT.split("---")[0]
    assert verdict(no_list) == (False, "the message names no package")
    assert verdict("") == (False, "the message names no package")
    never_ends = INDIRECT.replace("...\n", "")
    assert verdict(never_ends) == (False, "the message names no package")

    direct = INDIRECT.replace("dependency-type: indirect", "dependency-type: direct:production")
    assert verdict(direct) == (
        False,
        "opentelemetry-api: the message does not say what kind of update it is",
    )
    no_sentence = INDIRECT.replace("Bumps [opentelemetry-api]", "Something about [it]")
    assert verdict(no_sentence) == (
        False,
        "opentelemetry-api: the message does not say from which version to which",
    )
    two_stories = INDIRECT.replace(
        "\n---", "\nUpdates `opentelemetry-api` from 1.45.1 to 1.45.3\n\n---"
    )
    assert verdict(two_stories) == (
        False,
        "opentelemetry-api: the message does not say from which version to which",
    )
    other_version = INDIRECT.replace("dependency-version: 1.45.2", "dependency-version: 1.45.9")
    assert verdict(other_version) == (
        False,
        "opentelemetry-api: the text says 1.45.2, the list says 1.45.9",
    )


def test_the_script_answers_with_its_exit_code_as_the_workflow_reads_it() -> None:
    def run(message: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT)],
            input=message,
            capture_output=True,
            text=True,
            check=False,
        )

    yes, no = run(INDIRECT), run(GROUP)
    assert (yes.returncode, yes.stdout) == (0, "1 package(s), every one a patch update\n")
    assert (no.returncode, no.stdout) == (1, "")
    assert no.stderr == "not a patch update: uvicorn: version-update:semver-minor\n"
