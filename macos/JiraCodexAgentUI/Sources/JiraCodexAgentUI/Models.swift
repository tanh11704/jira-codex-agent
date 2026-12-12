import Foundation

struct QuotaWindowInfo: Decodable {
    let used_percent: Int
    let window_minutes: Int?
    let resets_at: String?
    var remaining: Int { 100 - used_percent }
    var resetDate: Date? {
        guard let resets_at else { return nil }
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter.date(from: resets_at) ?? ISO8601DateFormatter().date(from: resets_at)
    }
}

struct QuotaInfo: Decodable {
    let primary: QuotaWindowInfo?
    let secondary: QuotaWindowInfo?
    let ordinary_usage_allowed: Bool?
    let error: String?
    var fiveHour: QuotaWindowInfo? {
        [primary, secondary].compactMap { $0 }.first { $0.window_minutes == 300 }
    }
    var weekly: QuotaWindowInfo? {
        [primary, secondary].compactMap { $0 }.first { $0.window_minutes == 10080 }
    }
}

struct ClaudeQuotaResponse: Decodable {
    let snapshot: QuotaInfo?
    let checkedAt: String?
    let fiveHourThreshold: Int
    let weeklyThreshold: Int
}

struct QuotaResponse: Decodable {
    let snapshot: QuotaInfo?
    let checkedAt: String?
    let fiveHourThreshold: Int
    let weeklyThreshold: Int
    /// Present only while a Claude pass is enabled.
    let claude: ClaudeQuotaResponse?
}

struct CodexApproval: Decodable, Identifiable {
    let id: String
    let kind: String
    let threadId: String?
    let command: String?
    let cwd: String
    let reason: String?
    let details: String
    let changes: String
    let scope: String
}

struct ApprovalsResponse: Decodable {
    let approvals: [CodexApproval]
}

struct TaskReportTest: Codable, Hashable {
    let command: String
    let result: String
}

/// A decision Codex could not make on its own.
struct ReportQuestion: Codable, Hashable {
    let id: String
    let question: String
    let context: String?
    let options: [String]?
}

/// An approval request declined because nobody answered in time; it can be allowed for the resumed run.
struct DeclinedApproval: Codable, Hashable {
    let kind: String
    let command: String?
    let cwd: String?
    let reason: String?

    var title: String {
        if let command, !command.isEmpty { return command }
        if kind.contains("fileChange") { return "File changes outside the workspace" }
        if kind.contains("permissions") { return "Additional permissions" }
        return kind
    }
}

struct DecisionAnswer: Codable, Hashable {
    let question: String
    let answer: String
    // Set when the agent decided instead of a human.
    let rationale: String?
    let confidence: String?
    let sources: [String]?
    let assumptions: [String]?
    let acceptance: [String]?
    let risk: String?  // LOW | MEDIUM | HIGH: impact if the decision is wrong

    /// Worth checking first: high impact if wrong, or a judgement call.
    var needsAttention: Bool { risk == "HIGH" || confidence == "low" }

    var riskLabel: String? {
        switch risk {
        case "HIGH": return "High risk"
        case "MEDIUM": return "Medium risk"
        case "LOW": return "Low risk"
        default: return nil
        }
    }

    var confidenceLabel: String {
        switch confidence {
        case "high": return "High confidence"
        case "medium": return "Medium confidence"
        case "low": return "Low confidence"
        default: return confidence ?? ""
        }
    }
}

/// One round of answers a human gave before resuming.
struct HumanDecision: Codable, Hashable {
    let answeredAt: String
    let answers: [DecisionAnswer]
    let note: String?
    let by: String?  // "agent" or "human"; older rows are human
    let stage: String?  // plan | report | manual, for agent decisions

    var isAgent: Bool { by == "agent" }

    enum CodingKeys: String, CodingKey {
        case answeredAt = "answered_at"
        case answers, note, by, stage
    }
}

/// Structured final report the coding agent returns through the output schema.
struct TaskReport: Codable, Hashable {
    let status: String
    let summary: String?
    let blockers: [String]?
    let questions: [ReportQuestion]?
    let tests: [TaskReportTest]?
    let images: [ReportImage]?
    let branch: String?
    let report: String?
    let acceptance: [AcceptanceEvidence]?
    /// The planner stopped before coding to ask for clarification.
    let specGate: Bool?

    enum CodingKeys: String, CodingKey {
        case status, summary, blockers, questions, tests, images, branch, report, acceptance
        case specGate = "spec_gate"
    }
}

/// One acceptance criterion and the automated test that proves it, as the daemon verified it.
struct AcceptanceEvidence: Codable, Hashable {
    let id: String?
    let criterion: String?
    let tests: [String]?
    let command: String?
    let note: String?
    let status: String?

