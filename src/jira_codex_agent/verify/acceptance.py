"""Acceptance criteria proven by tests: each criterion's test must pass on the change and fail on the base commit.

A test that also passes on the base commit (with the new test files copied in) does not show the change made a
difference. The commands come from the agent's report, so the daemon only runs those matching the project's approved
command patterns: they run outside the agent's sandbox.
"""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from jira_codex_agent.codex.app_server import auto_approved

PROVEN = 'PROVEN'  # passes on the change, fails on the base commit
PASSES = 'PASSES'  # passes on the change; the base commit could not be checked
PASSES_ON_BASE = 'PASSES_ON_BASE'  # passes on both: the test does not detect the change
FAILS = 'FAILS'  # fails on the change
UNTESTED = 'UNTESTED'  # no command given
NOT_RUN = 'NOT_RUN'  # command outside the project's approved patterns
WEAK = (PASSES_ON_BASE, UNTESTED)
LABELS = {PROVEN: 'đạt (fail trên base, pass trên thay đổi)', PASSES: 'pass (chưa so được với base)',
          PASSES_ON_BASE: 'yếu: test pass cả trên base', FAILS: 'FAIL trên thay đổi',
          UNTESTED: 'chưa có test tự động', NOT_RUN: 'không chạy: lệnh ngoài danh sách được duyệt'}


def items(report: dict, criteria: list[dict]) -> list[dict]:
    """The report's acceptance items, plus a criterion the plan named that the report left out."""
    reported = [dict(item) for item in report.get('acceptance') or [] if isinstance(item, dict)]
    known = {str(item.get('id')) for item in reported}
    for criterion in criteria:
        if str(criterion.get('id')) not in known:
            reported.append({'id': criterion.get('id'), 'criterion': criterion.get('criterion', ''), 'tests': [],
                             'command': '', 'note': 'not addressed in the report'})
    return reported


def runnable(item: dict, patterns: list[str]) -> bool:
    return bool(item.get('command', '').strip()) and auto_approved(item['command'].strip(), patterns)


def test_files(worktree: Path, evidence: list[dict]) -> list[str]:
    """Worktree-relative test files the items name that exist inside the worktree."""
    root = worktree.resolve()
    files = set()
    for item in evidence:
        for name in item.get('tests') or []:
            path = (root / str(name).lstrip('/')).resolve()
            if path.is_relative_to(root) and path.is_file():
                files.add(str(path.relative_to(root)))
    return sorted(files)


def digest(worktree: Path, files: list[str]) -> str:
    """A fingerprint of the test files copied onto the base: while it holds, results there cannot change."""
    hasher = hashlib.sha256()
    for name in sorted(files):
        hasher.update(name.encode() + b'\0')
        try:
            hasher.update((worktree / name).read_bytes())
        except OSError:
            hasher.update(b'missing')
        hasher.update(b'\0')
    return hasher.hexdigest()[:16]


def copy_tests(worktree: Path, base: Path, files: list[str]) -> None:
    for name in files:
        target = base / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(worktree / name, target)


def feedback(evidence: list[dict], outputs: dict[str, str]) -> str:
    lines = []
    for item in evidence:
        status = item.get('status')
        if status == FAILS:
            lines.append(f"- {item.get('id')} {item.get('criterion')}: `{item.get('command')}` FAILS on your change:\n"
                         f"```\n{outputs.get(item.get('command', ''), '')}\n```")
        elif status == PASSES_ON_BASE:
            lines.append(f"- {item.get('id')} {item.get('criterion')}: `{item.get('command')}` also PASSES on the base "
                         'commit with your test files copied in, so it does not prove this criterion. Make the test '
                         'assert the new behaviour.')
        elif status == UNTESTED:
            lines.append(f"- {item.get('id')} {item.get('criterion')}: no automated test"
                         + (f" ({item['note']})" if item.get('note') else '') + '. Add one unless it truly cannot be '
                         'automated; then say why in "note".')
        elif status == NOT_RUN:
            lines.append(f"- {item.get('id')}: `{item.get('command')}` is not an approved command for this project; use "
                         'the project\'s usual test runner invocation.')
    return 'The automation checked your acceptance evidence:\n' + '\n'.join(lines)


def fix_prompt(text: str, contract: str) -> str:
    return f"""{text}

Fix the tests or the implementation (never weaken a test to make it pass), keep changes uncommitted, update "acceptance" in your report and follow the same rules as before. Do not run the full suite yourself.

{contract}
"""


def section(evidence: list[dict]) -> str:
    rows = '\n'.join(f"- **{item.get('id')}** {item.get('criterion', '')}: {LABELS.get(item.get('status'), item.get('status'))}"
                     + (f" — `{item.get('command')}`" if item.get('command') else '')
                     + (f" ({item.get('note')})" if item.get('note') else '')
                     for item in evidence)
    return f"## Bằng chứng acceptance criteria (automation)\n{rows}"
