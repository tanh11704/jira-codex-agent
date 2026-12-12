import SwiftUI

/// Settings → Projects: the list of projects on the left, the selected one's settings on the right.
struct ProjectsSettings: View {
    @EnvironmentObject private var store: AgentStore

    var body: some View {
        HStack(spacing: 0) {
            sidebar
                .frame(width: 190)
            Divider()
            if let index = store.projects.firstIndex(where: { $0.id == store.selectedProjectID }) {
                ProjectEditor(project: $store.projects[index])
                    .id(store.projects[index].id)
            } else {
                VStack(spacing: 10) {
                    Image(systemName: "folder.badge.plus").font(.largeTitle).foregroundStyle(.secondary)
                    Text("No project yet").font(.headline)
                    Text("A project is one Jira query and the local clone the agent works in.")
                        .font(.callout).foregroundStyle(.secondary).multilineTextAlignment(.center)
                    Button("Add project") { store.addProject() }
                        .buttonStyle(.borderedProminent)
                }
                .padding(32)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
    }

    private var sidebar: some View {
        VStack(spacing: 0) {
            List(selection: $store.selectedProjectID) {
                ForEach(store.projects) { project in
                    HStack(spacing: 8) {
                        Image(systemName: project.problem == nil ? "folder.fill" : "exclamationmark.triangle.fill")
                            .foregroundStyle(project.problem == nil ? AppTheme.accent : .orange)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(project.title).lineLimit(1)
                            Text(project.enabled ? project.baseBranch : "Off")
                                .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                        }
                    }
                    .opacity(project.enabled ? 1 : 0.55)
                    .tag(project.id)
                }
                ForEach(store.projectErrors.keys.sorted(), id: \.self) { folder in
                    Label(folder, systemImage: "xmark.octagon.fill")
                        .foregroundStyle(.red)
                        .help(store.projectErrors[folder] ?? "")
                }
            }
            .listStyle(.sidebar)
            Divider()
            HStack(spacing: 2) {
                Button { store.addProject() } label: { Image(systemName: "plus").frame(width: 22, height: 20) }
                    .help("Add project")
                Button {
                    if let id = store.selectedProjectID { store.removeProject(id) }
                } label: { Image(systemName: "minus").frame(width: 22, height: 20) }
                    .help("Remove project (its tasks, worktrees and branches are kept)")
                    .disabled(store.selectedProjectID == nil)
                Spacer()
                Button {
                    if let id = store.selectedProjectID { store.moveProject(id, by: -1) }
                } label: { Image(systemName: "chevron.up").frame(width: 22, height: 20) }
                    .help("Earlier in the queue when two queries match the same issue")
                    .disabled(store.selectedProjectID == store.projects.first?.id)
                Button {
                    if let id = store.selectedProjectID { store.moveProject(id, by: 1) }
                } label: { Image(systemName: "chevron.down").frame(width: 22, height: 20) }
                    .disabled(store.selectedProjectID == store.projects.last?.id)
                Button { store.revealProjects() } label: { Image(systemName: "folder").frame(width: 22, height: 20) }
                    .help("Show the project files in Finder")
            }
            .buttonStyle(.borderless)
            .padding(6)
        }
    }
}

private struct ProjectEditor: View {
    @EnvironmentObject private var store: AgentStore
    @Binding var project: ProjectConfig

