from __future__ import annotations

import asyncio
import json
import logging
import fcntl
from logging.handlers import RotatingFileHandler
from pathlib import Path

from jira_codex_agent.antigravity.runner import AntigravityRunner
from jira_codex_agent.claude.quota import ClaudeQuotaReader
from jira_codex_agent.claude.runner import ClaudeRunner
from jira_codex_agent.codex.quota import QuotaReader
from jira_codex_agent.codex.runner import CodexRunner
from jira_codex_agent.config import Settings
from jira_codex_agent.git.worktree import WorktreeManager
from jira_codex_agent.jira.client import JiraClient
from jira_codex_agent.macos import Notifier, SleepGuard
from jira_codex_agent.projects import ProjectStore
from jira_codex_agent.scheduler.orchestrator import Orchestrator
from jira_codex_agent.storage.database import Database, TaskState


def configure_logging(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=5_000_000, backupCount=3)
    logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class ControlServer:
    def __init__(self, path: Path, database: Database, orchestrator: Orchestrator | None = None) -> None:
        self.path = path
        self.database = database
        self.orchestrator = orchestrator

    async def start(self) -> asyncio.AbstractServer:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.unlink(missing_ok=True)
        server = await asyncio.start_unix_server(self._handle, path=self.path)
        self.path.chmod(0o600)
        return server

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = json.loads(await reader.readline())
            command = request.get("command")
            if command == "status":
                coding = self.database.list_tasks(TaskState.CODING)
                response = {"running": True, "paused": self.database.is_paused(), "current": coding[0] if coding else None}
            elif command == 'projects':
                store = self.orchestrator.projects if self.orchestrator else None
                if store is None:
                    raise ValueError('Projects unavailable')
                projects = store.list()
                counts: dict[str, dict[str, int]] = {}
                for task in self.database.list_tasks():
                    states = counts.setdefault(task.get('project') or '', {})
                    states[task['state']] = states.get(task['state'], 0) + 1
                response = {'projects': [{**project.model_dump(mode='json'), 'title': project.title,
                                          'tasks': counts.get(project.id, {})} for project in projects],
                            'errors': store.errors, 'path': str(store.root)}
            elif command == "tasks":
                # Large per-task blobs are served by task:<key> only.
                response = {"tasks": [{k: v for k, v in row.items() if k not in ('prompt', 'progress', 'result')}
                                      for row in self.database.list_tasks()]}
            elif command.startswith('task:'):
                task = self.database.get_task(command.split(':', 1)[1])
                if not task:
                    raise ValueError('Task not found')
                response = {'task': task}
            elif command in ('quota', 'quota_cached'):
                if not self.orchestrator:
                    raise ValueError('Quota reader unavailable')
                quota = self.orchestrator.quota
                if command == 'quota':
                    snapshot = await quota.read(force=True)
                    self.orchestrator.wake_event.set()
                else:
                    snapshot = quota.cached
                settings = self.orchestrator.settings
                response = {'snapshot': snapshot.model_dump(mode='json') if snapshot else None,
                            'checkedAt': quota.checked_at.isoformat() if quota.checked_at else None,
                            'fiveHourThreshold': settings.quota_remaining_threshold,
                            'weeklyThreshold': settings.quota_weekly_remaining_threshold}
                if claude_quota := getattr(self.orchestrator, 'claude_quota', None):
                    # The daemon only reads Claude usage before a pass, so fill an empty cache once for the UI.
                    claude = await claude_quota.read(force=command == 'quota' or claude_quota.cached is None)
                    response['claude'] = {
                        'snapshot': claude.model_dump(mode='json') if claude else None,
                        'checkedAt': claude_quota.checked_at.isoformat() if claude_quota.checked_at else None,
                        'fiveHourThreshold': settings.claude_quota_remaining_threshold,
                        'weeklyThreshold': settings.claude_quota_weekly_remaining_threshold}
            elif command == 'approvals':
                runner = self.orchestrator.runner if self.orchestrator else None
                response = {'approvals': list(runner.approvals.values()) if runner else []}
            elif command.startswith('approval:'):
                if not self.orchestrator:
                    raise ValueError('Approval handling unavailable')
                _, token, decision = command.split(':', 2)
                self.orchestrator.runner.answer_approval(token, decision)
                response = {'paused': self.database.is_paused()}
            elif command.startswith('logs:'):
                _, key, cursor = command.split(':', 2)
                response = {'events': self.database.events(key, max(0, int(cursor)))}
            elif command == 'fetch_jira':
                if not self.orchestrator:
                    raise ValueError('Jira synchronization unavailable')
                issues = await self.orchestrator.sync_jira()
                response = {'count': len(issues), 'errors': self.orchestrator.sync_errors}
            elif command == 'stop':
                if not self.orchestrator:
                    raise ValueError('Daemon stop unavailable')
                asyncio.get_running_loop().call_later(0.2, self.orchestrator.stop)
                response = {'paused': self.database.is_paused()}
            elif command in {"pause", "resume"}:
                self.database.set_paused(command == "pause")
                response = {"paused": self.database.is_paused()}
                if self.orchestrator:
                    self.orchestrator.wake_event.set()
            elif command.startswith('discard:'):
                # discard:<key>:<retry|skip|delete>; an optional "note" guides the retry.
                if not self.orchestrator:
                    raise ValueError('Discard unavailable')
                _, key, mode = command.split(':', 2)
                deleted = await self.orchestrator.discard(key, mode, request.get('note'))
                response = {'paused': self.database.is_paused(), 'deletedBranches': deleted}
            elif command.startswith('unskip:'):
                key = command.split(':', 1)[1]
                task = self.database.get_task(key)
                if not task or task['state'] != 'skipped':
                    raise ValueError('Task is not skipped')
                self.database.update_task(key, TaskState.QUEUED)
                if self.orchestrator:
                    self.orchestrator.wake_event.set()
                response = {'paused': self.database.is_paused()}
            elif command.startswith('clear_logs:'):
                self.database.clear_events(command.split(':', 1)[1])
                response = {'paused': self.database.is_paused()}
            elif command == 'prune_history':
                retention = self.orchestrator.settings.history_retention_days if self.orchestrator else 30
                response = {'removed': self.database.prune(retention)}
            elif command.startswith('answer:'):
                # answer:<key>; "answer" holds JSON {answers: [{id, question, answer}], note, allow: [index]}.
                if not self.orchestrator:
                    raise ValueError('Answering unavailable')
                payload = json.loads(request.get('answer') or '{}')
                self.orchestrator.answer(command.split(':', 1)[1], payload.get('answers') or [], payload.get('note'),
                                         [int(index) for index in payload.get('allow') or []])
                response = {'accepted': True, 'paused': self.database.is_paused()}
            elif command.startswith('decide:'):
                # decide:<key>; Claude answers a waiting task's questions as the product owner, then it resumes.
                if not self.orchestrator:
                    raise ValueError('Deciding unavailable')
                self.orchestrator.request_decide(command.split(':', 1)[1])
                response = {'accepted': True, 'paused': self.database.is_paused()}
            elif command.startswith('recheck:'):
                if not self.orchestrator:
                    raise ValueError('Agent is not running')
                self.orchestrator.request_recheck(command.split(':', 1)[1])
                response = {'accepted': True, 'paused': self.database.is_paused()}
            elif command.startswith('resume_task:'):
                self.database.request_resume(command.split(':', 1)[1])
                if self.orchestrator:
                    self.orchestrator.wake_event.set()
                response = {'accepted': True, 'paused': self.database.is_paused()}
            elif command.startswith('takeover:'):
                if not self.orchestrator:
                    raise ValueError('Agent is not running')
                response = self.orchestrator.takeover(command.split(':', 1)[1])
            elif command == 'run':
                # Work without a Jira issue: {"prompt", "title"?, "project"?}
                if not self.orchestrator:
                    raise ValueError('Agent is not running')
                response = {'key': self.orchestrator.queue_local(request.get('prompt') or '', request.get('title'),
                                                                 request.get('project'))}
            elif command == 'stats':
                response = {'stats': self.database.review_stats()}
            elif command.startswith('draft_pr:'):
                # Only on a human's click: commit, push the task branch and open a draft pull request. {"title"?}
                if not self.orchestrator:
                    raise ValueError('Agent is not running')
                response = await self.orchestrator.open_draft_pr(command.split(':', 1)[1], request.get('title'))
            elif command == 'splits':
                response = {'splits': self.database.list_splits()}
            elif command.startswith('split:'):
                # The planner proposes issues for an epic; nothing is written to Jira yet. {"project"?}
                if not self.orchestrator:
                    raise ValueError('Agent is not running')
                self.orchestrator.request_split(command.split(':', 1)[1], request.get('project'))
                response = {'accepted': True}
            elif command.startswith('split_create:'):
                # The human approved the (edited) proposal: {"tickets": JSON list, "assign_to_me": "true"|"false"}
                if not self.orchestrator:
                    raise ValueError('Agent is not running')
                tickets = request.get('tickets')
                tickets = json.loads(tickets) if isinstance(tickets, str) else tickets
                if not isinstance(tickets, list):
                    raise ValueError('tickets must be a list')
                assign = str(request.get('assign_to_me', 'true')).lower() not in ('false', '0', 'no')
                response = await self.orchestrator.create_split(command.split(':', 1)[1], tickets, assign)
            elif command.startswith('split_delete:'):
                epic_key = command.split(':', 1)[1].strip().upper()
                split = self.database.get_split(epic_key)
                if split and split['state'] in ('proposing', 'creating'):
                    raise ValueError(f'{epic_key} is still {split["state"]}')
                self.database.delete_split(epic_key)
                response = {'deleted': True}
            elif command == "review":
                response = {"tasks": self.database.list_tasks(TaskState.REVIEW)}
            elif command.startswith(('review_done:', 'delete_worktree:')):
                action, key = command.split(':', 1)
                task = self.database.get_task(key)
                if not task:
                    raise ValueError('Task not found')
                if action == 'review_done':
                    # "verdict": accepted (as is) | changed (accepted after your edits) | rejected; "reason" optional.
                    if self.orchestrator:
                        self.orchestrator.finish_review(key, request.get('verdict') or 'accepted', request.get('reason'))
                    elif task['state'] not in ('review', 'needs_human'):
                        raise ValueError('Task is not awaiting review')
                    else:
                        self.database.update_task(key, TaskState.DONE)
                else:
                    if task['state'] not in ('failed', 'done', 'needs_human', 'skipped'):
                        raise ValueError('Only finished tasks can be cleaned up; use discard for others')
                    if not self.orchestrator or not task.get('worktree'):
                        raise ValueError('No worktree to remove')
                    await self.orchestrator.remove_worktree(key, Path(task['worktree']))
                    self.database.update_task(key, TaskState(task['state']), worktree=None)
                response = {'paused': self.database.is_paused()}
            else:
                response = {"error": f"unknown command: {command}"}
            writer.write((json.dumps(response) + "\n").encode())
            await writer.drain()
        except Exception as exc:
            writer.write((json.dumps({"error": str(exc)}) + "\n").encode())
        finally:
            writer.close()
            await writer.wait_closed()


