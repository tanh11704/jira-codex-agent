from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import typer

from jira_codex_agent.config import Settings

app = typer.Typer(help="Control the Jira Codex background agent.", no_args_is_help=True)
projects_app = typer.Typer(help="Projects: one Jira query and repository each, with their own prompt and checks.",
                           no_args_is_help=True)
app.add_typer(projects_app, name="projects")


def _settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


async def _send(command: str, **extra: Any) -> dict[str, Any]:
    path = _settings().socket_path
    try:
        reader, writer = await asyncio.open_unix_connection(path)
    except (FileNotFoundError, ConnectionRefusedError):
        raise typer.BadParameter("daemon is not running; use `jira-codex-agent start`") from None
    writer.write((json.dumps({"command": command, **extra}) + "\n").encode())
    await writer.drain()
    response = json.loads(await reader.readline())
    writer.close()
    await writer.wait_closed()
    return response


def _call(command: str, **extra: Any) -> dict[str, Any]:
    return asyncio.run(_send(command, **extra))


def _checked(command: str, **extra: Any) -> dict[str, Any]:
    response = _call(command, **extra)
    if response.get('error'):
        typer.echo(response['error'])
        raise typer.Exit(1)
    return response


@app.command()
def start(foreground: bool = typer.Option(False, "--foreground", "-f")) -> None:
    """Start directly, or ask launchd to start the installed service."""
    if foreground:
        from jira_codex_agent.main import main

        main()
        return
    result = subprocess.run(
        ["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/com.jira-codex-agent"],
        check=False,
    )
    if result.returncode:
        raise typer.Exit(result.returncode)
    typer.echo("Agent start requested.")


@app.command()
def status() -> None:
    response = _call("status")
    state = "PAUSED" if response.get("paused") else "RUNNING"
    typer.echo(f"Status: {state}")
    current = response.get("current")
    typer.echo(f"Current: {current['issue_key']} — {current['summary']}" if current else "Current: idle")


def _print_tasks(command: str) -> None:
    tasks = _call(command).get("tasks", [])
    if not tasks:
        typer.echo("No tasks.")
        return
    for task in tasks:
        typer.echo(f"{task['issue_key']:<14} {task.get('project') or '-':<14} {task['state']:<12} {task['summary']}")


@app.command("tasks")
def tasks_command() -> None:
    _print_tasks("tasks")


@app.command()
def review() -> None:
    _print_tasks("review")


@app.command()
def pause() -> None:
    _call("pause")
    typer.echo("Agent paused after the current Codex process finishes.")


@app.command()
def resume() -> None:
    _call("resume")
    typer.echo("Agent resumed.")


@app.command('resume-task')
def resume_task(issue_key: str) -> None:
    response = _call('resume_task:' + issue_key.upper())
    if response.get('error'):
        typer.echo(response['error'])
        raise typer.Exit(1)
    typer.echo('Task queued for recovery in its original worktree. Resume the agent if paused; dry-run must be disabled.')


@app.command()
def retry(issue_key: str, note: str = typer.Option('', '--note', '-n', help='Guidance added to the new attempt')) -> None:
    """Discard the task's worktree, branch and history, then queue it again from scratch."""
    response = _checked(f'discard:{issue_key.upper()}:retry', note=note)
    typer.echo(f"Queued {issue_key.upper()} again. Deleted branches: {', '.join(response['deletedBranches']) or 'none'}")


@app.command()
def skip(issue_key: str) -> None:
    """Discard the task's work and never pick it up automatically again."""
    _checked(f'discard:{issue_key.upper()}:skip')
    typer.echo(f'{issue_key.upper()} discarded and skipped. Use `unskip` to allow it again.')


@app.command()
def unskip(issue_key: str) -> None:
    _checked(f'unskip:{issue_key.upper()}')
    typer.echo(f'{issue_key.upper()} is back in the queue.')


@app.command()
def delete(issue_key: str) -> None:
    """Discard the task's work and forget it. It returns if it still matches the JQL."""
    _checked(f'discard:{issue_key.upper()}:delete')
    typer.echo(f'{issue_key.upper()} deleted.')


@app.command()
def done(issue_key: str,
         verdict: str = typer.Option('accepted', '--verdict', '-v', help='accepted | changed | rejected'),
         reason: str = typer.Option('', '--reason', '-r', help='Why, in a few words (kept for the stats)')) -> None:
    """Finish the review of a task and record your verdict and how much you changed."""
    _checked(f'review_done:{issue_key.upper()}', verdict=verdict, reason=reason)
    typer.echo(f'{issue_key.upper()} closed as {verdict}.')


