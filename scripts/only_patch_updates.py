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

An entry that has the line `update-type` is judged by it. Some entries do not have it: a
package that only another package asks for (`dependency-type: indirect`) is one case. Such
an entry is judged by the two versions the text above the list gives for that package:

    Updates `h11` from 0.16.0 to 0.16.1                         (several packages, or a group)
    Bumps [h11](https://github.com/python-hyper/h11) from 0.16.0 to 0.16.1.      (one package)

Both versions must be three plain numbers, the first two the same and the last one bigger,
and the new one must be the entry's own `dependency-version`.

Only the standard library, and nothing newer than Python 3.12: the workflow runs this file
with the Python of its runner, not with the project's.
"""

import re
import sys

PATCH = "version-update:semver-patch"
HEAD, END = "updated-dependencies:", "..."
KEY = re.compile(r"[a-z][a-z-]*")
# Three numbers written with 0 to 9 and nothing else: no "v", no "rc1", no fourth part, and
# no leading zero (is 1.2.08 before or after 1.2.8?)
NUMBER = r"(0|[1-9][0-9]*)"
PLAIN = re.compile(rf"{NUMBER}\.{NUMBER}\.{NUMBER}")

FROM_TO = r"from (\S+) to (\S+)"
# Dependabot's source has these two endings for the sentence about one package
SECURITY_FIX = r"(?: \*\*This update includes (?:a security fix|security fixes)\.\*\*)?"
UPDATES = re.compile(FROM_TO)
BUMPS_LINKED = re.compile(rf"\S+\) {FROM_TO}\.{SECURITY_FIX}")
BUMPS_BARE = re.compile(rf"{FROM_TO}\.{SECURITY_FIX}")


def listed(lines: list[str]) -> list[dict[str, str]] | None:
    """The entries of Dependabot's list; None when the list is missing or not as expected."""
    if lines.count(HEAD) != 1:
        return None
    entries: list[dict[str, str]] = []
    for line in lines[lines.index(HEAD) + 1 :]:
        if line == END:
            return entries
        if line.startswith("- "):
            entries.append({})
        elif not entries or not line.startswith("  "):
            return None
        key, colon, value = line[2:].partition(": ")
        if not colon or not KEY.fullmatch(key) or key in entries[-1]:
            return None
        entries[-1][key] = value
    return None


def moves(text: list[str], name: str, alone: bool) -> set[tuple[str, str]] | None:
    """From which version to which the text says the package goes.

    None when a line about the package is not written as Dependabot writes it. The sentence
    "Bumps ... from A to B." is about one package: it is read only when the list names one.
    """
    forms = [(f"Updates `{name}` ", UPDATES)]
    if alone:
        forms += [(f"Bumps [{name}](", BUMPS_LINKED), (f"Bumps {name} ", BUMPS_BARE)]
    found: set[tuple[str, str]] = set()
    for line in text:
        for start, rest in forms:
            if not line.startswith(start):
                continue
            match = rest.fullmatch(line[len(start) :])
            if match is None:
                return None
            found.add((match[1], match[2]))
    return found


def by_its_versions(text: list[str], entry: dict[str, str], alone: bool) -> str | None:
    """Why this entry, which says no kind of update, is not a patch; None when it is one."""
    found = moves(text, entry["dependency-name"], alone)
    if found is None or len(found) != 1:
        return "no kind of update in the list, and the text does not give its two versions once"
    old, new = found.pop()
    before, after = PLAIN.fullmatch(old), PLAIN.fullmatch(new)
    if before is None or after is None:
        return f"{old} to {new} is not a pair of plain three-part versions"
    same_line = before[1] == after[1] and before[2] == after[2]
    if not same_line or int(after[3]) <= int(before[3]):
        return f"{old} to {new} is not a patch update"
    if new != entry.get("dependency-version"):
        return f"the text says {new}, the list says {entry.get('dependency-version')}"
    return None


def verdict(message: str) -> tuple[bool, list[str]]:
    """Whether every update is a patch, and what to say: the one good line, or every reason."""
    # At the line feed only: splitlines() also cuts at a handful of rare characters
    lines = message.split("\n")
    entries = listed(lines)
    if not entries:
        return False, ["the message names no package"]
    text = lines[: lines.index(HEAD)]
    reasons: list[str] = []
    for entry in entries:
        name = entry.get("dependency-name")
        if not name:
            reasons.append("an entry of the list has no name")
            continue
        kind = entry.get("update-type")
        reason = by_its_versions(text, entry, len(entries) == 1) if kind is None else None
        if kind is not None and kind != PATCH:
            reason = kind
        if reason:
            reasons.append(f"{name}: {reason}")
    if reasons:
        return False, reasons
    return True, [f"{len(entries)} package(s), every one a patch update"]


def main() -> int:
    # Bytes that are no UTF-8 become a sign that no line here may hold, not an error
    passed, said = verdict(sys.stdin.buffer.read().decode("utf-8", errors="replace"))
    for line in said:
        if passed:
            sys.stdout.write(f"{line}\n")
        else:
            sys.stderr.write(f"not a patch update: {line}\n")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
