from __future__ import annotations

import json
import re

from jira_codex_agent.verify.ui_capture import CAPTURE_SCHEMA

STATUSES = ("COMPLETED", "PARTIAL", "BLOCKED_BRANCH", "BLOCKED_DEPENDENCY", "NEEDS_HUMAN_REVIEW")

# Passed to turn/start as outputSchema so the final message is machine-readable.
REPORT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["status", "summary", "blockers", "questions", "sandbox_blocked_only", "tests", "acceptance",
                 "screenshots", "images", "ui_captures", "branch", "report"],
    "properties": {
        "status": {"type": "string", "enum": list(STATUSES)},
        "summary": {"type": "string", "description": "One or two sentences on the resulting behaviour"},
        "blockers": {"type": "array", "items": {"type": "string"},
                     "description": "Why the work is not COMPLETED; empty when COMPLETED"},
        "questions": {"type": "array", "description": "Decisions only a human can make; empty when none", "items": {
            "type": "object", "additionalProperties": False, "required": ["id", "question", "context", "options"],
            "properties": {"id": {"type": "string", "description": "Short stable identifier, e.g. q1"},
                           "question": {"type": "string", "description": "One decision, answerable on its own"},
                           "context": {"type": "string", "description": "Why it matters and what you found"},
                           "options": {"type": "array", "items": {"type": "string"},
                                       "description": "Concrete choices you would accept; empty for free text"}}}},
        "sandbox_blocked_only": {"type": "boolean", "description": (
            "true only when the implementation is complete and the sole reason it is not COMPLETED is checks your "
            "sandbox cannot run (Docker/Testcontainers, sockets, network); the automation then runs its local checks "
            "outside the sandbox")},
        "tests": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["command", "result"],
            "properties": {"command": {"type": "string"},
                           "result": {"type": "string", "enum": ["PASS", "FAIL", "BLOCKED"]}}}},
        "acceptance": {"type": "array", "description": (
            "One item per acceptance criterion (the plan's, else those you derived from the issue): the automated "
            "tests that prove it. The automation reruns each command here and on the base commit with your test "
            "files copied in; it must pass here and fail there"), "items": {
            "type": "object", "additionalProperties": False, "required": ["id", "criterion", "tests", "command", "note"],
            "properties": {
                "id": {"type": "string", "description": "The criterion id, e.g. AC1"},
                "criterion": {"type": "string"},
                "tests": {"type": "array", "items": {"type": "string"},
                          "description": "Worktree-relative test files that cover it"},
                "command": {"type": "string", "description": (
                    "A narrow shell command that runs only those tests from the worktree root, e.g. "
                    "npx vitest run src/x.test.ts or ./mvnw -q test -Dtest=XTest; empty when not testable")},
                "note": {"type": "string", "description": "Why it has no automated test, else empty"}}}},
        "screenshots": {"type": "array", "items": {"type": "string"},
                        "description": "Worktree-relative PNG paths under .ui-evidence/ of changed screens; empty when no UI changed"},
        "images": {"type": "array", "description": "Every image slot in changed UI; empty when none", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["placement", "purpose", "source", "path", "aspect_ratio", "url", "license", "prompt"],
            "properties": {"placement": {"type": "string", "description": "Screen and component, e.g. StudentHome hero"},
                           "purpose": {"type": "string"},
                           "source": {"type": "string", "enum": ["repository", "web", "generate"]},
                           "path": {"type": "string", "description": "Repository path the code loads the image from"},
                           "aspect_ratio": {"type": "string", "description": "e.g. 16:9, 1:1, 4:3"},
                           "url": {"type": "string", "description": "Verified source URL of a web image, else empty"},
                           "license": {"type": "string", "description": "License of a web image, else empty"},
                           "prompt": {"type": "string",
                                      "description": "English image-generation prompt when source is generate, else empty"}}}},
        "ui_captures": CAPTURE_SCHEMA,
        "branch": {"type": "string"},
        "report": {"type": "string", "description": "The full human handoff report in the report language"},
    },
}


def output_contract(approval_timeout: int, language: str = "Vietnamese") -> str:
    wait = (f"Approval requests not answered within {max(1, approval_timeout // 60)} minutes are declined automatically. "
            if approval_timeout else "")
    return f"""UNATTENDED MODE AND OUTPUT CONTRACT (enforced by the automation)
No human is watching this run. {wait}Prefer actions that work inside the workspace sandbox. If an essential action is declined or unavailable, do not loop or retry it; stop and report, naming the declined request in "blockers". A human can allow it and resume this session.
Your final message must be JSON matching the provided output schema. Put the complete human report (in {language}, following the FINAL REPORT format) in "report".
When a product, security or scope decision is missing, ask it in "questions": one decision per item, written in {language}, with the context you found and the concrete options you would accept. A human answers them later and you resume this same session and worktree, so leave the work in a resumable state.
Write "summary", "blockers", "questions" and the report in {language}.
Fill "acceptance": prove every acceptance criterion with a focused automated test that fails without your change, and give a narrow command that runs just those tests. The automation runs each command (only commands matching the project's approved patterns) here and on the base commit with your test files copied in: it must pass here and fail there, otherwise the test does not prove the criterion.
"blockers" lists only what a human or another issue must provide. Never put there: checks your sandbox could not run (mark them BLOCKED in "tests"; the automation reruns its local checks outside the sandbox), screenshots of UI you did not change in this run, or test flakiness outside your change. When an acceptance criterion needs a module or service that does not exist yet and no Jira link names the issue that builds it, do not stop at PARTIAL: ask in "questions" whether to deliver it now behind an interface or stub, or to defer that criterion to a follow-up issue. When a linked unfinished issue provides it, use BLOCKED_DEPENDENCY.
"status" is COMPLETED only when the implementation and relevant executable checks are complete. Use BLOCKED_DEPENDENCY when the work needs another unfinished issue, BLOCKED_BRANCH for branch/worktree problems, NEEDS_HUMAN_REVIEW for missing product/security decisions, otherwise PARTIAL. Any status other than COMPLETED sends the task to the human queue and the automation moves on to the next issue."""


def parse_report(message: str) -> dict | None:
    """Read Codex's final report; tolerate prose around JSON and the older text format."""
    candidates = [message]
    if (start := message.find("{")) >= 0 and (end := message.rfind("}")) > start:
        candidates.append(message[start:end + 1])
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("status") in STATUSES:
            data.setdefault("questions", [])  # reports written before questions existed
            data.setdefault("sandbox_blocked_only", False)
            data.setdefault("screenshots", [])
            data.setdefault("images", [])
            data.setdefault("ui_captures", [])
            data.setdefault("acceptance", [])
            return data
    match = re.search(r"Status:\s*\**\s*([A-Z_]+)", message)
    if match and match.group(1) in STATUSES:
        return {"status": match.group(1), "summary": "", "blockers": [], "questions": [], "tests": [], "acceptance": [], "screenshots": [], "images": [], "ui_captures": [], "branch": "",
                "report": message}
    return None