    var label: String {
        switch status {
        case "PROVEN": return "Proven: fails on base, passes on the change"
        case "PASSES": return "Passes (base not compared)"
        case "PASSES_ON_BASE": return "Weak: also passes on base"
        case "FAILS": return "Fails on the change"
        case "NOT_RUN": return "Not run: command not approved for this project"
        case "UNTESTED": return "No automated test"
        default: return status ?? "Not verified"
        }
    }

    var isProven: Bool { status == "PROVEN" || status == "PASSES" }
}

/// How carefully the change should be reviewed, judged by the daemon from the files it touches.
struct TaskRisk: Codable, Hashable {
    let level: String
    let reasons: [String]
    let files: Int?
}

/// The human's verdict when the review was finished.
struct ReviewOutcome: Codable, Hashable {
    struct Changes: Codable, Hashable {
        let files: Int?
        let insertions: Int?
        let deletions: Int?
    }

    let verdict: String
    let reason: String?
    let humanChanges: Changes?

    enum CodingKeys: String, CodingKey {
        case verdict, reason
        case humanChanges = "human_changes"
    }

    var title: String {
        switch verdict {
        case "accepted": return "Accepted as is"
        case "changed": return "Accepted after your edits"
        case "rejected": return "Rejected"
        default: return verdict
        }
    }
}

/// One image slot in the changed UI: an existing asset, a verified web image, or a prompt for the human to generate.
struct ReportImage: Codable, Hashable {
    let placement: String
    let purpose: String?
    let source: String
    let path: String?
    let aspectRatio: String?
    let url: String?
    let license: String?
    let prompt: String?
    /// Set by the daemon when the task finished: where the file is (or should be) and whether it was absent.
    let resolvedPath: String?
    let missing: Bool?
    /// Set by the daemon for an image the change uses that the agent left out of its report.
    let undeclared: Bool?

    enum CodingKeys: String, CodingKey {
        case placement, purpose, source, path, url, license, prompt, missing, undeclared
        case aspectRatio = "aspect_ratio"
        case resolvedPath = "resolved_path"
    }

    /// Checked live so a generated image saved during review flips the slot to present without rerunning the task.
    /// nil for reports written before the daemon checked files.
    var fileExists: Bool? {
        guard let resolvedPath, !resolvedPath.isEmpty else { return missing.map { !$0 } }
        return FileManager.default.fileExists(atPath: resolvedPath)
    }
}

struct ClaudeFinding: Codable, Hashable {
    let severity: String
    let location: String
    let issue: String
    let fix: String
}

/// The review agent's structured review of the coder's uncommitted changes.
struct ClaudeReview: Codable, Hashable {
    let verdict: String
    let summary: String?
    let findings: [ClaudeFinding]?
}

/// Claude tokens accumulated over a task's plan and review passes.
struct ClaudeUsage: Codable, Hashable {
    let inputTokens: Int
    let outputTokens: Int
    let passes: Int

    var summary: String { (inputTokens + outputTokens).formatted(.number.notation(.compactName)) + " tokens" }
    var detail: String {
        "Claude: \(passes) pass\(passes == 1 ? "" : "es") · \(inputTokens.formatted()) input / \(outputTokens.formatted()) output tokens (input includes cached context)"
    }

    enum CodingKeys: String, CodingKey {
        case inputTokens = "input_tokens"
        case outputTokens = "output_tokens"
        case passes
    }
}

struct AgentTask: Codable, Identifiable, Hashable {
    let issueKey: String
    let summary: String
    let state: String
    let worktree: String?
    let sessionId: String?
    let error: String?
    let createdAt: String
    let updatedAt: String
    let description: String?
    let issueType: String?
    let priority: String?
    let blockedReason: String?
    let attempts: Int?
    let nextAttemptAt: String?
    let report: String?
    let retryNote: String?
    let plan: String?
    let review: String?
    let phase: String?
    let claudeUsage: String?
    let decisions: String?
    let declinedApprovals: String?
    let allowedApprovals: String?
    let agents: String?
    let project: String?
    let risk: String?
    let reviewOutcome: String?
    let prUrl: String?

    private func decode<T: Decodable>(_ value: String?, as type: T.Type) -> T? {
        guard let value, let data = value.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(type, from: data)
    }

    /// Who did each job, in pipeline order; jobs that never ran are absent.
    var parsedAgents: [RoleCredit] {
        let credits = decode(agents, as: [String: AgentCredit].self) ?? [:]
        return AgentRole.allCases.compactMap { role in credits[role.rawValue].map { RoleCredit(role: role, credit: $0) } }
    }