async def run_daemon(settings: Settings | None = None) -> None:
    settings = settings or Settings()  # type: ignore[call-arg]
    configure_logging(settings.log_path)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    daemon_lock = (settings.data_dir / 'daemon.lock').open('a')
    try:
        fcntl.flock(daemon_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        daemon_lock.close()
        raise RuntimeError('Another daemon already owns this data directory') from None
    database = Database(settings.database_path, max_events_per_task=settings.max_events_per_task)
    database.initialize()
    database.recover_interrupted()
    projects = ProjectStore()
    if migrated := projects.migrate_legacy(settings):
        adopted = database.adopt_unassigned(migrated.id)
        logging.getLogger(__name__).info('existing configuration became project %s (%d task(s))', migrated.id, adopted)
    if not projects.has_projects():
        logging.getLogger(__name__).warning('no projects configured in %s; the daemon idles until one is added',
                                            projects.root)
    control = ControlServer(settings.socket_path, database)
    server = await control.start()
    jira = JiraClient(settings.jira_url, settings.jira_email, settings.jira_api_token.get_secret_value())
    agents = agents_in_use(settings)
    orchestrator = Orchestrator(
        settings,
        database,
        jira,
        CodexRunner(settings.codex_command, settings.codex_model, settings.max_task_seconds,
                    approvals_reviewer=settings.codex_approvals_reviewer,
                    approval_timeout=settings.approval_timeout_seconds,
                    reasoning_effort=settings.codex_reasoning_effort,
                    service_tier=settings.codex_service_tier,
                    auto_approve=settings.auto_approve_commands,
                    network_access=settings.codex_network_access),
        QuotaReader(settings.codex_command),
        # Each task gets its project's repository; this one only serves code paths outside a project.
        WorktreeManager(settings.repository or settings.data_dir, settings.worktree_root, settings.base_branch),
        notify=Notifier(settings.notifications),
        sleep_guard=SleepGuard(settings.prevent_sleep),
        claude=ClaudeRunner(settings.claude_command, settings.claude_model, settings.claude_effort,
                            settings.claude_timeout_seconds, settings.claude_max_turns) if 'claude' in agents else None,
        claude_quota=ClaudeQuotaReader(settings.claude_command, cwd=settings.data_dir) if 'claude' in agents else None,
        antigravity=AntigravityRunner(settings.antigravity_command, settings.antigravity_model,
                                      settings.claude_timeout_seconds) if 'antigravity' in agents else None,
        projects=projects,
    )
    control.orchestrator = orchestrator
    try:
        async with server:
            await orchestrator.run_forever()
    finally:
        await jira.close()
        settings.socket_path.unlink(missing_ok=True)
        daemon_lock.close()


def agents_in_use(settings: Settings) -> set[str]:
    """CLI agents some enabled job needs; classification for frontend routing is done by the planning agent."""
    roles = {'backend'}
    if settings.claude_plan:
        roles.add('plan')
    if settings.claude_review:
        roles.add('review')
    if settings.claude_decide:
        roles.add('decide')
    if settings.claude_frontend:
        roles |= {'plan', 'frontend'}
    return {getattr(settings, f'{role}_agent') for role in roles}


def main() -> None:
    asyncio.run(run_daemon())


if __name__ == "__main__":
    main()
