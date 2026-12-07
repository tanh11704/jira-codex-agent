"""Projects: one Jira query and one repository each, with their own prompt, checks and report language.

Each project lives in its own folder under ~/.config/jira-codex-agent/projects/<id>/:

    project.json      structured settings (JQL, repository, base branch, checks, ...)
    task_prompt.md    the coder's rules for this repository; missing or empty uses the generic default
    decide_prompt.md  the product owner's rules; missing or empty uses the generic default

Agents, models, quotas and timeouts stay global. The daemon reads the folder on every cycle, so edits apply without a
restart. A configuration from before projects existed (JCA_REPOSITORY, JCA_JIRA_JQL, ...) becomes the first project.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import shutil
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError, field_validator

from jira_codex_agent.config import USER_CONFIG_PATH, Settings

log = logging.getLogger(__name__)

PROJECTS_DIR = USER_CONFIG_PATH.parent / 'projects'
PROJECT_FILE = 'project.json'
TASK_PROMPT_FILE = 'task_prompt.md'
DECIDE_PROMPT_FILE = 'decide_prompt.md'
PROJECT_ID = re.compile(r'^[a-z0-9][a-z0-9-]{0,39}$')
LEGACY_TASK_PROMPT = (Path(__file__).parent / 'legacy_task_prompt.txt').read_text(encoding='utf-8').strip()


class Project(BaseModel):
    id: str
    name: str = ''
    enabled: bool = True
    order: int = 0  # projects are listed and synced in this order; ties by id
    jira_jql: str
    repository: Path
    base_branch: str = 'main'
    # Where this project's task worktrees go; empty uses <JCA_WORKTREE_ROOT>/<id>.
    worktree_root: Path | None = None
    language: str = 'Vietnamese'  # language of reports, questions and decisions written for humans
    verify_commands: list[str] = []
    baseline_setup_command: str = ''
    auto_approve_commands: list[str] = []
    ui_capture: bool = True
    # Extra path patterns (fnmatch, e.g. src/grading/*) that make a change HIGH risk for review.
    risk_patterns: list[str] = []
    # Mutation testing on the changed source files after the checks pass, e.g.
    # "npx stryker run --mutate {files_comma}" or "mutmut run --paths-to-mutate {files_comma}"; empty turns it off.
    mutation_command: str = ''
    mutation_threshold: int = Field(default=0, ge=0, le=100)  # below this score the agent is asked once to add tests
    jira_issue_type: str = 'Task'  # type of the issues created when splitting an epic
    # Kept in their own Markdown files, not in project.json.
    task_prompt: str = Field(default='', exclude=True)
    decide_prompt: str = Field(default='', exclude=True)

    @field_validator('id')
    @classmethod
    def valid_id(cls, value: str) -> str:
        if not PROJECT_ID.match(value):
            raise ValueError('id must be 1-40 lowercase letters, digits or dashes, starting with a letter or digit')
        return value

    @field_validator('jira_jql', 'base_branch', 'language')
    @classmethod
    def required_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('must not be empty')
        return value.strip()

    @field_validator('repository', 'worktree_root', mode='before')
    @classmethod
    def expand(cls, value):
        if value in (None, ''):
            return None
        return Path(value).expanduser()

    @field_validator('verify_commands', 'auto_approve_commands', 'risk_patterns')
    @classmethod
    def lines(cls, value: list[str]) -> list[str]:
        return [line.strip() for line in value if line.strip() and not line.strip().startswith('#')]

    @property
    def title(self) -> str:
        return self.name.strip() or self.id

    def worktrees_under(self, root: Path) -> Path:
        return (self.worktree_root or root / self.id).expanduser()


def slug(text: str) -> str:
    value = re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')[:40].strip('-')
    return value or 'project'


class ProjectStore:
    def __init__(self, root: Path = PROJECTS_DIR) -> None:
        self.root = root
        self.errors: dict[str, str] = {}  # folder name → why its project could not be loaded

    def path(self, project_id: str) -> Path:
        if not PROJECT_ID.match(project_id):
            raise ValueError(f'Invalid project id: {project_id}')
        return self.root / project_id

    def list(self) -> list[Project]:
        """Every project that loads, in sync order. Broken folders are skipped and reported in errors."""
        self.errors = {}
        projects = []
        if not self.root.is_dir():
            return projects
        for folder in sorted(self.root.iterdir()):
            if not (folder / PROJECT_FILE).is_file():
                continue
            try:
                projects.append(self._load(folder))
            except (OSError, ValueError, ValidationError) as exc:
                self.errors[folder.name] = str(exc)
                log.warning('project %s could not be loaded: %s', folder.name, exc)
        return sorted(projects, key=lambda project: (project.order, project.id))

    def get(self, project_id: str) -> Project | None:
        folder = self.path(project_id)
        return self._load(folder) if (folder / PROJECT_FILE).is_file() else None

    def _load(self, folder: Path) -> Project:
        data = json.loads((folder / PROJECT_FILE).read_text(encoding='utf-8'))
        data['id'] = folder.name  # the folder name is the id; a stale id inside the file cannot fork it
        for field, name in (('task_prompt', TASK_PROMPT_FILE), ('decide_prompt', DECIDE_PROMPT_FILE)):
            path = folder / name
            data[field] = path.read_text(encoding='utf-8').strip() if path.is_file() else ''
        return Project.model_validate(data)

    def save(self, project: Project) -> Path:
        folder = self.path(project.id)
        folder.mkdir(parents=True, exist_ok=True)
        data = project.model_dump(mode='json', exclude={'id'})
        if data.get('worktree_root') is None:
            data.pop('worktree_root', None)
        (folder / PROJECT_FILE).write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        for text, name in ((project.task_prompt, TASK_PROMPT_FILE), (project.decide_prompt, DECIDE_PROMPT_FILE)):
            path = folder / name
            if text.strip():
                path.write_text(text.strip() + '\n', encoding='utf-8')
            else:
                path.unlink(missing_ok=True)
        return folder

    def remove(self, project_id: str) -> None:
        folder = self.path(project_id)
        if not (folder / PROJECT_FILE).is_file():
            raise ValueError(f'No project {project_id}')
        shutil.rmtree(folder)

    def has_projects(self) -> bool:
        return self.root.is_dir() and any((folder / PROJECT_FILE).is_file() for folder in self.root.iterdir())

    def migrate_legacy(self, settings: Settings) -> Project | None:
        """Turn a single-repository configuration into the first project, once.

        Keeps the worktree folder it used, so existing tasks and their worktrees stay where they are."""
        if self.has_projects() or not getattr(settings, 'repository', None):
            return None
        repository = Path(settings.repository)

        def decoded(value: str) -> str:
            return base64.b64decode(value).decode('utf-8').strip() if value else ''

        task_prompt = decoded(settings.codex_prompt_base64)
        project = Project(
            id=slug(repository.name),
            name=repository.name,
            jira_jql=settings.jira_jql,
            repository=repository,
            base_branch=settings.base_branch,
            worktree_root=settings.worktree_root,
            language=settings.report_language,
            verify_commands=settings.verify_commands,
            baseline_setup_command=settings.baseline_setup_command,
            auto_approve_commands=settings.auto_approve_commands,
            ui_capture=settings.ui_capture,
            # An empty prompt meant the old built-in one, which was written for this repository.
            task_prompt=settings.task_instructions if task_prompt else LEGACY_TASK_PROMPT,
            decide_prompt=decoded(settings.claude_decide_prompt_base64),
        )
        self.save(project)
        log.info('moved the single-repository configuration into project %s', project.id)
        return project


def project_settings(settings: Settings, project: Project) -> Settings:
    """The global settings with this project's repository, query and checks in place of the legacy ones."""
    encode = lambda lines: base64.b64encode('\n'.join(lines).encode()).decode() if lines else ''  # noqa: E731
    return settings.model_copy(update={
        'repository': project.repository.expanduser().resolve(),
        'base_branch': project.base_branch,
        'jira_jql': project.jira_jql,
        'worktree_root': project.worktrees_under(settings.worktree_root).resolve(),
        'verify_commands_base64': encode(project.verify_commands),
        'auto_approve_commands_base64': encode(project.auto_approve_commands),
        'baseline_setup_command': project.baseline_setup_command,
        'ui_capture': project.ui_capture,
        'report_language': project.language,
    })
