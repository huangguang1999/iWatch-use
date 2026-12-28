import XCTest

/// A long-running UI test that executes one mailbox command at a time.
final class RunnerTests: XCTestCase {
    private var capturing = false
    private var issues: [String] = []

    override func record(_ issue: XCTIssue) {
        if capturing { issues.append(String(issue.compactDescription.prefix(500))) } else { super.record(issue) }
    }

    @MainActor
    func testServe() throws {
        continueAfterFailure = true
        let environment = ProcessInfo.processInfo.environment
        let deadline = Date().addingTimeInterval(TimeInterval(environment["IWU_TTL"] ?? "") ?? 3600)
        // An update does not end a running host; activate() would then show the previous build.
        XCUIApplication().terminate()
        let mailbox = try Mailbox(), commands = Commands()
        let size = XCUIApplication(bundleIdentifier: Commands.watchFace).frame.size
        try mailbox.write(["session": environment["IWU_SESSION"] ?? "", "screen": ["width": size.width, "height": size.height]], to: "ready.json")

        var lastCommand = Date(), running = true
        while running, Date() < deadline {
            // Without a pool, every screenshot and snapshot stays in memory until the test ends.
            try autoreleasepool {
                guard let (id, command) = mailbox.next() else {
                    // Look often while in use, rarely when idle, to spare the battery.
                    RunLoop.current.run(until: Date().addingTimeInterval(Date().timeIntervalSince(lastCommand) < 60 ? 0.03 : 0.3))
                    return
                }
                try answer(id, command, commands, mailbox)
                lastCommand = Date()
                running = command["op"] as? String != "quit"
            }
        }
    }

    @MainActor
    private func answer(_ id: String, _ command: [String: Any], _ commands: Commands, _ mailbox: Mailbox) throws {
        let op = command["op"] as? String ?? ""
        let started = Date()
        var result: [String: Any] = ["id": id, "op": op]
        issues = []
        capturing = true
        defer { capturing = false }
        if op != "quit" {
            do {
                let out = try commands.execute(op, command) { [unowned self] in
                    if !self.issues.isEmpty {
                        let message = self.issues.joined(separator: "; ")
                        self.issues.removeAll()
                        throw CommandError(code: "xctest_issue", message: message, executed: true)
                    }
                }
                result.merge(out) { $1 }
            } catch let error as CommandError {
                result["error"] = error.dictionary
            } catch {
                result["error"] = ["code": "runner_error", "message": "\(error)", "action_executed": true]
            }
            result["action_ms"] = Int(Date().timeIntervalSince(started) * 1000)
            issues = []
            let mode = command["observe"] as? String ?? "none"
            if mode != "none", let settle = (command["settle"] as? NSNumber)?.doubleValue, settle > 0 {
                RunLoop.current.run(until: Date().addingTimeInterval(settle))
            }
            for attempt in 1...2 {
                commands.waitOutBanner()
                if mode == "tree" || mode == "both" {
                    let limit = (command["limit"] as? NSNumber)?.intValue ?? 80
                    do { result.merge(try commands.tree(limit: limit)) { $1 } } catch { result["tree_error"] = "\(error)" }
                }
                if mode == "screenshot" || mode == "both" {
                    let shot = XCUIScreen.main.screenshot()
                    result["png"] = shot.pngRepresentation.base64EncodedString()
                }
                // A banner that came up while reading would be all there is to see.
                if mode == "none" || attempt == 2 || !commands.waitOutBanner() { break }
            }
            if commands.waitedForNotification { result["waited_for_notification"] = true }
            let front = commands.front()
            commands.reported = front
            result["foreground"] = front.app
            if front.prompt { result["system_prompt"] = true }
        }
        capturing = false
        result["total_ms"] = Int(Date().timeIntervalSince(started) * 1000)
        try mailbox.write(result, to: "out/\(id).json")
        mailbox.pruneResults()
    }
}