    var body: some View {
        Form {
            Section {
                TextField("Name", text: $project.name)
                Toggle("Pick up issues from this project", isOn: $project.enabled)
                if let problem = project.problem {
                    Label(problem, systemImage: "exclamationmark.triangle.fill")
                        .font(.caption).foregroundStyle(.orange)
                }
            } header: {
                Text("Project · \(project.id)")
            }
            Section {
                TextField("JQL", text: $project.jiraJQL, axis: .vertical)
                    .lineLimit(2...4)
            } header: {
                Text("Jira query")
            } footer: {
                Text("Issues this query finds are worked on in this project's repository. When two projects match the same issue, the one higher in the list takes it.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("Repository") {
                HStack {
                    TextField("Local clone", text: $project.repository)
                    Button("Choose…") { store.chooseRepository(for: project.id) }
                }
                TextField("Base branch", text: $project.baseBranch)
                TextField("Worktree folder (optional)", text: $project.worktreeRoot,
                          prompt: Text("~/.local/share/jira-codex-agent/worktrees/\(project.id)"))
                TextField("Report language", text: $project.language, prompt: Text("Vietnamese"))
            }
            Section {
                TextEditor(text: $project.verifyCommands)
                    .font(.system(.body, design: .monospaced))
                    .frame(minHeight: 80)
                    .accessibilityLabel("Local check commands, one per line")
                TextField("Base worktree setup (optional)", text: $project.baselineSetupCommand,
                          prompt: Text("e.g. pnpm install --frozen-lockfile"))
                    .font(.system(.body, design: .monospaced))
            } header: {
                Text("Local checks")
            } footer: {
                Text("One shell command per line (e.g. npm ci, npm run build, npm test, ./gradlew check), run in order in the task worktree after the agent reports COMPLETED, outside its sandbox. On failure only the trimmed error output goes back to the agent. {tests}, {sources}, {files} or {changed} (any file type) run a command only on what the task changed (e.g. uv run pytest {tests}, npx vitest related --run {files}, npx prettier --check --ignore-unknown {changed}) and skip it when nothing matches; leave the full suite to CI. Lines starting with # are ignored. Leave empty to let agents run checks themselves.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section {
                Toggle("Capture changed UI screens", isOn: $project.uiCapture)
                TextEditor(text: $project.autoApproveCommands)
                    .font(.system(.body, design: .monospaced))
                    .frame(minHeight: 60)
                    .accessibilityLabel("Commands approved automatically, one pattern per line")
            } header: {
                Text("UI screenshots and approvals")
            } footer: {
                Text("Turn screenshots off for repositories without a web UI. The list below holds command patterns approved without you, one per line, * matches anything (e.g. ./mvnw *, npx vitest run *). Acceptance-test commands from the agent's report run outside its sandbox only when they match one of these. Commands with ;, |, redirects, & or $( ) never match.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section {
                TextEditor(text: $project.riskPatterns)
                    .font(.system(.body, design: .monospaced))
                    .frame(minHeight: 50)
                    .accessibilityLabel("Path patterns that make a change high risk, one per line")
            } header: {
                Text("High-risk paths")
            } footer: {
                Text("Besides auth, tenant, personal data, payments and migrations (always HIGH), changes to these paths are labelled HIGH risk for review, e.g. src/grading/*. One pattern per line.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section {
                TextField("Mutation command (optional)", text: $project.mutationCommand,
                          prompt: Text("e.g. npx stryker run --mutate {files_comma}"))
                    .font(.system(.body, design: .monospaced))
                Stepper(value: $project.mutationThreshold, in: 0...100, step: 5) {
                    Text(project.mutationThreshold == 0 ? "Threshold: report only" : "Threshold: \(project.mutationThreshold)%")
                }
                .disabled(project.mutationCommand.trimmingCharacters(in: .whitespaces).isEmpty)
            } header: {
                Text("Mutation testing")
            } footer: {
                Text("Runs after the local checks pass, on the source files the task changed: {files} (space separated) or {files_comma}. The score is read from the output (Stryker, mutmut, PIT…). Below the threshold the agent gets one round to strengthen its tests, then the review is labelled at least MEDIUM risk.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section {
                TextField("Issue type for split issues", text: $project.jiraIssueType, prompt: Text("Task"))
            } header: {
                Text("Epic splitting")
            } footer: {
                Text("Issues created when you approve an epic split (Split epic… in the task list) get this Jira issue type, the epic as parent, and Blocks links for their dependencies.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section {
                TextEditor(text: $project.taskPrompt)
                    .font(.system(.body, design: .monospaced))
                    .frame(minHeight: 260)
                    .accessibilityLabel("Task prompt instructions")
            } header: {
                HStack {
                    Text("Task prompt")
                    Spacer()
                    Button("Restore default") { project.taskPrompt = AgentStore.defaultTaskPrompt }
                        .buttonStyle(.borderless)
                        .disabled(project.taskPrompt == AgentStore.defaultTaskPrompt)
                }
            } footer: {
                Text("This repository's rules for the coding agents: architecture, conventions, branch naming, commands. The Jira issue, project, base branch and report language are added automatically. The default is generic and reads the repository's AGENTS.md, CONTRIBUTING.md and README.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section {
                TextEditor(text: $project.decidePrompt)
                    .font(.system(.body, design: .monospaced))
                    .frame(minHeight: 160)
                    .accessibilityLabel("Product owner prompt")
            } header: {
                HStack {
                    Text("Product owner prompt")
                    Spacer()
                    Button("Restore default") { project.decidePrompt = AgentStore.defaultDecidePrompt }
                        .buttonStyle(.borderless)
                        .disabled(project.decidePrompt == AgentStore.defaultDecidePrompt)
                }
            } footer: {
                Text("How the decision agent (Agents → Decisions) settles open questions for this project.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            .disabled(!store.claudeDecide)
        }
        .formStyle(.grouped)
    }
}
