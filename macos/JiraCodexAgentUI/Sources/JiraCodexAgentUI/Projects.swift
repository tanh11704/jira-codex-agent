import Foundation

/// One Jira query and one repository, with its own prompt, checks and report language.
/// Stored like the daemon reads it: ~/.config/jira-codex-agent/projects/<id>/project.json plus task_prompt.md and
/// decide_prompt.md (missing = the default prompt). The daemon rereads the folder every cycle.
struct ProjectConfig: Identifiable, Equatable {
    var id: String
    var name = ""
    var enabled = true
    var order = 0
    var jiraJQL = "assignee = currentUser() AND statusCategory = 'To Do' ORDER BY priority DESC, created ASC"
    var repository = ""
    var baseBranch = "main"
    var worktreeRoot = ""
    var language = "Vietnamese"
    var verifyCommands = ""
    var baselineSetupCommand = ""
    var autoApproveCommands = ""
    var uiCapture = true
    var riskPatterns = ""
    var mutationCommand = ""
    var mutationThreshold = 0
    var jiraIssueType = "Task"
    var taskPrompt = AgentStore.defaultTaskPrompt
    var decidePrompt = AgentStore.defaultDecidePrompt

    var title: String { name.trimmingCharacters(in: .whitespaces).isEmpty ? id : name }

    /// Why the daemon would refuse this project, or nil when it is complete.
    var problem: String? {
        if jiraJQL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return "Jira query is empty" }
        let path = NSString(string: repository).expandingTildeInPath
        if repository.trimmingCharacters(in: .whitespaces).isEmpty { return "No repository chosen" }
        if !FileManager.default.fileExists(atPath: path + "/.git") { return "Repository is not a Git clone" }
        if baseBranch.trimmingCharacters(in: .whitespaces).isEmpty { return "Base branch is empty" }
        if language.trimmingCharacters(in: .whitespaces).isEmpty { return "Report language is empty" }
        return nil
    }
}