    func credit(for role: AgentRole) -> AgentCredit? { parsedAgents.first { $0.role == role }?.credit }

    var parsedDecisions: [HumanDecision] { decode(decisions, as: [HumanDecision].self) ?? [] }
    var agentDecisionCount: Int { parsedDecisions.filter(\.isAgent).reduce(0) { $0 + $1.answers.count } }
    var parsedDeclinedApprovals: [DeclinedApproval] { decode(declinedApprovals, as: [DeclinedApproval].self) ?? [] }
    var parsedAllowedApprovals: [DeclinedApproval] { decode(allowedApprovals, as: [DeclinedApproval].self) ?? [] }
    /// Waiting on a human answer that can resume the same session.
    var canAnswer: Bool {
        guard ["needs_human", "failed", "interrupted"].contains(state) else { return false }
        return state == "needs_human" || !(parsedReport?.questions ?? []).isEmpty || !parsedDeclinedApprovals.isEmpty
    }

    var parsedUsage: ClaudeUsage? {
        guard let claudeUsage, let data = claudeUsage.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(ClaudeUsage.self, from: data)
    }

    var id: String { issueKey }

    var parsedReview: ClaudeReview? {
        guard let review, let data = review.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(ClaudeReview.self, from: data)
    }

    var parsedRisk: TaskRisk? { decode(risk, as: TaskRisk.self) }
    var parsedReviewOutcome: ReviewOutcome? { decode(reviewOutcome, as: ReviewOutcome.self) }
    var isLocal: Bool { issueKey.hasPrefix("LOCAL-") }

    var parsedReport: TaskReport? {
        guard let report, let data = report.data(using: .utf8) else { return nil }
        return try? JSONDecoder().decode(TaskReport.self, from: data)
    }

    var displayState: String {
        switch state {
        case "queued": return "Queued"
        case "blocked": return "Blocked"
        case "coding":
            switch phase {
            case "planning": return "Planning"
            case "reviewing": return "Reviewing"
            case "fixing": return "Fixing review"
            case "frontend": return "\(credit(for: .frontend)?.kind?.name ?? "Agent") coding UI"
            case "verifying": return "Running checks"
            case "checks_base": return "Checking base"
            case "capturing": return "Capturing UI"
            case "acceptance": return "Acceptance tests"
            case "acceptance_base": return "Acceptance on base"
            case "mutation": return "Mutation testing"
            case "deciding": return "Agent deciding"
            default: return "Coding"
            }
        case "review": return "Needs review"
        case "needs_human": return "Needs you"
        case "failed": return "Failed"
        case "interrupted": return nextAttemptAt == nil ? "Interrupted" : "Retry scheduled"
        case "resume_pending": return "Resume pending"
        case "skipped": return "Skipped"
        case "done": return "Reviewed"
        default: return state.capitalized
        }
    }

    var symbol: String {
        switch state {
        case "queued": return "clock"
        case "blocked": return "lock.fill"
        case "coding":
            switch phase {
            case "planning": return "list.bullet.clipboard"
            case "reviewing": return "eye"
            case "frontend": return "paintbrush.pointed.fill"
            case "verifying": return "checklist"
            case "checks_base", "acceptance_base": return "arrow.uturn.backward.circle"
            case "capturing": return "camera.viewfinder"
            case "acceptance": return "checkmark.seal"
            case "mutation": return "ladybug"
            case "deciding": return "person.badge.shield.checkmark"
            default: return "hammer.fill"
            }
        case "review": return "checkmark.circle.fill"
        case "needs_human": return "person.fill.questionmark"
        case "failed": return "exclamationmark.triangle.fill"
        case "interrupted": return "arrow.clockwise.circle"
        case "skipped": return "forward.end.circle"
        case "done": return "checkmark.seal"
        default: return "circle"
        }
    }

    var tintName: String {
        switch state {
        case "coding": return "blue"
        case "review": return "green"
        case "failed": return "red"
        case "needs_human": return "orange"
        case "blocked": return "purple"
        default: return "secondary"
        }
    }

    /// Discarding is allowed for anything that holds work or might be redone.
    var canDiscard: Bool { state != "excluded" }

    enum CodingKeys: String, CodingKey {
        case issueKey = "issue_key"
        case summary, state, worktree
        case sessionId = "session_id"
        case error, description, priority, attempts, report, plan, review, phase, decisions, agents, project, risk
        case reviewOutcome = "review_outcome"
        case prUrl = "pr_url"
        case claudeUsage = "claude_usage"
        case declinedApprovals = "declined_approvals"
        case allowedApprovals = "allowed_approvals"
        case createdAt = "created_at"
        case updatedAt = "updated_at"
        case issueType = "issue_type"
        case blockedReason = "blocked_reason"
        case nextAttemptAt = "next_attempt_at"
        case retryNote = "retry_note"
    }
}

