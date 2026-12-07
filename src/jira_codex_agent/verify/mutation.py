"""Mutation testing on the files a task changed: do its tests notice when the code is broken on purpose?

The project configures the command (it runs outside the agent's sandbox, like the local checks), with {files}
(space-separated, shell-quoted) or {files_comma} standing for the changed source files. The score is read from the
tool's output ("Mutation score: 81.25%", "81.25% mutation score", or mutmut's killed/survived counts).
"""
from __future__ import annotations

import re
import shlex

SOURCE = re.compile(r'\.(py|ts|tsx|js|jsx|mjs|cjs|java|kt|kts|go|rb|cs|php|swift|rs|scala|dart)$')
TEST = re.compile(r'(^|/)(tests?|__tests__|spec|specs|test_[^/]*|[^/]*_test\.[^/]*)(/|$)|\.(test|spec)\.[^/]+$|Tests?\.\w+$')
SCORE = (re.compile(r'mutation score of (\d+(?:\.\d+)?)', re.IGNORECASE),  # Stryker's final line
         re.compile(r'mutation score[^0-9]{0,20}(\d+(?:\.\d+)?)\s*%', re.IGNORECASE),
         re.compile(r'(\d+(?:\.\d+)?)\s*%\s*mutation score', re.IGNORECASE),
         re.compile(r'(?:^|\s)score[:\s]+(\d+(?:\.\d+)?)\s*%', re.IGNORECASE))
MUTMUT = re.compile(r'(\d+)\s*/\s*(\d+)\s+🎉\s*(\d+)\D+?(\d+)\D+?(\d+)\D+?(\d+)')


def source_files(files: list[str]) -> list[str]:
    """Changed code that is not itself a test."""
    return [name for name in files if SOURCE.search(name) and not TEST.search(name)]


def command(template: str, files: list[str]) -> str:
    return (template.replace('{files_comma}', shlex.quote(','.join(files)))
            .replace('{files}', ' '.join(shlex.quote(name) for name in files)))


def score(output: str) -> float | None:
    for pattern in SCORE:
        if match := pattern.search(output):
            return float(match.group(1))
    if match := MUTMUT.search(output):
        killed, survived = int(match.group(3)), int(match.group(6))
        total = killed + survived
        return round(100 * killed / total, 2) if total else None
    return None


def feedback(value: float | None, threshold: int, output: str) -> str:
    measured = f'{value:.1f}%' if value is not None else 'unknown'
    return f"""Mutation testing on the files you changed scored {measured}, below the project's {threshold}%: the tests do not notice when this code is broken on purpose. Surviving mutants (trimmed):
```
{output}
```
Add or sharpen assertions so these mutants are killed; never weaken production code to make it easier to test."""


def section(value: float | None, threshold: int, files: list[str], ok: bool) -> str:
    measured = f'{value:.1f}%' if value is not None else 'không đọc được điểm'
    target = f' (ngưỡng {threshold}%)' if threshold else ''
    state = 'đạt' if ok else 'dưới ngưỡng'
    return (f"## Mutation testing (automation)\nĐiểm: {measured}{target} — {state}, trên {len(files)} file: "
            + ', '.join(files[:8]) + (' …' if len(files) > 8 else ''))
