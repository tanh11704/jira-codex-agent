"""Split an epic into implementable issues: the planner proposes, a human edits and approves, then Jira gets them.

Nothing is written to Jira until the human approves. Each created issue gets the epic as parent and a "Blocks" link
from every issue it depends on, so the queue works through them in order (blocked issues wait for their blockers).
"""
from __future__ import annotations

import re

SPLIT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary", "tickets", "notes"],
    "properties": {
        "summary": {"type": "string", "description": "How the epic is split, in one or two sentences"},
        "tickets": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["ref", "summary", "description", "acceptance", "depends_on", "area"],
            "properties": {
                "ref": {"type": "string", "description": "T1, T2, ... in implementation order"},
                "summary": {"type": "string", "description": "Jira title: imperative, under 90 characters"},
                "description": {"type": "string", "description": (
                    "What to build and why, the scope boundary (what is NOT included) and pointers to the code it "
                    "touches; plain text, paragraphs separated by blank lines")},
                "acceptance": {"type": "array", "items": {"type": "string"},
                               "description": "Observable, testable acceptance criteria"},
                "depends_on": {"type": "array", "items": {"type": "string"},
                               "description": "refs of tickets that must be done first; empty when none"},
                "area": {"type": "string", "enum": ["frontend", "backend", "fullstack"]}}}},
        "notes": {"type": "array", "items": {"type": "string"},
                  "description": "Open questions, risks or assumptions for the human; empty when none"},
    },
}


def split_prompt(epic_key: str, summary: str, description: str, children: list[str], language: str) -> str:
    existing = '\n'.join(f'- {item}' for item in children) or '- (none)'
    return f"""You are the tech lead splitting a Jira epic into issues an autonomous coding agent can implement one at a time in this repository. Explore the repository read-only (project rules, specs, nearby code) only as much as needed to split it well. Do not modify any file.

Rules for the split:
- Each issue is a vertical slice that can be implemented, tested and reviewed on its own in a few hours, and leaves the product working.
- Order them so dependencies come first; list in depends_on only real prerequisites (an API the UI needs, a migration a service needs).
- Do not repeat work that the existing child issues below already cover.
- Write titles, descriptions and acceptance criteria in {language}. Acceptance criteria are observable and testable.
- Put open questions and risks in notes instead of guessing product decisions.

Epic {epic_key}: {summary}

Description:
{description or 'No description supplied.'}

Existing child issues:
{existing}
"""


def validate(tickets: list[dict]) -> list[dict]:
    """Clean an edited proposal: unique refs, dependencies only on kept earlier tickets, no cycles."""
    cleaned, seen = [], set()
    for index, ticket in enumerate(tickets, 1):
        if not ticket.get('include', True):
            continue
        ref = str(ticket.get('ref') or f'T{index}').strip()
        summary = str(ticket.get('summary') or '').strip()
        if not summary:
            raise ValueError(f'{ref} has no title')
        if ref in seen:
            raise ValueError(f'Duplicate ticket ref {ref}')
        depends = [str(item).strip() for item in ticket.get('depends_on') or [] if str(item).strip()]
        unknown = [item for item in depends if item not in seen]
        if unknown:
            raise ValueError(f"{ref} depends on {', '.join(unknown)}, which is not an earlier kept ticket")
        seen.add(ref)
        cleaned.append({'ref': ref, 'summary': summary[:250], 'description': str(ticket.get('description') or ''),
                        'acceptance': [str(item) for item in ticket.get('acceptance') or [] if str(item).strip()],
                        'depends_on': depends, 'area': ticket.get('area') or ''})
    if not cleaned:
        raise ValueError('No ticket selected')
    return cleaned


def description_text(ticket: dict, epic_key: str, refs: dict[str, str]) -> str:
    parts = [ticket['description'].strip()]
    if ticket['acceptance']:
        parts.append('Acceptance criteria:\n' + '\n'.join(f'- {item}' for item in ticket['acceptance']))
    if ticket['depends_on']:
        parts.append('Depends on: ' + ', '.join(refs.get(item, item) for item in ticket['depends_on']))
    parts.append(f'Split from {epic_key} by the Jira agent and approved by a human.')
    return '\n\n'.join(part for part in parts if part)


def project_key(issue_key: str) -> str:
    match = re.match(r'^([A-Z][A-Z0-9_]*)-\d+$', issue_key)
    if not match:
        raise ValueError(f'Not a Jira issue key: {issue_key}')
    return match.group(1)
