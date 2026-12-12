# Jira Codex Agent

A low-overhead, event-driven macOS daemon that picks assigned Jira work, creates an isolated Git worktree, runs Codex, and leaves completed changes waiting for human review.

The agent deliberately does **not** push branches, open pull requests, transition Jira issues, or merge code. Those actions stay behind human review.

## MVP flow

```text
Jira queue → Git worktree → Codex app-server → local review queue → quota check
     ↑                                                    │
     └──── sleep 10 min when idle / until reset if low ───┘
```

- Jira Cloud REST API v3 using API-token basic authentication
- Codex app-server with a workspace-write sandbox and human approval requests
- short-lived `codex app-server` process for the five-hour quota snapshot
- SQLite state with WAL mode
- Unix-domain socket for local CLI control
- `launchd` template for login startup

## Requirements

- macOS, Python 3.12+, Git, and an authenticated Codex CLI
- a clean local clone of each repository the agent should modify
- Jira Cloud email and API token

## Install

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e '.[dev]'
cp .env.example .env
```

Edit `.env` (Jira site and agents), add at least one project (next section), then validate the foreground process first:

```bash
.venv/bin/jira-codex-agent start --foreground
```

In another terminal:

```bash
.venv/bin/jira-codex-agent status
.venv/bin/jira-codex-agent tasks
.venv/bin/jira-codex-agent review
.venv/bin/jira-codex-agent pause
.venv/bin/jira-codex-agent resume
```

## Projects

One daemon serves several repositories. A **project** is one Jira query plus the local clone it is worked in, with its
own base branch, coder prompt, product-owner prompt, local checks, auto-approved commands, UI-capture switch and report
language. The Jira site, agents, models, quotas and timeouts stay global (`.env` / Settings).

```bash
.venv/bin/jira-codex-agent projects add ~/code/shop --jql "project = SHOP AND assignee = currentUser() AND statusCategory = 'To Do'" \
    --base main --language English --check "npm ci" --check "npm test" --prompt shop-rules.md
.venv/bin/jira-codex-agent projects list
.venv/bin/jira-codex-agent projects enable shop --off
.venv/bin/jira-codex-agent projects remove shop      # tasks, worktrees and branches are kept
```

Or use **Settings → Projects** in the app. Each project is a folder you can also edit by hand:

```text
~/.config/jira-codex-agent/projects/<id>/
  project.json      jira_jql, repository, base_branch, language, verify_commands, baseline_setup_command,
                    auto_approve_commands, ui_capture, enabled, order, worktree_root (optional)
  task_prompt.md    the coder's rules for this repository (missing = the generic default)
  decide_prompt.md  the product owner's rules (missing = the generic default)
