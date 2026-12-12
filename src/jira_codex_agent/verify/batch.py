"""Acceptance test commands for the same Maven module, run as one invocation.

Each `./mvnw -Dtest=… test` pays again for Maven, the JVM, compilation and the Spring context, which takes far longer
than the test itself: eleven criteria run one by one, on the change and on the base commit, took half an hour. Commands
that differ only in their -Dtest selection are merged into one run, and Surefire's XML reports say which selected test
passed. When a report cannot settle a command, the caller runs that command on its own as before.
"""
from __future__ import annotations

import fnmatch
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

MAVEN = re.compile(r'^(?:cd\s+(?P<dir>[\w./-]+)\s*&&\s*)?(?P<rest>(?:\./mvnw|mvnw|mvn)\s.*)$', re.DOTALL)
SHELL = re.compile(r'[;&|`$<>\n\\]')  # anything beyond one plain command
TEST_FLAG = '-Dtest='
METHOD = re.compile(r'^[\w$]+')
REPORTS = ('target/surefire-reports', '*/target/surefire-reports')


@dataclass
class Selector:
    cls: str  # class name or pattern, simple or fully qualified
    methods: list[str] | None  # method names or patterns; None selects the whole class


@dataclass
class Member:
    command: str
    selectors: list[Selector]


@dataclass
class Group:
    directory: str  # relative to the working directory the commands run in
    command: str
    members: list[Member] = field(default_factory=list)


def parse(command: str) -> tuple[tuple, list[str], list[Selector]] | None:
    """(merge key, tokens, selectors) of a plain `[cd dir &&] mvn … -Dtest=…` command, or None for anything else."""
    match = MAVEN.match(command.strip())
    if not match or SHELL.search(match['rest']):
        return None
    try:
        tokens = shlex.split(match['rest'])
    except ValueError:
        return None
    specs = [token for token in tokens if token.startswith(TEST_FLAG)]
    if len(specs) != 1:
        return None
    spec = specs[0][len(TEST_FLAG):]
    if not spec or any(mark in spec for mark in '!%[]'):  # exclusions and regex selections are left alone
        return None
    selectors = []
    for entry in spec.split(','):
        cls, _, methods = entry.partition('#')
        if not cls or (methods == '' and '#' in entry):
            return None
        selectors.append(Selector(cls, [name for name in methods.split('+') if name] if methods else None))
    key = (match['dir'] or '.', tuple(token for token in tokens if not token.startswith(TEST_FLAG)))
    return key, tokens, selectors


def plan(commands: list[str]) -> tuple[list[Group], list[str]]:
    """Merged runs for commands that share a module and flags, and the commands left to run one by one."""
    parsed: dict[tuple, list[tuple[str, list[str], list[Selector]]]] = {}
    singles = []
    for command in dict.fromkeys(commands):
        if (result := parse(command)) is None:
            singles.append(command)
        else:
            key, tokens, selectors = result
            parsed.setdefault(key, []).append((command, tokens, selectors))
    groups = []
    for (directory, _), entries in parsed.items():
        if len(entries) < 2:
            singles.extend(command for command, _, _ in entries)
            continue
        merged: dict[str, list[str] | None] = {}
        for _, _, selectors in entries:
            for selector in selectors:
                if selector.methods is None or merged.get(selector.cls, []) is None:
                    merged[selector.cls] = None
                else:
                    merged[selector.cls] = list(dict.fromkeys([*merged.get(selector.cls, []), *selector.methods]))
        spec = ','.join(cls if methods is None else f"{cls}#{'+'.join(methods)}" for cls, methods in merged.items())
        tokens = [TEST_FLAG + spec if token.startswith(TEST_FLAG) else token for token in entries[0][1]]
        prefix = f'cd {shlex.quote(directory)} && ' if directory != '.' else ''
        groups.append(Group(directory, prefix + shlex.join(tokens),
                            [Member(command, selectors) for command, _, selectors in entries]))
    return groups, singles


def outcomes(root: Path, since: float) -> dict[tuple[str, str], bool]:
    """(class, method) → passed, from the Surefire reports under root written at or after since."""
    results: dict[tuple[str, str], bool] = {}
    for pattern in REPORTS:
        for path in root.glob(f'{pattern}/TEST-*.xml'):
            try:
                if path.stat().st_mtime < since:
                    continue
                tree = ElementTree.parse(path)
            except (OSError, ElementTree.ParseError):
                continue
            for case in tree.iter('testcase'):
                name = METHOD.match(case.get('name') or '')
                if not name:
                    continue
                passed = not any(child.tag in ('failure', 'error', 'skipped') for child in case)
                key = (case.get('classname') or '', name.group(0))
                results[key] = results.get(key, True) and passed  # a parameterized test passes when every case does
    return results


def _class_matches(pattern: str, classname: str) -> bool:
    simple = classname.rsplit('.', 1)[-1]
    return any(fnmatch.fnmatchcase(name, pattern) for name in (classname, simple, simple.split('$', 1)[0]))


def verdict(member: Member, results: dict[tuple[str, str], bool]) -> bool | None:
    """Whether every test the command selects passed; None when the reports do not show all of them."""
    for selector in member.selectors:
        cases = {(cls, name): ok for (cls, name), ok in results.items() if _class_matches(selector.cls, cls)}
        if selector.methods is None:
            found = list(cases.values())
            if not found:
                return None
        else:
            found = []
            for method in selector.methods:
                hits = [ok for (_, name), ok in cases.items() if fnmatch.fnmatchcase(name, method)]
                if not hits:
                    return None
                found.extend(hits)
        if not all(found):
            return False
    return True
