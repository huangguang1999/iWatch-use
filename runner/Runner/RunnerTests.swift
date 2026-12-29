import XCTest

/// A long-running UI test that carries out one command at a time. Commands arrive as files (see Inbox) and answers leave as
/// lines on standard output, which xcodebuild relays to the Mac at once.
final class RunnerTests: XCTestCase {
    private var watch: Watch?

    override func record(_ issue: XCTIssue) {
        if let watch = watch { watch.issues.append(String(issue.compactDescription.prefix(500))) } else { super.record(issue) }
    }

    @MainActor
    func testServe() throws {
        continueAfterFailure = true
        let session = ProcessInfo.processInfo.environment["IWU_SESSION"] ?? "none"
        let end = Date().addingTimeInterval(4 * 3600)
        // An update does not end a running host; activate() would then show the previous build.
        XCUIApplication().terminate()
        let watch = Watch()
        let documents = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        var inbox = try Inbox(folder: documents.appendingPathComponent("inbox/\(session)"))
        self.watch = watch
        try say(["session": session, "screen": ["width": watch.size.width, "height": watch.size.height], "inbox": inbox.folder.path])

        var lastCommand = Date(), running = true
        while running, Date() < end {
            // Without a pool, every screenshot and snapshot stays in memory until the test ends.
            try autoreleasepool {
                guard let (id, data) = inbox.next() else {
                    // Look often while in use, rarely when idle, to spare the battery.
                    RunLoop.current.run(until: Date().addingTimeInterval(Date().timeIntervalSince(lastCommand) < 60 ? 0.03 : 0.3))
                    return
                }
                try say(["id": id, "received": true])
                running = try answer(id, data, watch)
                lastCommand = Date()
            }
        }
        self.watch = nil
    }

    @MainActor
    private func answer(_ id: String, _ data: Data, _ watch: Watch) throws -> Bool {
        let started = Date(), decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        var result: [String: Any] = [:]
        do {
            let command = try decoder.decode(Command.self, from: data)
            if command.op != "quit" {
                do { result = try watch.execute(command) } catch let error as CommandError { result["error"] = error.dictionary }
                result["action_ms"] = started.elapsed
                result.merge(watch.observe(command.observe ?? "none")) { $1 }
            }
            result["op"] = command.op
        } catch {
            result["error"] = CommandError(code: "runner_error", message: "\(error)", executed: true).dictionary
        }
        result["total_ms"] = started.elapsed
        try say(result.merging(["id": id]) { $1 })
        return result["op"] as? String != "quit"
    }

    /// One line per message. It starts on a new line because XCTest writes to the same stream.
    private func say(_ message: [String: Any]) throws {
        FileHandle.standardOutput.write(Data("\nIWU ".utf8) + (try JSONSerialization.data(withJSONObject: message)) + Data("\n".utf8))
    }
}
