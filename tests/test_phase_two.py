"""Mutation testing, draft pull requests and epic splitting."""
import json
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jira_codex_agent import epics
from jira_codex_agent.claude.runner import ClaudeResult
from jira_codex_agent.jira.client import text_to_adf
from jira_codex_agent.storage.database import TaskState
from jira_codex_agent.verify import mutation

from test_projects import orchestrator


def git(cwd, *args):
    return subprocess.run(['git', '-C', str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


# Mutation testing

def test_mutation_scores_from_common_tools():
    assert mutation.score('All files | 81.25 | ...\nFinal mutation score of 81.25 is greater than threshold') == 81.25
    assert mutation.score('Mutation score: 66.67%') == 66.67
    assert mutation.score('Mutation score is unknown') is None
    assert mutation.source_files(['src/a.py', 'tests/test_a.py', 'src/b.test.ts', 'README.md', 'src/C.java',
                                  'src/CTest.java']) == ['src/a.py', 'src/C.java']
    assert mutation.command('mutmut run --paths-to-mutate {files_comma}', ['a.py', 'b c.py']) == \
        "mutmut run --paths-to-mutate 'a.py,b c.py'"


@pytest.mark.asyncio
async def test_mutation_runs_on_changed_source_files(tmp_path):
    agent, db = orchestrator(tmp_path, {'project = A': ['A-1']})
    await agent.sync_jira()
    worktree = tmp_path / 'wt'
    worktree.mkdir()
    git(worktree, 'init', '-q', '-b', 'main')
    (worktree / 'calc.py').write_text('x = 1\n')
    (worktree / 'test_calc.py').write_text('assert True\n')
    agent.projects.save(agent.projects.get('alpha').model_copy(update={
        'mutation_command': 'echo "Mutation score: 40%" {files}', 'mutation_threshold': 60}))
    with agent.in_project('A-1'):
        value, ok, files, output = await agent._mutation('A-1', worktree, 30)
    assert (value, ok, files) == (40.0, False, ['calc.py'])
    assert 'calc.py' in output and 'test_calc.py' not in output
    feedback = mutation.feedback(value, 60, output)
    assert '40.0%' in feedback and "below the project's 60%" in feedback


# Draft pull requests

def pr_repo(tmp_path):
    remote = tmp_path / 'remote.git'
    git(tmp_path, 'init', '-q', '--bare', str(remote))
    worktree = tmp_path / 'wt'
    worktree.mkdir()
    git(worktree, 'init', '-q', '-b', 'main')
    git(worktree, 'config', 'user.email', 't@e.st')
    git(worktree, 'config', 'user.name', 'T')
    (worktree / 'a.txt').write_text('one\n')
    git(worktree, 'add', '.')
    git(worktree, 'commit', '-qm', 'init')
    git(worktree, 'remote', 'add', 'origin', str(remote))
    git(worktree, 'checkout', '-q', '-b', 'feature/A-1')
    (worktree / 'a.txt').write_text('two\n')
    gh = tmp_path / 'gh'
    log = tmp_path / 'gh.log'
    gh.write_text(f'#!/bin/sh\necho "$@" >> {log}\nif [ "$2" = view ]; then exit 1; fi\n'
                  'echo "Creating draft pull request"\necho https://github.com/o/r/pull/7\n')
    gh.chmod(0o755)
    return remote, worktree, gh, log


@pytest.mark.asyncio
async def test_draft_pr_commits_pushes_and_opens_a_draft(tmp_path):
    agent, db = orchestrator(tmp_path, {'project = A': ['A-1']})
    await agent.sync_jira()
    remote, worktree, gh, log = pr_repo(tmp_path)
    agent._settings = agent._settings.model_copy(update={'gh_command': str(gh)})
    db.update_task('A-1', TaskState.REVIEW, worktree=str(worktree),
                   report={'summary': 'Did it', 'tests': [{'command': 'pytest', 'result': 'pass'}], 'acceptance': []})
    result = await agent.open_draft_pr('A-1', 'Add the thing')
    assert result == {'url': 'https://github.com/o/r/pull/7', 'branch': 'feature/A-1'}
    assert git(remote, 'log', '-1', '--format=%s%n%b', 'feature/A-1') == 'Add the thing\nRefs A-1'
    calls = log.read_text()
    assert 'pr create --draft --base main --head feature/A-1 --title Add the thing' in calls
    assert 'https://x.atlassian.net/browse/A-1' in calls and 'Did it' in calls
    assert db.get_task('A-1')['pr_url'] == result['url'] and db.get_task('A-1')['state'] == 'review'


@pytest.mark.asyncio
async def test_draft_pr_refuses_unfinished_or_base_branch_work(tmp_path):
    agent, db = orchestrator(tmp_path, {'project = A': ['A-1']})
    await agent.sync_jira()
    remote, worktree, gh, log = pr_repo(tmp_path)
    with pytest.raises(ValueError, match='finished task'):
        await agent.open_draft_pr('A-1')
    git(worktree, 'checkout', '-q', 'main')
    db.update_task('A-1', TaskState.REVIEW, worktree=str(worktree))
    with pytest.raises(ValueError, match='not on a task branch'):
        await agent.open_draft_pr('A-1')
    assert not log.exists()


# Epic splitting

PROPOSAL = {'summary': 'API first, then UI', 'notes': ['Export format?'], 'tickets': [
    {'ref': 'T1', 'summary': 'Add report API', 'description': 'Endpoint.', 'acceptance': ['Returns 200'],
     'depends_on': [], 'area': 'backend'},
    {'ref': 'T2', 'summary': 'Show report page', 'description': 'Page.', 'acceptance': ['Shows scores'],
     'depends_on': ['T1'], 'area': 'frontend'}]}


def test_validate_keeps_order_and_checks_dependencies():
    tickets = [dict(ticket) for ticket in PROPOSAL['tickets']]
    assert [item['ref'] for item in epics.validate(tickets)] == ['T1', 'T2']
    with pytest.raises(ValueError, match='T2 depends on T1'):
        epics.validate([{**tickets[0], 'include': False}, tickets[1]])
    with pytest.raises(ValueError, match='No ticket'):
        epics.validate([{**tickets[0], 'include': False}])
    with pytest.raises(ValueError, match='not an earlier'):
        epics.validate(list(reversed(tickets)))
    assert epics.project_key('TM-12') == 'TM'
    with pytest.raises(ValueError):
        epics.project_key('tm 12')


def test_text_to_adf_paragraphs_and_bullets():
    doc = text_to_adf('Intro\nsecond line\n\n- one\n- two')
    assert [block['type'] for block in doc['content']] == ['paragraph', 'bulletList']
    assert doc['content'][0]['content'][1] == {'type': 'hardBreak'}
    assert doc['content'][1]['content'][1]['content'][0]['content'][0]['text'] == 'two'


def split_agent(tmp_path):
    agent, db = orchestrator(tmp_path, {'project = A': []})
    agent._available = lambda role: True
    epic = SimpleNamespace(key='A-9', summary='Reports', fields=SimpleNamespace(description=None))
    child = SimpleNamespace(key='A-10', summary='Old child')
    agent.jira.get_issue = AsyncMock(return_value=epic)
    agent.jira.search = AsyncMock(return_value=[child])
    agent._ask = AsyncMock(return_value=ClaudeResult(ok=True, data=PROPOSAL))
    agent.notify = lambda *args: None
    numbers = iter(range(100, 200))
    agent.jira.create_issue = AsyncMock(side_effect=lambda *a, **k: f'A-{next(numbers)}')
    agent.jira.add_blocked_by = AsyncMock()
    agent.jira.myself = AsyncMock(return_value='acc-1')
    return agent, db


@pytest.mark.asyncio
async def test_split_proposes_then_creates_linked_issues_only_after_approval(tmp_path):
    agent, db = split_agent(tmp_path)
    agent.request_split('a-9', 'alpha')
    await next(iter(agent._background))
    split = db.get_split('A-9')
    assert split['state'] == 'draft' and split['project'] == 'alpha'
    assert [ticket['include'] for ticket in split['proposal']['tickets']] == [True, True]
    prompt = agent._ask.await_args.args[2]
    assert 'A-10: Old child' in prompt and 'Vietnamese' in prompt
    agent.jira.create_issue.assert_not_awaited()  # nothing reaches Jira before approval

    edited = [{**split['proposal']['tickets'][0], 'summary': 'Add report API v2'}, split['proposal']['tickets'][1]]
    result = await agent.create_split('A-9', edited, assign_to_me=True)
    assert result == {'created': {'T1': 'A-100', 'T2': 'A-101'}, 'links': 1}
    first = agent.jira.create_issue.await_args_list[0]
    assert first.args[:3] == ('A', 'Task', 'Add report API v2')
    assert first.kwargs == {'parent': 'A-9', 'assignee': 'acc-1'}
    assert 'Depends on: A-100' in agent.jira.create_issue.await_args_list[1].args[3]
    agent.jira.add_blocked_by.assert_awaited_once_with('A-101', 'A-100')
    assert db.get_split('A-9')['state'] == 'created'


@pytest.mark.asyncio
async def test_interrupted_creation_resumes_without_duplicates(tmp_path):
    agent, db = split_agent(tmp_path)
    agent.request_split('A-9', 'alpha')
    await next(iter(agent._background))
    tickets = db.get_split('A-9')['proposal']['tickets']
    agent.jira.add_blocked_by.side_effect = [RuntimeError('link type missing'), None]
    with pytest.raises(ValueError, match='Stopped after creating 2'):
        await agent.create_split('A-9', tickets, assign_to_me=False)
    assert db.get_split('A-9')['state'] == 'failed'
    await agent.create_split('A-9', tickets, assign_to_me=False)
    assert agent.jira.create_issue.await_count == 2
    assert agent.jira.create_issue.await_args_list[0].kwargs['assignee'] is None


@pytest.mark.asyncio
async def test_failed_proposal_is_recorded(tmp_path):
    agent, db = split_agent(tmp_path)
    agent._ask = AsyncMock(return_value=ClaudeResult(ok=False, error='quota'))
    agent.request_split('A-9')
    await next(iter(agent._background))
    assert db.get_split('A-9')['state'] == 'failed' and db.get_split('A-9')['error'] == 'quota'
    with pytest.raises(ValueError, match='No approved proposal'):
        await agent.create_split('NOPE-1', PROPOSAL['tickets'])
