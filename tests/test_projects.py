import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jira_codex_agent.config import DEFAULT_TASK_INSTRUCTIONS, Settings
from jira_codex_agent.projects import LEGACY_TASK_PROMPT, Project, ProjectStore, project_settings
from jira_codex_agent.scheduler.orchestrator import Orchestrator
from jira_codex_agent.storage.database import Database, TaskState


def settings(tmp_path, **values):
    base = dict(jira_url='https://x.atlassian.net', jira_email='a@b.c', jira_api_token='t',
                worktree_root=tmp_path / 'worktrees', data_dir=tmp_path / 'data')
    return Settings.model_construct(**{**Settings.model_construct().model_dump(), **base, **values})


def make(store, project_id, jql, repo, **extra):
    repo.mkdir(parents=True, exist_ok=True)
    project = Project(id=project_id, jira_jql=jql, repository=repo, **extra)
    store.save(project)
    return project


def test_store_round_trips_project_and_prompts(tmp_path):
    store = ProjectStore(tmp_path / 'projects')
    make(store, 'shop', 'project = SHOP', tmp_path / 'shop', base_branch='develop', language='English',
         verify_commands=['npm test', '# comment', ''], task_prompt='Use Kotlin.', order=2)
    folder = tmp_path / 'projects' / 'shop'
    assert (folder / 'task_prompt.md').read_text() == 'Use Kotlin.\n'
    assert not (folder / 'decide_prompt.md').exists()
    assert 'task_prompt' not in json.loads((folder / 'project.json').read_text())
    loaded = store.get('shop')
    assert loaded.base_branch == 'develop' and loaded.verify_commands == ['npm test'] and loaded.task_prompt == 'Use Kotlin.'
    assert loaded.worktree_root is None


def test_broken_project_is_reported_not_fatal(tmp_path):
    store = ProjectStore(tmp_path / 'projects')
    make(store, 'good', 'project = A', tmp_path / 'a')
    (tmp_path / 'projects' / 'bad').mkdir()
    (tmp_path / 'projects' / 'bad' / 'project.json').write_text('{"repository": "/x"}')
    assert [project.id for project in store.list()] == ['good']
    assert 'bad' in store.errors


def test_invalid_ids_are_rejected(tmp_path):
    with pytest.raises(ValueError):
        Project(id='../etc', jira_jql='x', repository=tmp_path)
    with pytest.raises(ValueError):
        ProjectStore(tmp_path).path('A B')


def test_legacy_configuration_becomes_first_project_once(tmp_path):
    store = ProjectStore(tmp_path / 'projects')
    repo = tmp_path / 'my-repo'
    repo.mkdir()
    legacy = settings(tmp_path, repository=repo, jira_jql='project = TM', base_branch='develop',
                      verify_commands_base64=base64.b64encode(b'make check').decode(),
                      claude_decide_prompt_base64=base64.b64encode(b'Strict PO').decode())
    project = store.migrate_legacy(legacy)
    assert project.id == 'my-repo' and project.base_branch == 'develop' and project.verify_commands == ['make check']
    # The old built-in prompt was written for that repository, so it is kept for it.
    assert project.task_prompt == LEGACY_TASK_PROMPT and project.decide_prompt == 'Strict PO'
    assert project.worktree_root == tmp_path / 'worktrees'  # existing worktrees stay where they are
    assert store.migrate_legacy(legacy) is None


def test_project_settings_override_repository_query_and_checks(tmp_path):
    store = ProjectStore(tmp_path / 'projects')
    project = make(store, 'api', 'project = API', tmp_path / 'api', base_branch='trunk',
                   verify_commands=['./gradlew test'], auto_approve_commands=['./gradlew *'], ui_capture=False)
    scoped = project_settings(settings(tmp_path), project)
    assert scoped.repository == (tmp_path / 'api').resolve() and scoped.base_branch == 'trunk'
    assert scoped.worktree_root == (tmp_path / 'worktrees' / 'api').resolve()
    assert scoped.verify_commands == ['./gradlew test'] and scoped.auto_approve_commands == ['./gradlew *']
    assert scoped.ui_capture is False and scoped.jira_jql == 'project = API'


def test_reconcile_per_project_archives_only_its_own_rows(tmp_path):
    db = Database(tmp_path / 'state.db')
    db.initialize()
    db.reconcile_queue([('A-1', 'a')], 'alpha')
    db.reconcile_queue([('B-1', 'b')], 'beta')
    db.reconcile_queue([], 'alpha')
    assert db.get_task('A-1')['state'] == 'excluded'
    assert db.get_task('B-1')['state'] == 'queued' and db.get_task('B-1')['project'] == 'beta'
    # Started work keeps its project even when another query now matches it.
    db.update_task('B-1', TaskState.CODING)
    db.reconcile_queue([('B-1', 'b')], 'alpha')
    assert db.get_task('B-1')['project'] == 'beta'


