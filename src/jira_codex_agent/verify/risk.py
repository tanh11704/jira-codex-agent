"""How carefully a human should review a change, judged from the files it touches.

HIGH: authentication/authorization, tenant isolation, personal data, payments or database migrations; LOW: only text,
styles, translations or docs; MEDIUM otherwise. A project can add its own HIGH patterns. Weak acceptance evidence and
agent decisions marked HIGH raise the level too, so the human knows where to look first.
"""
from __future__ import annotations

import fnmatch
import re
import subprocess
from pathlib import Path

LEVELS = ('LOW', 'MEDIUM', 'HIGH')

# (reason, regex on the lower-cased path)
HIGH_AREAS = (
    ('database migration', re.compile(r'(^|/)(migrations?|db/migrate|flyway|liquibase|alembic)(/|$)|\.sql$|changelog.*\.(xml|ya?ml)$')),
    ('authentication / authorization', re.compile(r'auth|security|permission|polic(y|ies)|rbac|acl|login|logout|password|'
                                                  r'session|token|jwt|oauth|saml|sso|credential|role')),
    ('tenant isolation', re.compile(r'tenant|organi[sz]ation|workspace[-_]?member|membership')),
    ('personal data', re.compile(r'pii|privacy|gdpr|personal|profile|consent|encrypt|secret')),
    ('payments / billing', re.compile(r'payment|billing|invoice|checkout|subscription|refund|price|wallet')),
    ('infrastructure / CI', re.compile(r'(^|/)(\.github/workflows|docker-compose|dockerfile|k8s|helm|terraform|infra)(/|$|\.)')),
)
LOW_FILES = re.compile(r'\.(css|scss|sass|less|md|mdx|txt|rst|svg|png|jpe?g|webp|gif|ico)$|(^|/)(i18n|locales?|lang|translations?)/'
                       r'|(^|/)docs?/|\.(po|pot)$')


def changed_files(worktree: Path) -> list[str]:
    """Tracked files changed against HEAD plus untracked files, worktree-relative."""
    def git(*args: str) -> list[str]:
        try:
            output = subprocess.run(['git', *args], cwd=worktree, capture_output=True, text=True, timeout=30,
                                    check=True).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        return [line for line in output.splitlines() if line.strip()]
    files = git('diff', '--name-only', 'HEAD') + git('ls-files', '--others', '--exclude-standard')
    return sorted({name for name in files if not name.startswith('.ui-evidence/')})


def assess(files: list[str], extra_patterns: list[str] | None = None, *, raise_to: str | None = None,
           extra_reasons: list[str] | None = None) -> dict:
    """{level, reasons, files} for a set of changed files."""
    reasons: dict[str, list[str]] = {}
    for name in files:
        lowered = name.lower()
        # Styles, docs and translations never carry the risk their names suggest (design tokens, auth.md, ...).
        for reason, pattern in () if LOW_FILES.search(lowered) else HIGH_AREAS:
            if pattern.search(lowered):
                reasons.setdefault(reason, []).append(name)
        for pattern in extra_patterns or []:
            if fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(lowered, pattern.lower()):
                reasons.setdefault(f'project rule {pattern}', []).append(name)
    if reasons:
        level = 'HIGH'
    elif files and all(LOW_FILES.search(name.lower()) for name in files):
        level = 'LOW'
    else:
        level = 'MEDIUM'
    listed = [f"{reason}: {', '.join(sorted(set(paths))[:3])}" + (' …' if len(set(paths)) > 3 else '')
              for reason, paths in reasons.items()]
    listed += extra_reasons or []
    if raise_to and LEVELS.index(raise_to) > LEVELS.index(level):
        level = raise_to
    if not files:
        listed.append('no changed files found')
    return {'level': level, 'reasons': listed, 'files': len(files)}