@app.command()
def stats() -> None:
    """Review verdicts per project and coding agent: how often agent work is accepted as is."""
    rows = _checked('stats')['stats']
    if not rows:
        typer.echo('No finished reviews yet. Close tasks with `jira-codex-agent done KEY --verdict ...`.')
        return
    typer.echo(f"{'project':<16} {'coder':<22} {'as is':>6} {'edited':>7} {'reject':>7} {'accept%':>8} {'lines you changed':>18}")
    for row in rows:
        total = row['accepted'] + row['changed'] + row['rejected']
        rate = 100 * row['accepted'] / total if total else 0
        typer.echo(f"{row['project']:<16} {row['coder']:<22} {row['accepted']:>6} {row['changed']:>7} "
                   f"{row['rejected']:>7} {rate:>7.0f}% {row['human_lines']:>18}")


@app.command()
def takeover(issue_key: str, open_now: bool = typer.Option(True, '--open/--print',
                                                         help='Start the agent here, or only print the command')) -> None:
    """Continue a task yourself in the coding agent's own session, inside its worktree."""
    info = _checked(f'takeover:{issue_key.upper()}')
    command = info.get('command') or ''
    if not open_now or not command:
        typer.echo(f"cd {info['worktree']}" + (f' && {command}' if command else ''))
        return
    os.chdir(info['worktree'])
    os.execvp('/bin/zsh', ['/bin/zsh', '-lc', command])


@app.command()
def run(prompt: str = typer.Argument(..., help='What to do, as you would write a Jira description'),
        title: str = typer.Option('', '--title', '-t'),
        project: str = typer.Option('', '--project', '-p', help='Project id; default the first enabled one')) -> None:
    """Queue work without a Jira issue (LOCAL-n), e.g. to try a prompt or an agent. It runs like any task."""
    key = _checked('run', prompt=prompt, title=title or None, project=project or None)['key']
    typer.echo(f'Queued {key}. Follow it with `jira-codex-agent tasks`; remove it with `delete {key}`.')


@app.command('draft-pr')
def draft_pr(issue_key: str, title: str = typer.Option('', '--title', '-t', help='PR title; default "<summary> (KEY)"')) -> None:
    """Commit the task's changes, push its branch and open a draft pull request (needs gh, logged in)."""
    info = _checked(f'draft_pr:{issue_key.upper()}', title=title or None)
    typer.echo(f"Draft pull request for {info['branch']}: {info['url']}")


@app.command()
def split(epic_key: str, project: str = typer.Option('', '--project', '-p', help='Project whose repository to read')) -> None:
    """Ask the planner to split an epic into issues. Nothing is created in Jira until you approve it in the app."""
    _checked(f'split:{epic_key.upper()}', project=project or None)
    typer.echo(f'Proposing a split of {epic_key.upper()}; review it in the app (Split epic…) or with `splits`.')


@app.command()
def splits(show: str = typer.Argument('', help='Epic key to print in full')) -> None:
    """Epic split proposals and what was created from them."""
    rows = _checked('splits')['splits']
    for row in rows:
        if show and row['epic_key'] != show.upper():
            continue
        created = row.get('created') or {}
        typer.echo(f"{row['epic_key']:<12} {row['state']:<10} {row.get('project') or '-':<14} "
                   f"{len(created)} created  {row.get('error') or ''}")
        if show:
            for ticket in (row.get('proposal') or {}).get('tickets') or []:
                depends = ', '.join(ticket.get('depends_on') or [])
                typer.echo(f"  {ticket.get('ref'):<4} {created.get(ticket.get('ref'), ''):<10} {ticket.get('summary')}"
                           + (f'  (after {depends})' if depends else ''))
    if not rows:
        typer.echo('No split proposals. Start one with `jira-codex-agent split EPIC-KEY`.')


@app.command('prune-history')
def prune_history() -> None:
    """Apply the history retention window now."""
    typer.echo(f"Removed {_checked('prune_history')['removed']} log events.")


