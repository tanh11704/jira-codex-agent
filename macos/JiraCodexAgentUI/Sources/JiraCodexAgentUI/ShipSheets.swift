import SwiftUI

/// Commit, push and open a draft pull request for a finished task, only when you ask for it.
struct DraftPRSheet: View {
    @EnvironmentObject private var store: AgentStore
    @Environment(\.dismiss) private var dismiss
    let task: AgentTask
    @State private var title = ""
    @State private var isSending = false
    @State private var url: String?
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Draft pull request for \(task.issueKey)").font(.title3.bold())
            if let url, let link = URL(string: url) {
                Label("Opened as a draft", systemImage: "checkmark.circle.fill").foregroundStyle(.green)
                Link(url, destination: link).lineLimit(1).truncationMode(.middle)
                HStack {
                    Spacer()
                    Button("Open in browser") { NSWorkspace.shared.open(link) }
                    Button("Done") { dismiss() }.keyboardShortcut(.defaultAction)
                }
            } else {
                Text("Commits any uncommitted changes in the worktree, pushes the task branch to origin and opens a draft PR against the project's base branch with gh. The description carries the summary, review risk, acceptance evidence and checks. If a PR for the branch exists, the branch is only pushed.")
                    .font(.callout).foregroundStyle(.secondary)
                TextField("Title", text: $title)
                if let error {
                    Text(error).font(.caption).foregroundStyle(.red).textSelection(.enabled)
                }
                HStack {
                    Spacer()
                    Button("Cancel", role: .cancel) { dismiss() }
                        .keyboardShortcut(.cancelAction)
                    Button(isSending ? "Pushing…" : "Push and open draft") {
                        isSending = true
                        error = nil
                        Task {
                            do { url = try await store.openDraftPR(task, title: title) }
                            catch { self.error = error.localizedDescription }
                            isSending = false
                        }
                    }
                    .keyboardShortcut(.defaultAction)
                    .disabled(isSending || title.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
        }
        .padding(22)
        .frame(width: 520)
        .onAppear { title = "\(task.summary) (\(task.issueKey))" }
    }
}

/// Split an epic: the planner proposes issues, you edit them, and only then are they created in Jira.
struct EpicSplitSheet: View {
    @EnvironmentObject private var store: AgentStore
    @Environment(\.dismiss) private var dismiss
    @State private var epic = ""
    @State private var project: String?
    @State private var tickets: [SplitTicket] = []
    @State private var loadedFor: String?
    @State private var assignToMe = true
    @State private var isSending = false
    @State private var error: String?