def test_unassigned_tasks_are_adopted(tmp_path):
    db = Database(tmp_path / 'state.db')
    db.initialize()
    db.reconcile_queue([('TM-1', 'old')])
    assert db.adopt_unassigned('teachmate') == 1
    assert db.get_task('TM-1')['project'] == 'teachmate'


def orchestrator(tmp_path, results):
    store = ProjectStore(tmp_path / 'projects')
    make(store, 'alpha', 'project = A', tmp_path / 'alpha', order=1)
    make(store, 'beta', 'project = B', tmp_path / 'beta', order=2, language='English', task_prompt='Beta rules.')
    make(store, 'off', 'project = C', tmp_path / 'off', enabled=False)
    db = Database(tmp_path / 'state.db')
    db.initialize()

    async def search(jql):
        if jql not in results:
            raise RuntimeError('bad JQL')
        return [SimpleNamespace(key=key, summary=key) for key in results[jql]]

    jira = SimpleNamespace(search=AsyncMock(side_effect=search))
    agent = Orchestrator(settings(tmp_path), db, jira, SimpleNamespace(auto_approve=[]), None, None, projects=store)
    return agent, db


@pytest.mark.asyncio
async def test_sync_assigns_issues_to_projects_and_skips_disabled(tmp_path):
    agent, db = orchestrator(tmp_path, {'project = A': ['A-1', 'X-1'], 'project = B': ['B-1', 'X-1']})
    issues = await agent.sync_jira()
    assert [issue.key for issue in issues] == ['A-1', 'X-1', 'B-1']
    assert {row['issue_key']: row['project'] for row in db.list_tasks()} == {'A-1': 'alpha', 'X-1': 'alpha', 'B-1': 'beta'}
    assert 'project = C' not in [call.args[0] for call in agent.jira.search.await_args_list]


@pytest.mark.asyncio
async def test_failed_query_keeps_that_projects_queue(tmp_path):
    agent, db = orchestrator(tmp_path, {'project = A': ['A-1'], 'project = B': ['B-1']})
    await agent.sync_jira()
    agent.projects.save(agent.projects.get('beta').model_copy(update={'jira_jql': 'broken'}))
    await agent.sync_jira()
    assert db.get_task('B-1')['state'] == 'queued'


@pytest.mark.asyncio
async def test_projects_take_turns(tmp_path):
    agent, db = orchestrator(tmp_path, {'project = A': ['A-1', 'A-2'], 'project = B': ['B-1']})
    agent._respect_quota = AsyncMock(return_value=True)
    started = []

    async def process(issue, resume=None):
        with agent.in_project(issue.key) as project:
            agent._last_run[project.id] = len(started) + 1
        started.append(issue.key)
        db.update_task(issue.key, TaskState.REVIEW)

    agent.process = process
    for _ in range(3):
        await agent.run_cycle()
    assert started == ['A-1', 'B-1', 'A-2']


@pytest.mark.asyncio
async def test_task_sees_its_projects_repository_prompt_and_language(tmp_path):
    agent, db = orchestrator(tmp_path, {'project = A': ['A-1'], 'project = B': ['B-1']})
    await agent.sync_jira()
    issue = SimpleNamespace(key='B-1', summary='Beta work', fields=SimpleNamespace(description=None))
    with agent.in_project('B-1'):
        assert agent.settings.repository == (tmp_path / 'beta').resolve()
        assert agent.worktrees.root == (tmp_path / 'worktrees' / 'beta').resolve()
        prompt = agent._prompt(issue)
    assert 'Beta rules.' in prompt and DEFAULT_TASK_INSTRUCTIONS not in prompt
    assert 'report in English' in prompt and 'base branch main' in prompt
    with agent.in_project('A-1'):
        assert DEFAULT_TASK_INSTRUCTIONS in agent._prompt(issue) and 'in Vietnamese' in agent._prompt(issue)
    assert agent.settings.repository is None  # outside a task the global settings apply again


@pytest.mark.asyncio
async def test_task_of_removed_project_fails_clearly(tmp_path):
    agent, db = orchestrator(tmp_path, {'project = A': ['A-1']})
    await agent.sync_jira()
    agent.projects.remove('alpha')
    with pytest.raises(ValueError, match="Project 'alpha' is not configured"):
        with agent.in_project('A-1'):
            pass


@pytest.mark.asyncio
async def test_sync_reports_failures_instead_of_an_empty_queue(tmp_path):
    agent, db = orchestrator(tmp_path, {'project = A': ['A-1']})  # beta's query fails
    assert [issue.key for issue in await agent.sync_jira()] == ['A-1']
    assert 'beta' in agent.sync_errors and 'bad JQL' in agent.sync_errors['beta']
    agent.projects.save(agent.projects.get('alpha').model_copy(update={'jira_jql': 'broken too'}))
    with pytest.raises(RuntimeError, match='bad JQL'):
        await agent.sync_jira()