enum ProjectFiles {
    static var root: URL {
        FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".config/jira-codex-agent/projects")
    }

    /// Same rule as the daemon: 1-40 lowercase letters, digits or dashes.
    static func slug(_ text: String) -> String {
        let lowered = text.lowercased()
        var result = ""
        var dash = false
        for scalar in lowered.unicodeScalars {
            if scalar.isASCII && (CharacterSet.lowercaseLetters.contains(scalar) || CharacterSet.decimalDigits.contains(scalar)) {
                result.unicodeScalars.append(scalar)
                dash = false
            } else if !dash && !result.isEmpty {
                result.append("-")
                dash = true
            }
        }
        while result.hasSuffix("-") { result.removeLast() }
        result = String(result.prefix(40))
        while result.hasSuffix("-") { result.removeLast() }
        return result.isEmpty ? "project" : result
    }

    static func uniqueID(_ base: String, existing: [String]) -> String {
        var candidate = slug(base)
        var index = 2
        while existing.contains(candidate) {
            let suffix = "-\(index)"
            candidate = String(slug(base).prefix(40 - suffix.count)) + suffix
            index += 1
        }
        return candidate
    }

    static func load() -> (projects: [ProjectConfig], errors: [String: String]) {
        let manager = FileManager.default
        guard let folders = try? manager.contentsOfDirectory(at: root, includingPropertiesForKeys: nil) else {
            return ([], [:])
        }
        var projects: [ProjectConfig] = []
        var errors: [String: String] = [:]
        for folder in folders.sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
            let file = folder.appendingPathComponent("project.json")
            guard manager.fileExists(atPath: file.path) else { continue }
            guard let data = try? Data(contentsOf: file),
                  let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                errors[folder.lastPathComponent] = "project.json is not valid JSON"
                continue
            }
            func text(_ key: String) -> String? { json[key] as? String }
            func lines(_ key: String) -> String { (json[key] as? [String] ?? []).joined(separator: "\n") }
            var project = ProjectConfig(id: folder.lastPathComponent)
            project.name = text("name") ?? ""
            project.enabled = json["enabled"] as? Bool ?? true
            project.order = json["order"] as? Int ?? 0
            project.jiraJQL = text("jira_jql") ?? ""
            project.repository = text("repository") ?? ""
            project.baseBranch = text("base_branch") ?? "main"
            project.worktreeRoot = text("worktree_root") ?? ""
            project.language = text("language") ?? "Vietnamese"
            project.verifyCommands = lines("verify_commands")
            project.baselineSetupCommand = text("baseline_setup_command") ?? ""
            project.autoApproveCommands = lines("auto_approve_commands")
            project.uiCapture = json["ui_capture"] as? Bool ?? true
            project.riskPatterns = lines("risk_patterns")
            project.mutationCommand = text("mutation_command") ?? ""
            project.mutationThreshold = json["mutation_threshold"] as? Int ?? 0
            project.jiraIssueType = text("jira_issue_type") ?? "Task"
            project.taskPrompt = prompt(folder, "task_prompt.md") ?? AgentStore.defaultTaskPrompt
            project.decidePrompt = prompt(folder, "decide_prompt.md") ?? AgentStore.defaultDecidePrompt
            projects.append(project)
        }
        return (projects.sorted { ($0.order, $0.id) < ($1.order, $1.id) }, errors)
    }

    private static func prompt(_ folder: URL, _ name: String) -> String? {
        guard let text = try? String(contentsOf: folder.appendingPathComponent(name), encoding: .utf8) else { return nil }
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    /// Writes every project and removes the folders of projects no longer listed. Keys the app does not know are kept.
    static func save(_ projects: [ProjectConfig], removing removed: [String]) throws {
        let manager = FileManager.default
        try manager.createDirectory(at: root, withIntermediateDirectories: true)
        for id in removed where !projects.contains(where: { $0.id == id }) {
            let folder = root.appendingPathComponent(id)
            if manager.fileExists(atPath: folder.appendingPathComponent("project.json").path) {
                try manager.removeItem(at: folder)
            }
        }
        for project in projects {
            let folder = root.appendingPathComponent(project.id)
            try manager.createDirectory(at: folder, withIntermediateDirectories: true)
            let file = folder.appendingPathComponent("project.json")
            var json = (try? Data(contentsOf: file)).flatMap {
                try? JSONSerialization.jsonObject(with: $0) as? [String: Any]
            } ?? [:]
            func lines(_ text: String) -> [String] {
                text.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
            }
            json["name"] = project.name
            json["enabled"] = project.enabled
            json["order"] = project.order
            json["jira_jql"] = project.jiraJQL.trimmingCharacters(in: .whitespacesAndNewlines)
            json["repository"] = project.repository.trimmingCharacters(in: .whitespaces)
            json["base_branch"] = project.baseBranch.trimmingCharacters(in: .whitespaces)
            let worktrees = project.worktreeRoot.trimmingCharacters(in: .whitespaces)
            json["worktree_root"] = worktrees.isEmpty ? nil : worktrees
            json["language"] = project.language.trimmingCharacters(in: .whitespaces)
            json["verify_commands"] = lines(project.verifyCommands)
            json["baseline_setup_command"] = project.baselineSetupCommand.trimmingCharacters(in: .whitespacesAndNewlines)
            json["auto_approve_commands"] = lines(project.autoApproveCommands)
            json["ui_capture"] = project.uiCapture
            json["risk_patterns"] = lines(project.riskPatterns)
            json["mutation_command"] = project.mutationCommand.trimmingCharacters(in: .whitespacesAndNewlines)
            json["mutation_threshold"] = min(max(project.mutationThreshold, 0), 100)
            let issueType = project.jiraIssueType.trimmingCharacters(in: .whitespaces)
            json["jira_issue_type"] = issueType.isEmpty ? "Task" : issueType
            json.removeValue(forKey: "id")
            let data = try JSONSerialization.data(withJSONObject: json, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
            try (String(decoding: data, as: UTF8.self) + "\n").write(to: file, atomically: true, encoding: .utf8)
            // The default is saved as no file so the project follows future default updates.
            try writePrompt(project.taskPrompt, default: AgentStore.defaultTaskPrompt, to: folder.appendingPathComponent("task_prompt.md"))
            try writePrompt(project.decidePrompt, default: AgentStore.defaultDecidePrompt, to: folder.appendingPathComponent("decide_prompt.md"))
        }
    }

    private static func writePrompt(_ text: String, default fallback: String, to url: URL) throws {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty || trimmed == fallback.trimmingCharacters(in: .whitespacesAndNewlines) {
            try? FileManager.default.removeItem(at: url)
        } else {
            try (trimmed + "\n").write(to: url, atomically: true, encoding: .utf8)
        }
    }
}