    private var key: String { epic.trimmingCharacters(in: .whitespaces).uppercased() }
    private var split: EpicSplit? { store.splits.first { $0.epicKey == key } }
    private var included: Int { tickets.filter(\.include).count }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Split epic").font(.title3.bold())
            HStack {
                TextField("Epic key, e.g. TM-120", text: $epic)
                    .frame(width: 180)
                if store.projects.filter(\.enabled).count > 1 {
                    Picker("Repository", selection: $project) {
                        ForEach(store.projects.filter(\.enabled)) { item in
                            Text(item.title).tag(String?.some(item.id))
                        }
                    }
                    .frame(maxWidth: 240)
                }
                Button(split == nil || split?.state == "failed" ? "Propose split" : "Propose again") { propose() }
                    .disabled(key.isEmpty || isSending || ["proposing", "creating"].contains(split?.state ?? ""))
                Spacer()
            }
            if !store.splits.isEmpty && split == nil {
                HStack(spacing: 6) {
                    Text("Earlier:").font(.caption).foregroundStyle(.secondary)
                    ForEach(store.splits.prefix(6)) { item in
                        Button("\(item.epicKey) · \(item.state)") { epic = item.epicKey }
                            .buttonStyle(.link).font(.caption)
                    }
                }
            }
            content
            if let error {
                Text(error).font(.caption).foregroundStyle(.red).textSelection(.enabled)
            }
            HStack {
                if let split, !["proposing", "creating"].contains(split.state) {
                    Button("Forget proposal", role: .destructive) {
                        Task { await store.deleteSplit(epic: split.epicKey); tickets = []; loadedFor = nil }
                    }
                }
                Spacer()
                Button("Close", role: .cancel) { dismiss() }
                    .keyboardShortcut(.cancelAction)
                if split?.state == "draft" || (split?.state == "failed" && !tickets.isEmpty) {
                    Toggle("Assign to me", isOn: $assignToMe)
                    Button(isSending ? "Creating…" : "Create \(included) issue(s) in Jira") { create() }
                        .keyboardShortcut(.defaultAction)
                        .disabled(isSending || included == 0)
                }
            }
        }
        .padding(22)
        .frame(width: 760, height: 620)
        .onAppear { project = store.projects.first(where: \.enabled)?.id }
        .task {
            while !Task.isCancelled {
                await store.refreshSplits()
                if let split, loadedFor != split.epicKey + split.state, let proposal = split.proposal {
                    tickets = proposal.tickets
                    loadedFor = split.epicKey + split.state
                }
                do { try await Task.sleep(for: .seconds(2)) } catch { break }
            }
        }
    }

    @ViewBuilder private var content: some View {
        switch split?.state {
        case nil:
            placeholder("The planner reads the epic, its existing child issues and the repository, then proposes issues small enough for the agent, in order. Nothing is written to Jira until you press Create.", symbol: "square.split.2x2")
        case "proposing":
            VStack(spacing: 10) {
                ProgressView()
                Text("The planner is reading \(key) and the repository…").foregroundStyle(.secondary)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        case "created":
            VStack(alignment: .leading, spacing: 6) {
                Label("Created in Jira", systemImage: "checkmark.circle.fill").foregroundStyle(.green)
                ForEach(tickets.filter(\.include)) { ticket in
                    if let created = split?.created?[ticket.ref] {
                        HStack {
                            if let url = store.jiraIssueURL(key: created) { Link(created, destination: url) }
                            else { Text(created) }
                            Text(ticket.summary).foregroundStyle(.secondary)
                        }
                    }
                }
                Text("They wait in the queue when your project's JQL matches them; dependent issues stay blocked until their blockers are done.")
                    .font(.caption).foregroundStyle(.secondary)
                Spacer()
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        default:
            editor
        }
    }

    private var editor: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let split, split.state == "failed" {
                Text("Failed: \(split.error ?? "unknown error")" + ((split.created ?? [:]).isEmpty ? ""
                     : " — \(split.created!.count) issue(s) already exist and will not be created again."))
                    .font(.caption).foregroundStyle(.orange)
            }
            if let summary = split?.summary { Text(summary).font(.callout) }
            ForEach(split?.proposal?.notes ?? [], id: \.self) { note in
                Label(note, systemImage: "questionmark.circle").font(.caption).foregroundStyle(.orange)
            }
            List {
                ForEach($tickets) { $ticket in
                    VStack(alignment: .leading, spacing: 4) {
                        HStack {
                            Toggle("", isOn: $ticket.include).labelsHidden()
                            Text(ticket.ref).font(.caption.monospaced()).foregroundStyle(.secondary)
                            TextField("Title", text: $ticket.summary)
                            if let created = split?.created?[ticket.ref] {
                                Text(created).font(.caption).foregroundStyle(.green)
                            }
                            Text(ticket.area).font(.caption2).foregroundStyle(.secondary)
                        }
                        TextField("Description", text: $ticket.description, axis: .vertical)
                            .lineLimit(2...5).font(.caption)
                        TextField("Acceptance criteria, one per line", text: Binding(
                            get: { ticket.acceptance.joined(separator: "\n") },
                            set: { ticket.acceptance = $0.split(separator: "\n").map(String.init) }), axis: .vertical)
                            .lineLimit(1...4).font(.caption)
                        TextField("Depends on (refs, comma separated)", text: Binding(
                            get: { ticket.dependsOn.joined(separator: ", ") },
                            set: { ticket.dependsOn = $0.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }
                                .filter { !$0.isEmpty } }))
                            .font(.caption)
                    }
                    .opacity(ticket.include ? 1 : 0.45)
                    .padding(.vertical, 4)
                }
            }
            .listStyle(.inset)
        }
    }

    private func placeholder(_ text: String, symbol: String) -> some View {
        VStack(spacing: 10) {
            Image(systemName: symbol).font(.largeTitle).foregroundStyle(.secondary)
            Text(text).font(.callout).foregroundStyle(.secondary).multilineTextAlignment(.center).frame(maxWidth: 460)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func propose() {
        error = nil
        loadedFor = nil
        tickets = []
        Task {
            do { try await store.requestSplit(epic: key, project: project) }
            catch { self.error = error.localizedDescription }
        }
    }

    private func create() {
        isSending = true
        error = nil
        Task {
            do {
                _ = try await store.createSplit(epic: key, tickets: tickets, assignToMe: assignToMe)
                loadedFor = nil
            } catch { self.error = error.localizedDescription }
            isSending = false
        }
    }
}
