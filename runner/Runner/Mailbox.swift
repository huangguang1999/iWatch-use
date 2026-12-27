import Foundation

/// File mailbox in the runner's own data container. watchOS blocks listening sockets on
/// hardware (Apple TN3135), so the Mac pushes commands and pulls results as files.
///
///   Documents/ready.json      written once per session
///   Documents/in/<id>.json    command, consumed in id order
///   Documents/out/<id>.json   result, written atomically; includes the PNG as base64
final class Mailbox {
    private let fm = FileManager.default
    private let root = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
    private var unreadableSince: [String: Date] = [:]
    private var consumed: Set<String> = []

    init() throws {
        try? fm.removeItem(at: root.appendingPathComponent("ready.json"))
        for name in ["in", "out"] {
            let directory = root.appendingPathComponent(name)
            try? fm.removeItem(at: directory)
            try fm.createDirectory(at: directory, withIntermediateDirectories: true)
        }
    }

    func write(_ value: [String: Any], to path: String) throws {
        let data = try JSONSerialization.data(withJSONObject: value)
        try data.write(to: root.appendingPathComponent(path), options: .atomic)
    }

    func next() -> (id: String, command: [String: Any])? {
        let files = (try? fm.contentsOfDirectory(at: root.appendingPathComponent("in"), includingPropertiesForKeys: nil)) ?? []
        let identifier = { (file: URL) in file.deletingPathExtension().lastPathComponent }
        guard let file = files.filter({ $0.pathExtension == "json" && !consumed.contains(identifier($0)) })
            .min(by: { $0.lastPathComponent < $1.lastPathComponent }) else { return nil }
        let id = identifier(file)
        guard let data = try? Data(contentsOf: file),
              let command = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            // devicectl does not copy atomically: tolerate a partial file briefly, then reject it.
            let since = unreadableSince[id] ?? Date()
            unreadableSince[id] = since
            guard Date().timeIntervalSince(since) > 5 else { return nil }
            consumed.insert(id)
            return (id, ["op": "unreadable"])
        }
        unreadableSince[id] = nil
        // Marked before execution, and init() clears "in", so a crash mid-action can never replay it.
        // The file itself stays until the next command: devicectl reads it back after copying and
        // reports a failed copy if it is already gone.
        for old in files where consumed.contains(identifier(old)) { try? fm.removeItem(at: old) }
        consumed.insert(id)
        return (id, command)
    }

    func pruneResults(keeping count: Int = 20) {
        let directory = root.appendingPathComponent("out")
        let names = ((try? fm.contentsOfDirectory(atPath: directory.path)) ?? []).sorted()
        for name in names.dropLast(count) { try? fm.removeItem(at: directory.appendingPathComponent(name)) }
    }
}