@app.command('install-service')
def install_service() -> None:
    """Install and start the launchd agent so the daemon survives crashes, logout and reboot."""
    try:
        _call('status')
        typer.echo('A daemon is already running outside launchd. Stop it first (`Stop` in the app), then rerun.')
        raise typer.Exit(1)
    except typer.BadParameter:
        pass
    project = Path(__file__).resolve().parents[3]
    template = (project / 'macos' / 'com.jira-codex-agent.plist').read_text()
    plist = template.replace('__PYTHON__', sys.executable).replace('__PROJECT_DIR__', str(project))
    target = Path('~/Library/LaunchAgents/com.jira-codex-agent.plist').expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    domain = f'gui/{os.getuid()}'
    subprocess.run(['launchctl', 'bootout', f'{domain}/com.jira-codex-agent'], check=False, capture_output=True)
    target.write_text(plist)
    result = subprocess.run(['launchctl', 'bootstrap', domain, str(target)], check=False)
    if result.returncode:
        raise typer.Exit(result.returncode)
    typer.echo(f'Installed {target}; launchd now starts the agent at login and restarts it if it crashes.')


@app.command()
def install_launchd(
    template: Path = typer.Option(Path("macos/com.jira-codex-agent.plist")),
) -> None:
    """Print safe installation instructions for the launchd template."""
    if not template.exists():
        raise typer.BadParameter(f"template not found: {template}")
    typer.echo("Edit the Python path and WorkingDirectory in the plist, then run:")
    typer.echo(f"  cp {template} ~/Library/LaunchAgents/com.jira-codex-agent.plist")
    typer.echo("  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jira-codex-agent.plist")


def _store():
    from jira_codex_agent.projects import ProjectStore

    store = ProjectStore()
    store.migrate_legacy(_settings_or_none())
    return store


def _settings_or_none():
    try:
        return _settings()
    except Exception:
        return None


@projects_app.command('list')
def projects_list() -> None:
    """List projects in sync order."""
    store = _store()
    projects = store.list()
    if not projects:
        typer.echo(f'No projects in {store.root}. Add one with `jira-codex-agent projects add`.')
    for project in projects:
        state = 'on ' if project.enabled else 'off'
        typer.echo(f'{project.id:<16} {state} {project.base_branch:<10} {project.repository}  [{project.jira_jql}]')
    for folder, error in store.errors.items():
        typer.echo(f'{folder:<16} BROKEN {error}')


@projects_app.command('add')
def projects_add(
    repository: Path = typer.Argument(..., help='Local clone the agent works in'),
    jql: str = typer.Option(..., '--jql', help="Jira query for this project's issues"),
    project_id: str = typer.Option('', '--id', help='Folder name; defaults to the repository name'),
    name: str = typer.Option('', '--name'),
    base_branch: str = typer.Option('main', '--base'),
    language: str = typer.Option('Vietnamese', '--language', help='Language of reports and questions'),
    check: list[str] = typer.Option([], '--check', help='Local check command, repeatable, run in order'),
    setup: str = typer.Option('', '--setup', help='Command that prepares a fresh base worktree'),
    approve: list[str] = typer.Option([], '--approve', help='Command pattern approved without a human, repeatable'),
    prompt: Path | None = typer.Option(None, '--prompt', help='Markdown file with the coder rules for this repository'),
    ui_capture: bool = typer.Option(True, '--ui-capture/--no-ui-capture'),
) -> None:
    """Add a project, or replace one with the same id."""
    from jira_codex_agent.projects import Project, slug

    repository = repository.expanduser().resolve()
    if not (repository / '.git').exists():
        raise typer.BadParameter(f'{repository} is not a Git repository')
    store = _store()
    project = Project(id=project_id or slug(repository.name), name=name or repository.name, jira_jql=jql,
                      repository=repository, base_branch=base_branch, language=language, verify_commands=check,
                      baseline_setup_command=setup, auto_approve_commands=approve, ui_capture=ui_capture,
                      order=max((p.order for p in store.list()), default=0) + 1,
                      task_prompt=prompt.read_text(encoding='utf-8') if prompt else '')
    folder = store.save(project)
    typer.echo(f'Saved project {project.id} in {folder}. The daemon picks it up on its next cycle.')


@projects_app.command('remove')
def projects_remove(project_id: str) -> None:
    """Delete a project's configuration. Its tasks, worktrees and branches are kept."""
    _store().remove(project_id)
    typer.echo(f'Removed project {project_id}.')


@projects_app.command('enable')
def projects_enable(project_id: str, enabled: bool = typer.Option(True, '--on/--off')) -> None:
    store = _store()
    project = store.get(project_id)
    if not project:
        raise typer.BadParameter(f'No project {project_id}')
    store.save(project.model_copy(update={'enabled': enabled}))
    typer.echo(f"Project {project_id} {'enabled' if enabled else 'disabled'}.")


@projects_app.command('path')
def projects_path(project_id: str = typer.Argument('')) -> None:
    """Print the folder holding the projects (or one project), to edit its prompt files directly."""
    store = _store()
    typer.echo(store.path(project_id) if project_id else store.root)