```

- The daemon rereads the folder every cycle, so project changes need no restart.
- Every task remembers its project; its worktree goes to `<JCA_WORKTREE_ROOT>/<id>/<key>` unless `worktree_root` is set.
- Projects take turns: the next task comes from the project that started one longest ago. An issue two queries match
  belongs to the first project in the list. A broken query is logged and skipped without touching that project's queue.
- The default task prompt is generic: it tells agents to follow the repository's own AGENTS.md, CLAUDE.md, RULES.md,
  CONTRIBUTING.md and README. Put repository-specific architecture, branch naming and commands in `task_prompt.md`.
- **Upgrading:** a configuration from before projects (`JCA_REPOSITORY`, `JCA_JIRA_JQL`, the prompt and check settings)
  becomes the first project when the daemon or the app starts. It keeps its prompt (or the old built-in one, which was
  written for that repository) and its worktree folder, and existing tasks are assigned to it.

## Review quality

### Spec gate (with planning on)

The planner judges whether the issue says enough to build the right thing and rates each open question LOW / MEDIUM /
HIGH by the cost of a wrong answer. An unclear issue, or any HIGH question (security, authorization, tenant isolation,
personal data, money, grading, data integrity), stops the task before coding in *Needs you* as "needs clarification";
the decision agent never answers these by itself. LOW and MEDIUM questions still go to the decision agent when it is on.
Answering resumes the task in its worktree with the plan. `JCA_SPEC_GATE=false` restores the old flow.

### Acceptance criteria proven by tests

The planner writes acceptance criteria (AC1, AC2, …). The coder reports, per criterion, the test files and a narrow
command that runs them. After the local checks pass, the daemon runs each command on the change (must pass) and on the
base commit with the new test files copied in (must fail): a test that passes on both does not prove anything.
Failing, weak or missing evidence goes back to the coder (failing within the fix rounds, weak or missing once); what
remains is listed in the report and raises the review risk. The commands come from the agent, so they only run when they
match the project's approved command patterns (**Approve commands automatically**, e.g. `npx vitest run *`,
`./mvnw -q test -Dtest=*`); others are listed as not run.

### Review risk

Every finished task gets LOW / MEDIUM / HIGH from the files it changed: auth, tenant, personal data, payments,
migrations, CI and a project's own `risk_patterns` are HIGH; only styles, docs and translations are LOW. Unproven
acceptance criteria raise it to MEDIUM and HIGH-risk agent decisions to HIGH. The dashboard shows it on the task.

### Review verdicts and stats

Finish a review with a verdict instead of only marking it done: **accepted** as is, **changed** (accepted after your
edits) or **rejected**, with a short reason. When the agent hands off, the daemon snapshots the worktree as a git tree;
at the verdict it measures how much you changed since then. `jira-codex-agent stats` shows the acceptance rate and the
lines you changed per project and coding agent.

```bash
.venv/bin/jira-codex-agent done TM-42 --verdict changed --reason "missing tenant filter"
.venv/bin/jira-codex-agent stats
```

### Take over and work without Jira

- **Take over in Terminal** (task menu) or `jira-codex-agent takeover KEY` opens the worktree with the coding agent's
  own session resumed (`codex resume`, `claude --resume`, `agy --conversation`), so you pair from where it stopped.
- **Run without Jira…** (sidebar) or `jira-codex-agent run "prompt" --title … --project …` queues a `LOCAL-n` task that
  runs like an issue in a fresh worktree, e.g. to try a prompt or an agent. `delete LOCAL-n` removes it.

### Mutation testing

Set a project's **Mutation command** (Settings → Projects, or `mutation_command` in its `project.json`) to measure
whether the tests notice when the changed code is broken on purpose. It runs after the local checks pass, outside the
agent's sandbox, with `{files}` (space separated) or `{files_comma}` replaced by the changed source files (tests
excluded), for example `npx stryker run --mutate {files_comma}` or `mutmut run --paths-to-mutate {files_comma}`. The
score is read from the output (Stryker, mutmut, "Mutation score: N%"). Below `mutation_threshold` the agent gets one
round to strengthen its tests; a score still below it raises the review risk to at least MEDIUM. Threshold 0 only
reports the score.

### Draft pull requests (on your click)

Nothing is pushed by the agent. When a task is in review, **Open draft PR…** (or `jira-codex-agent draft-pr KEY
--title "..."`) commits any uncommitted changes in its worktree (`Refs KEY` in the body), pushes the task branch to
`origin` and runs `gh pr create --draft` against the project's base branch. The description carries the summary, the
Jira link, review risk, acceptance evidence and checks. If the branch already has a PR it is only pushed. Needs the
GitHub CLI logged in (`gh auth login`); set `JCA_GH_COMMAND` if `gh` is not on the usual paths.

### Splitting an epic (you approve before Jira changes)

**Split epic…** in the sidebar (or `jira-codex-agent split EPIC-KEY --project ID`) asks the planning agent to read the
epic, its existing children and the project's repository, and propose small, ordered issues with acceptance criteria
and dependencies. Edit titles, descriptions, criteria and dependencies, untick what you do not want, then **Create N
issues in Jira**: each is created under the epic (issue type `jira_issue_type`, assigned to you if ticked) and gets a
"is blocked by" link for each dependency, so the queue works through them in order. An interrupted creation can be
retried without duplicating issues already created. `jira-codex-agent splits [EPIC]` lists proposals.

## launchd

Stop any daemon started from the app, then install the launch agent so the daemon starts at
login and restarts after a crash:

```bash
.venv/bin/jira-codex-agent install-service
```

It fills in [macos/com.jira-codex-agent.plist](macos/com.jira-codex-agent.plist) with this
virtualenv's Python and project directory. Once installed, the app's **Start daemon** button uses launchd.

## Unattended operation

The daemon is designed to work through the queue while nobody is at the Mac:

- **Blocked issues are not started.** An issue with an unfinished "is blocked by" / "depends on" link,
  a *Flagged* impediment, a status containing "Blocked" or a `blocked` label becomes `blocked`, and
  returns to the queue on the sync after the blocker is done.
- **Approvals never hang.** Requests that nobody answers within `JCA_APPROVAL_TIMEOUT_SECONDS`
  (15 min) are declined; Codex is told it runs unattended and should report instead of looping.
- **Codex's own verdict counts.** The final message is constrained by a JSON output schema. Only
  `COMPLETED` goes to *Needs review*; `PARTIAL`, `BLOCKED_*` and `NEEDS_HUMAN_REVIEW` go to *Needs you*.
- **Failures retry, then stop.** Crashes, disconnects and timeouts resume the same session with
  back-off up to `JCA_MAX_TASK_ATTEMPTS`, then become `failed`. A waiting retry never blocks other issues.
- **The Mac stays awake** (`caffeinate -i`) while a task runs or a quota reset is under six hours away.
  Closing the lid on battery still sleeps it.
- **Notifications** report tasks that are ready, need you, or failed.
- **History expires.** Logs of reviewed/skipped tasks and archived queue rows are pruned after
  `JCA_HISTORY_RETENTION_DAYS`; each task keeps at most `JCA_MAX_EVENTS_PER_TASK` log events.

### Undoing wrong work

| Command | App action | Effect |
|---|---|---|
| `retry KEY --note "…"` | Retry from scratch… | Remove worktree, the issue's local branch (including a renamed `feature/KEY-…`), logs and Codex thread; queue again with your note in the prompt |
| `skip KEY` | Discard and skip… | Same cleanup; never picked up again until `unskip KEY` |
| `delete KEY` | Delete task… | Same cleanup and forget the task; it returns if it still matches the JQL |
| `prune-history` | — | Apply the retention window now |

Select a task in the dashboard to see its Jira description, blockers, Codex report and test results.

The daemon logs to the path in `JCA_LOG_PATH`. It polls Jira only after the configured idle interval. While Codex runs it waits on the child process, and it reads quota only after successful work.

## Claude plan and review (optional)

Codex has a smaller context window, so an authenticated [Claude Code](https://claude.com/claude-code) CLI can
do the wide reading around it. Enable either pass in **Settings → Claude** or with `JCA_CLAUDE_PLAN` / `JCA_CLAUDE_REVIEW`:

```text
Claude plan (read-only) → Codex implements → COMPLETED? → Claude review (read-only)
                                                 ↑                    │ REQUEST_CHANGES
                                                 └── Codex fixes ─────┘ up to JCA_CLAUDE_REVIEW_ROUNDS
