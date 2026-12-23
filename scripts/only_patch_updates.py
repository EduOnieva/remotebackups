"""Says whether every update in a Dependabot commit is a patch (1.2.3 -> 1.2.4).

Reads the commit message on stdin. Exit 0: every update is a patch. Exit 1: one is not, or
the message does not say. The workflow "Security updates" merges by itself only what passes
here, so whatever is unclear is a "no": a person looks at it.

Dependabot ends its message with a list, one entry per package:

    updated-dependencies:
    - dependency-name: pyyaml
      dependency-version: 6.0.4
      dependency-type: direct:production
      update-type: version-update:semver-patch
    ...

A package that only another package asks for (`dependency-type: indirect`) has no
`update-type`. For it the two versions in the message's text decide, and only a plain
three-part version whose last part grew counts.
"""

import re
import sys

PATCH = "version-update:semver-patch"
THREE_PARTS = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def listed(message: str) -> list[dict[str, str]] | None:
    """The entries of Dependabot's list; None when the list is missing or not as expected."""
    lines = message.splitlines()
    if "updated-dependencies:" not in lines:
        return None
    entries: list[dict[str, str]] = []
    for line in lines[lines.index("updated-dependencies:") + 1 :]:
        if line == "...":
            return entries
        if line.startswith("- "):
            entries.append({})
        elif not entries or not line.startswith("  "):
            return None
        key, colon, value = line[2:].partition(": ")
        if not colon:
            return None
        entries[-1][key] = value
    return None


def moved(message: str, name: str) -> set[tuple[str, str]]:
    """From which version to which the text says the package goes."""
    sentence = re.compile(
        rf"(?:Updates `{re.escape(name)}`|Bumps \[{re.escape(name)}\]\(\S+\))"
        r" from (\S+?) to (\S+?)\.?"
    )
    found = (sentence.fullmatch(line) for line in message.splitlines())
    return {(match[1], match[2]) for match in found if match}


def by_its_versions(message: str, entry: dict[str, str]) -> str | None:
    """Why this entry, which says no kind of update, is not a patch; None when it is one."""
    if entry.get("dependency-type") != "indirect":
        return "the message does not say what kind of update it is"
    moves = moved(message, entry["dependency-name"])
    if len(moves) != 1:
        return "the message does not say from which version to which"
    old, new = moves.pop()
    if new != entry.get("dependency-version"):
        return f"the text says {new}, the list says {entry.get('dependency-version')}"
    before, after = THREE_PARTS.fullmatch(old), THREE_PARTS.fullmatch(new)
    if before is None or after is None:
        return f"{old} to {new} is not a pair of plain three-part versions"
    same_line = before[1] == after[1] and before[2] == after[2]
    if not same_line or int(after[3]) <= int(before[3]):
        return f"{old} to {new} is more than a patch"
    return None


def verdict(message: str) -> tuple[bool, str]:
    entries = listed(message)
    if not entries:
        return False, "the message names no package"
    for entry in entries:
        name = entry.get("dependency-name")
        if not name:
            return False, "an entry of the list has no name"
        kind = entry.get("update-type")
        reason = by_its_versions(message, entry) if kind is None else None
        if kind is not None and kind != PATCH:
            reason = kind
        if reason:
            return False, f"{name}: {reason}"
    return True, f"{len(entries)} package(s), every one a patch update"


if __name__ == "__main__":
    passed, said = verdict(sys.stdin.read())
    print(
        said if passed else f"not a patch update: {said}", file=sys.stdout if passed else sys.stderr
    )
    sys.exit(0 if passed else 1)
