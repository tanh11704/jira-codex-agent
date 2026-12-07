import SwiftUI

/// Finish a review with a verdict; the daemon measures how much you changed the agent's work for the stats.
struct ReviewVerdictSheet: View {
    @EnvironmentObject private var store: AgentStore
    @Environment(\.dismiss) private var dismiss
    let task: AgentTask
    @State private var verdict = "accepted"
    @State private var reason = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Finish review of \(task.issueKey)").font(.title3.bold())
            Text(task.summary).foregroundStyle(.secondary).lineLimit(2)
            Picker("Verdict", selection: $verdict) {
                Text("Accepted as is").tag("accepted")
                Text("Accepted after my edits").tag("changed")
                Text("Rejected").tag("rejected")
            }
            .pickerStyle(.radioGroup)
            TextField(verdict == "accepted" ? "Note (optional)" : "What was wrong, in a few words",
                      text: $reason, axis: .vertical)
                .lineLimit(2...4)
            Text("Your edits since the agent finished are measured from the worktree, so finish the review before removing it. Verdicts appear in `jira-codex-agent stats` per project and agent.")
                .font(.caption).foregroundStyle(.secondary)
            HStack {
                Spacer()
                Button("Cancel", role: .cancel) { dismiss() }
                    .keyboardShortcut(.cancelAction)
                Button("Finish review") {
                    let verdict = verdict, reason = reason
                    dismiss()
                    Task { await store.finishReview(task, verdict: verdict, reason: reason) }
                }
                .keyboardShortcut(.defaultAction)
                .disabled(verdict != "accepted" && reason.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        }
        .padding(22)
        .frame(width: 440)
    }
}

/// Queue work without a Jira issue, e.g. to try a prompt or an agent on a repository.
struct LocalTaskSheet: View {
    @EnvironmentObject private var store: AgentStore
    @Environment(\.dismiss) private var dismiss
    @State private var title = ""
    @State private var prompt = ""
    @State private var project: String?
    @State private var isSending = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Run without Jira").font(.title3.bold())
            Text("Runs like a Jira issue (plan, coding, checks, review) in a fresh worktree, as LOCAL-n. Delete it to remove the worktree and branch.")
                .font(.callout).foregroundStyle(.secondary)
            if store.projects.count > 1 {
                Picker("Project", selection: $project) {
                    ForEach(store.projects.filter(\.enabled)) { item in
                        Text(item.title).tag(String?.some(item.id))
                    }
                }
            }
            TextField("Title", text: $title)
            TextEditor(text: $prompt)
                .font(.body)
                .frame(minHeight: 160)
                .overlay(RoundedRectangle(cornerRadius: 6).stroke(.separator))
                .accessibilityLabel("What the agent should do")
            HStack {
                Spacer()
                Button("Cancel", role: .cancel) { dismiss() }
                    .keyboardShortcut(.cancelAction)
                Button(isSending ? "Queuing…" : "Queue task") {
                    isSending = true
                    Task {
                        let key = await store.runLocal(prompt: prompt, title: title, project: project)
                        isSending = false
                        if key != nil { dismiss() }
                    }
                }
                .keyboardShortcut(.defaultAction)
                .disabled(isSending || prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                          || store.connection != .online)
            }
        }
        .padding(22)
        .frame(width: 520)
        .onAppear { project = store.projects.first(where: \.enabled)?.id }
    }
}