```

- Claude runs `claude -p` in the task worktree limited to `Read`, `Grep`, `Glob` and read-only git commands; it never edits files.
- The plan is added to the Codex prompt and kept for resumed runs.
- Blocker or major findings go back to the same Codex session. If they remain after the allowed rounds, the task goes to *Needs you*.
- Before every pass the daemon reads your Claude plan's limits with `claude -p /usage` (no model request). When the
  remaining 5-hour or weekly share is at or below `JCA_CLAUDE_QUOTA_REMAINING_THRESHOLD` /
  `JCA_CLAUDE_QUOTA_WEEKLY_REMAINING_THRESHOLD`, the pass is skipped so the rest stays for your own Claude work.
  The dashboard shows Claude's quota next to Codex's.
- If Claude is missing, low on quota or fails, Codex continues alone and the event appears in the task log.

### Agents per job (Codex, Claude Code, Antigravity)

**Settings → Agents** picks the agent and model for each job; the switches turn the optional jobs on
(`JCA_CLAUDE_PLAN`, `JCA_CLAUDE_REVIEW`, `JCA_CLAUDE_FRONTEND`, `JCA_CLAUDE_DECIDE`, names kept for existing configs):

| Job | Agents | Default | Settings |
|---|---|---|---|
| Plan (read-only, also classifies the issue) | Claude, Antigravity | Claude · Opus | `JCA_PLAN_AGENT`, `JCA_PLAN_MODEL`, `JCA_PLAN_EFFORT` |
| Backend (or the whole issue) | Codex, Claude Code, Antigravity | Codex · `JCA_CODEX_MODEL` / effort | `JCA_BACKEND_AGENT`, `_MODEL`, `_EFFORT` |
| Frontend | Antigravity, Claude Code, Codex | Antigravity · Gemini 4 Hydrogen (High) | `JCA_FRONTEND_AGENT`, `_MODEL`, `_EFFORT` |
| Review (read-only) | Claude, Antigravity | Claude | `JCA_REVIEW_AGENT`, `_MODEL`, `_EFFORT` |
| Decisions (read-only) | Claude, Antigravity | Claude | `JCA_DECIDE_AGENT`, `_MODEL`, `_EFFORT` |

An empty model uses the agent's default (`JCA_CLAUDE_MODEL`, `JCA_ANTIGRAVITY_MODEL`, `JCA_CODEX_MODEL`). Gemini 4 Hydrogen
(High) is the default for UI work because it ranks highest on WebDev Arena among the models an Antigravity plan offers and
uses less quota than XHigh.

With frontend routing on, the planner (or a short read-only pass) classifies each issue:

```text
frontend  → frontend agent implements → Needs review
backend   → backend agent implements → review / fixes in the same session → Needs review
fullstack → backend agent implements the server side → review / fixes → frontend agent builds the UI on top → Needs review
```

- Every coder gets the same task prompt (including **UI QUALITY** and **VISUAL DESIGN AND IMAGERY**), the same report schema
  with its `images` slots, local checks and decision rounds, and its session is resumed after interruptions and answers.
- Claude Code and Antigravity edit the worktree directly, without Codex's sandbox, and may run any command except
  history-changing git commands (`commit`, `push`, `reset`, `rebase`, `merge`, `checkout`, `switch`, `stash`; Antigravity
  also `clean`). Read-only jobs may only read the worktree and run read-only git commands. Coding is bounded by
  `JCA_MAX_TASK_SECONDS`.
- Antigravity runs `agy --print` headless with `--output-format stream-json`, a JSON schema and per-run permission rules;
  `JCA_ANTIGRAVITY_COMMAND` defaults to `~/.local/bin/agy`. Run `agy` once in Terminal to sign in.
- Fallbacks: Claude's reserved quota, a missing CLI, or Antigravity reporting quota/rate-limit/sign-in errors when it
  starts hands the work to the backend agent (or Codex). Frontend-only work by its own agent is reviewed by a human.
- Each task records who did each job (`agents`: agent, model, effort, tokens, passes); the task details show it under
  **Who did what**, e.g. `PLAN · Claude · Opus`, `BE · Codex · GPT-6.1 Sol · High`, `FE · Antigravity · Gemini 4 Hydrogen (High)`.

## Local checks (save agent tokens)

Full builds and test suites flood an agent's context with logs. Set the commands per project (**Settings → Projects →
Local checks**, or `verify_commands` in `project.json`) and the daemon runs them itself in the worktree after Codex or
Claude reports COMPLETED:

- Agents are told not to run full builds/suites, only narrow checks (one test file, one type-check) while coding.
- Commands run in order through your login shell (same PATH as Terminal) and stop at the first failure.
- A failure goes back to the same agent session as a trimmed excerpt (error lines plus the log tail, about 6 KB at most)
  for up to `JCA_VERIFY_FIX_ROUNDS` (default 2) rounds; still failing → the report becomes PARTIAL and goes to *Needs you*.
- Passing commands are added to the report's tests. Checks run before Claude's review, so the review never reads a broken
  build, and again after every fix.
- Include setup in the list when a fresh worktree needs it, e.g. `pnpm install --frozen-lockfile`.
- **Run only what the task touched** and leave the full suite to CI: in a command, `{tests}` stands for the test files
  the task changed or added, `{sources}` for its changed non-test code, `{files}` for both and `{changed}` for every
  changed file of any type, styles, JSON and Markdown included (space separated and
  shell-quoted; `{tests_comma}`, `{sources_comma}`, `{files_comma}` join them with commas; `{tests_names}` gives file
  names without folder or extension, comma separated, i.e. JVM test class names). Add `:glob` to keep only matching
  paths in a monorepo, e.g. `{tests_names:apps/core-service/*}`. Deleted files are left out.
  A command whose placeholder matches no changed file is skipped and listed as `SKIPPED` in the report. They are
  refilled after every fix round. Examples:
  - `uv run pytest {tests}`: only the test files the task wrote or edited.
  - `npx vitest related --run --passWithNoTests {files}`: tests that import the changed files.
  - `npx jest --findRelatedTests --passWithNoTests {files}`.
  - `cd apps/api && ./mvnw -B test -Dtest={tests_names:apps/api/*} -Dsurefire.failIfNoSpecifiedTests=false`.
  - `pnpm exec prettier --check --ignore-unknown --no-error-on-unmatched-pattern {changed}`: format only what changed.
  - `: {changed:apps/web/*} && pnpm --filter ./apps/web build`: a no-op `:` gates a command on a folder, so a
    monorepo lints and builds only the apps the task touched.
  Keep unscoped commands such as a type-check or build in the list if you want them on every task.
- A failure whose log reports per-test timeouts (e.g. Vitest's `Test timed out in 5000ms`) is rerun
  `JCA_VERIFY_FLAKY_RETRIES` times (default 1) before it is blamed, without spending a fix round; a rerun that
  passes is listed in the report as an unstable check instead of ending the task PARTIAL.
- A PARTIAL report whose `blockers` list is empty (only BLOCKED checks remain) is verified here like
  `sandbox_blocked_only`, and upgraded to COMPLETED when the checks pass.

### Recheck and dependency resume

- **Recheck without agent** (task menu, or `recheck:<KEY>` on the control socket): for a PARTIAL task whose code is
  done but whose checks timed out or were blocked. The daemon reruns the local checks and UI capture on the existing
  worktree with no agent turn; passing sends it on to review as COMPLETED, and only a real failure wakes the agent in its
  own session. Tasks with open questions must be answered instead.
- **Dependency resume:** a `BLOCKED_DEPENDENCY` task whose blockers name other issues (e.g. `TM-103`) is resumed
  automatically once all of them are Done in Jira and its own Jira links show no unfinished blocker. Its worktree is
  first rebased onto the fetched base with `--autostash`, keeping uncommitted work; if a file changed both in the task
  and on the base, nothing is touched and you are notified. Each set of dependencies triggers one automatic resume.

### UI screenshots by the daemon

Agents do not start dev servers, drive browsers or look at screenshots. For each changed screen and state they add an
item to `ui_captures` in their report: the built portal directory (e.g. `apps/teacher-web/dist`), the route,
localStorage entries and the API mocks it needs. After the local checks pass (they include the web build), the daemon
renders each item in headless Google Chrome at 360 and 1280 px, plus the declared main action focused:

- No dev server or backend: files come from the build, API calls from the mocks; unmocked API calls are listed.
- Horizontal overflow, partly overlapping controls and page errors fail like a check and go back to the agent.
  Fully contained controls (a show-password button inside an input) are not flagged.
- PNGs land in `.ui-evidence/auto/` and are listed in the report's `screenshots`, so only the reviewer opens them.
- `playwright-core` is installed once into `<data dir>/ui-capture` with npm; no browser download (it uses Chrome).
- If the capture cannot run, it is recorded as BLOCKED and the task continues; the human checks the UI.

Turn it off per project with `"ui_capture": false` (**Settings → Projects**), e.g. for repositories without a web UI.

### Codex sandbox network

`JCA_CODEX_NETWORK_ACCESS` (default `false`, **Settings → Automation → Approvals**) opens sockets in Codex's
`workspace-write` sandbox. It is not needed for Docker-backed checks or UI screenshots, which the daemon runs itself;
turning it on lets the agent run them in its own context and spend tokens on their logs.

## Lively UI and images

The default prompt's **VISUAL DESIGN AND IMAGERY** rules ask for hierarchy, cards, icons and purposeful images instead of
plain text. Images come from repository assets, from free-licensed web images whose URL the agent actually opened, or
as a placeholder with a fallback plus an English generation prompt. Every slot is listed in the report's `images`
(placement, target path, aspect ratio, URL + license or prompt). The task detail shows them with **Copy prompt** and
**Copy path**, so you generate the image during review and save it at that path; no code change is needed. When a task finishes the daemon checks
every slot's file in the worktree (whatever source the agent claimed) and the app marks each one **Missing file** or
**File present**, re-checked live, so a slot flips to present as soon as you save the generated image. Custom prompts
saved earlier get this section appended automatically.

## Native macOS UI

The SwiftUI app provides both a menu-bar controller and a full dashboard. It shows the current issue, queue, review and failure counts, task worktrees, and supports pause/resume. It communicates only through the daemon's local Unix socket.

Build the signed local app bundle:

```bash
macos/JiraCodexAgentUI/build-app.sh
open 'macos/JiraCodexAgentUI/dist/Jira Codex Agent.app'
```

Use **Accounts & Settings** in the app to configure the Jira URL, email, API token, projects and Codex CLI. When more than
one project exists, the dashboard can filter tasks by project and labels each task with its project. The Jira token is written to `~/.config/jira-codex-agent/config.env` with file mode `0600`; environment variables still take precedence. The Codex sign-in button starts the official browser-based `codex login` flow and credentials remain managed by Codex itself.

The app expects the default socket at `~/.local/share/jira-codex-agent/agent.sock`. If `JCA_SOCKET_PATH` is customized, enter the same path under Advanced. Restart the daemon after saving configuration. The **Start daemon** button uses the `com.jira-codex-agent` launchd service, so install the launch agent first if you want that button to work.

The UI requires macOS 13 or newer. Its source is a standalone Swift package under `macos/JiraCodexAgentUI`, so it can also be opened directly in Xcode.

### Codex approvals

The dashboard polls pending approvals every two seconds and shows the task, command,
working directory, reason, and full request details. Choose **Approve** or **Decline**;
requests are never automatically accepted. Command/file approvals apply to one request;
explicit permission grants apply only to the current turn, never the whole session.
Existing Codex execution-policy rules still apply to ordinary sandboxed commands.
Human wait time does not count against the task execution timeout, and the scheduler
does not start another task while waiting. Closing the dashboard leaves the request
pending; stopping the daemon cancels pending approvals and preserves the worktree and
thread for resume. Restarted threads may ask for approval again. Unknown interactive
request types fail explicitly without silently granting access.

After upgrading, reopen the rebuilt application and restart the daemon. There is no
fallback to the noninteractive runner if app-server fails. This integration follows
the [official app-server protocol](https://learn.chatgpt.com/docs/app-server).

## Safety and behavior

- Every Jira issue gets branch `codex/<issue-key>` and its own worktree in its project's repository.
- Codex sessions reporting `COMPLETED` become `review`; other reports become `needs_human`; failures retry and are finally retained as `failed` with diagnostics.
- Quota lookup failure is non-fatal. The quota protocol is versioned with the locally installed Codex CLI, so the agent reports it as unavailable and continues conservatively.
- Set `JCA_DRY_RUN=true` to inspect queue discovery without creating worktrees or invoking Codex.

Run tests with `pytest`.