struct StatusResponse: Decodable {
    let running: Bool
    let paused: Bool
    let current: AgentTask?
}

struct TasksResponse: Decodable {
    let tasks: [AgentTask]
}

struct PauseResponse: Decodable {
    let paused: Bool
}

struct TakeoverResponse: Decodable {
    let worktree: String
    let agent: String?
    let session: String?
    let command: String
}

struct DraftPRResponse: Decodable {
    let url: String
    let branch: String
}

/// One ticket of an epic split proposal; the human edits these before anything reaches Jira.
struct SplitTicket: Codable, Identifiable, Hashable {
    var ref: String
    var summary: String
    var description: String
    var acceptance: [String]
    var dependsOn: [String]
    var area: String
    var include: Bool

    var id: String { ref }

    enum CodingKeys: String, CodingKey {
        case ref, summary, description, acceptance, area, include
        case dependsOn = "depends_on"
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        ref = try values.decode(String.self, forKey: .ref)
        summary = try values.decodeIfPresent(String.self, forKey: .summary) ?? ""
        description = try values.decodeIfPresent(String.self, forKey: .description) ?? ""
        acceptance = try values.decodeIfPresent([String].self, forKey: .acceptance) ?? []
        dependsOn = try values.decodeIfPresent([String].self, forKey: .dependsOn) ?? []
        area = try values.decodeIfPresent(String.self, forKey: .area) ?? ""
        include = try values.decodeIfPresent(Bool.self, forKey: .include) ?? true
    }
}

struct SplitProposal: Codable, Hashable {
    let epicSummary: String?
    let tickets: [SplitTicket]
    let notes: [String]?

    enum CodingKeys: String, CodingKey {
        case tickets, notes
        case epicSummary = "epic_summary"
    }
}

/// An epic split: proposing → draft (waiting for you) → creating → created, or failed.
struct EpicSplit: Decodable, Identifiable, Hashable {
    let epicKey: String
    let state: String
    let project: String?
    let summary: String?
    let proposal: SplitProposal?
    let created: [String: String]?
    let error: String?

    var id: String { epicKey }

    enum CodingKeys: String, CodingKey {
        case state, project, summary, proposal, created, error
        case epicKey = "epic_key"
    }
}

struct SplitsResponse: Decodable {
    let splits: [EpicSplit]
}

struct SplitCreateResponse: Decodable {
    let created: [String: String]
    let links: Int
}

struct RunLocalResponse: Decodable {
    let key: String
}

struct DiscardResponse: Decodable {
    let deletedBranches: [String]
}

struct FetchJiraResponse: Decodable {
    let count: Int
    let errors: [String: String]?  // project id → why its query failed
}

struct TaskLogEvent: Decodable, Identifiable {
    let id: Int
    let timestamp: String
    let kind: String
    let message: String
}

struct TaskLogsResponse: Decodable {
    let events: [TaskLogEvent]
}

struct ErrorResponse: Decodable {
    let error: String
}

enum AgentConnection: Equatable {
    case connecting
    case online
    case offline(String)
}

enum TaskFilter: String, CaseIterable, Identifiable {
    case all = "All tasks"
    case queued = "Queue"
    case blocked = "Blocked"
    case coding = "In progress"
    case review = "Needs review"
    case needsHuman = "Needs you"
    case failed = "Failed"
    case interrupted = "Interrupted"
    case skipped = "Skipped"
    case done = "Reviewed"

    var id: String { rawValue }

    var states: Set<String> {
        switch self {
        case .all: return []
        case .queued: return ["queued", "resume_pending"]
        case .blocked: return ["blocked"]
        case .coding: return ["coding"]
        case .review: return ["review"]
        case .needsHuman: return ["needs_human"]
        case .failed: return ["failed"]
        case .interrupted: return ["interrupted"]
        case .skipped: return ["skipped"]
        case .done: return ["done"]
        }
    }

    func matches(_ task: AgentTask) -> Bool {
        self == .all || states.contains(task.state)
    }

    var symbol: String {
        switch self {
        case .all: return "tray.full"
        case .queued: return "clock"
        case .blocked: return "lock"
        case .coding: return "hammer"
        case .review: return "checkmark.circle"
        case .needsHuman: return "person.fill.questionmark"
        case .failed: return "exclamationmark.triangle"
        case .interrupted: return "pause.circle"
        case .skipped: return "forward.end.circle"
        case .done: return "checkmark.seal"
        }
    }
}
