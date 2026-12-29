import CoreGraphics
import Foundation

/// Every decision that needs no watch, so that tests/ can compile this file on the Mac and try it with random screens.

struct CommandError: Error {
    var code: String, message: String
    /// False only when nothing was sent to the watch.
    var executed = false
    var details: [String: Any] = [:]
    var dictionary: [String: Any] { ["code": code, "message": message, "action_executed": executed].merging(details) { $1 } }
}

struct Target: Decodable {
    var label, labelContains, elementId, type: String?
    var index: Int?
    var summary: String {
        [("label", label), ("label_contains", labelContains), ("element_id", elementId), ("type", type), ("index", index.map(String.init))]
            .compactMap { name, value in value.map { "\(name)='\($0)'" } }.joined(separator: ", ")
    }
}

struct Region: Decodable { var x, y, width, height: Double }

/// What the Mac sends. It has validated every value (SCHEMAS in iwatch_use.py), so nothing is checked twice here.
struct Command: Decodable {
    var op: String
    var label, labelContains, elementId, type: String?
    var direction, name, bundleId, text, observe: String?
    var index, maxSwipes: Int?
    var x, y, seconds, turns, timeoutSeconds: Double?
    var replace, submit, verify: Bool?
    var selector, expect: Target?
    var region: Region?
    var steps: [Command]?
    var target: Target { Target(label: label, labelContains: labelContains, elementId: elementId, type: type, index: index) }
}

/// One element as XCUITest reports it.
struct Element: Decodable {
    var type = "Other", label = "", id = "", value = ""
    var enabled = true
    var frame = CGRect.zero
    var children: [Element] = []
    var all: [Element] { [self] + children.flatMap(\.all) }
    /// Null and infinite frames exist; they cannot be written as JSON.
    static func sane(_ f: CGRect) -> CGRect { [f.minX, f.minY, f.width, f.height].allSatisfy { $0.magnitude < 100_000 } ? f : .zero }
    func covers(_ other: Element) -> Bool { frame.contains(CGPoint(x: other.frame.midX, y: other.frame.midY)) }
}

/// SwiftUI repeats a row as cell, button and text at one place. A node is one such place.
struct Node {
    var main: Element
    var parts: [Element]
    var dictionary: [String: Any] {
        let f = main.frame
        var out: [String: Any] = ["type": main.type, "rect": [f.minX, f.minY, f.width, f.height].map { ($0 * 10).rounded() / 10 }]
        if !main.label.isEmpty { out["label"] = main.label }
        if !main.id.isEmpty, main.id != main.label { out["id"] = main.id }
        if !main.value.isEmpty, main.value != main.label { out["value"] = main.value }
        if !main.enabled { out["enabled"] = false }
        return out
    }
}

/// What a person sees: a system prompt, else the opened app while it is in front, else the shell (face, app list, Dock).
struct Screen {
    static let face = "com.apple.Carousel"
    var app = Screen.face
    var prompt = false
    var tree = Element()
    var size: CGSize

    /// An Ultra 2 always reports one more alert that fills the screen and holds nothing, so only one that contains a text counts.
    static let content = NSPredicate(format: "label != ''")

    var nodes: [Node] {
        var nodes: [Node] = []
        for e in tree.all where !["Application", "Window"].contains(e.type) && !(e.label + e.id + e.value).isEmpty
            && !e.frame.isEmpty && e.frame.intersects(CGRect(origin: .zero, size: size)) {
            if !e.label.isEmpty, let i = nodes.firstIndex(where: {
                $0.main.label == e.label && $0.main.value == e.value && abs($0.main.frame.midY - e.frame.midY) < 8 && $0.main.frame.intersects(e.frame)
            }) {
                nodes[i].parts.append(e)
                if nodes[i].main.id.isEmpty { nodes[i].main.id = e.id }
                if nodes[i].main.type == "Cell" { nodes[i].main.type = e.type }
            } else {
                nodes.append(Node(main: e, parts: [e]))
            }
        }
        return nodes
    }

    /// A notification banner looks like a prompt but fills only the top of the screen and leaves by itself after about 5 s.
    var banner: Bool { prompt && nodes.allSatisfy { $0.main.frame.maxY < size.height / 2 } }

    /// Some system pages are no alert: the Action button's first-use page, or "Do Not Disturb failed". The app below still
    /// counts as in front and takes no touches. Behind an app the shell otherwise has no button (watchOS 27.2).
    static func covered(by shell: Element, height: Double) -> Bool { shell.all.contains { $0.type == "Button" && $0.frame.maxY > height / 2 } }

    /// Watches without room for a QWERTY keyboard (SE, 40-44 mm) open the same sheet with Scribble and no keyboard element.
    var inputSheet: Bool { tree.all.contains { $0.type == "Keyboard" || $0.id == "TextInputHost" } }

    /// The sheet's confirm button is localized, so it is found by position: at the top, on the trailing side.
    func confirmButtons(rightToLeft: Bool) -> [Element] {
        tree.all.filter { $0.type == "Button" && $0.frame.minY < 45 && ($0.frame.midX > size.width / 2) != rightToLeft }
    }

    /// Matches of a selector, without those whose center lies in an earlier one: a row and the texts it holds are one target.
    func matches(_ wanted: Target) -> [Node] {
        var found: [Node] = []
        for node in nodes where wanted.label.map({ $0 == node.main.label }) ?? true && wanted.labelContains.map(node.main.label.contains) ?? true
            && wanted.elementId.map({ $0 == node.main.id }) ?? true && wanted.type.map({ $0 == node.main.type }) ?? true
            && !found.contains(where: { $0.main.covers(node.main) }) { found.append(node) }
        return found
    }

    /// The one match, or nil when there is none. Never guesses between several.
    func pick(_ wanted: Target) throws -> Node? {
        let found = matches(wanted)
        if let index = wanted.index { return found.indices.contains(index) ? found[index] : nil }
        guard found.count < 2 else {
            let candidates = found.prefix(10).enumerated().map { index, node in node.dictionary.merging(["index": index]) { $1 } }
            throw CommandError(code: "ambiguous_target", message: "\(found.count) elements match \(wanted.summary); pass index from candidates.", details: ["candidates": candidates])
        }
        return found.first
    }

    /// The translucent navigation bar swallows touches on rows scrolled under it, yet they still count as hittable.
    private var barBottom: CGFloat { tree.all.first { $0.type == "NavigationBar" }?.frame.maxY ?? 0 }

    /// Where to touch an element, or nil when too little of it is visible. The bar's own controls lie entirely inside it.
    func touchPoint(_ frame: CGRect) -> CGPoint? {
        var visible = frame.intersection(CGRect(origin: .zero, size: size))
        let bar = barBottom
        if visible.minY < bar, visible.maxY > bar {
            guard visible.maxY > bar + 6 else { return nil }
            visible = CGRect(x: visible.minX, y: bar, width: visible.width, height: visible.maxY - bar)
        }
        return visible.isEmpty ? nil : CGPoint(x: visible.midX, y: visible.midY)
    }

    /// A sliver at the edge of the screen can be touched, but scrolling on usually shows more of it.
    func centered(_ frame: CGRect) -> Bool {
        frame.midY > barBottom && frame.midY < size.height && frame.midX > 0 && frame.midX < size.width
    }

    /// Where to swipe for an element that is already listed but hidden by the title or the edge, whatever the caller supposed.
    func direction(to frame: CGRect, planned: String) -> String {
        guard ["up", "down"].contains(planned), frame.midY <= barBottom || frame.midY >= size.height else { return planned }
        return frame.midY <= barBottom ? "down" : "up"
    }

    /// Nothing moved, so a list has reached its end. Positions settle to within a point or so.
    func unmoved(since before: Screen) -> Bool {
        let (new, old) = (nodes.map(\.main), before.nodes.map(\.main))
        return new.count == old.count && zip(new, old).allSatisfy {
            ($0.type, $0.label, $0.id, $0.value) == ($1.type, $1.label, $1.id, $1.value) && abs($0.frame.minX - $1.frame.minX) < 2 && abs($0.frame.minY - $1.frame.minY) < 2
        }
    }

    /// A drag that starts and ends on one row is delivered as a tap at any speed (17 of 18 horizontal drags over Settings rows
    /// on 27.2), so choose a line that no single control covers, or refuse. A real touch has width: a line 0.15 pt outside a
    /// row tapped it 3 of 3 times on an Ultra 2, so the 4 pt gaps between rows are out too.
    func swipe(_ direction: String, in region: Region? = nil) throws -> (from: CGPoint, to: CGPoint) {
        let box = region.map { CGRect(x: $0.x, y: $0.y, width: $0.width, height: $0.height) } ?? CGRect(origin: .zero, size: size)
        guard CGRect(origin: .zero, size: size).contains(box) else {
            throw CommandError(code: "point_outside_screen", message: "region \(box) exceeds the \(Int(size.width))x\(Int(size.height)) pt screen.")
        }
        // A page of a paged view is a cell as large as the screen; dragging it is how pages are turned.
        let controls = tree.all.filter {
            ["Button", "Cell", "Link", "Switch", "Toggle", "Slider", "TextField"].contains($0.type) && !($0.type == "Cell" && $0.frame.height > size.height * 0.8)
        }.map { $0.frame.insetBy(dx: -4, dy: -4) }
        let vertical = direction == "up" || direction == "down", start: Double, end: Double
        // Started near the edge, a sideways drag goes back instead of turning the page: up to 36 pt on 40 mm, 27 pt on an Ultra 2.
        switch direction {
        case "up": (start, end) = (box.minY + 0.8 * box.height, box.minY + 0.25 * box.height)
        case "down": (start, end) = (box.minY + 0.3 * box.height, box.minY + 0.85 * box.height)
        case "left": (start, end) = (min(box.minX + 0.85 * box.width, size.width - 44), box.minX + 0.1 * box.width)
        default: (start, end) = (max(box.minX + 0.15 * box.width, 44), box.minX + 0.9 * box.width)
        }
        guard (end - start) * (["down", "right"].contains(direction) ? 1 : -1) >= 20 else {
            throw CommandError(code: "invalid_argument", message: "This region leaves no room to swipe \(direction); use a larger one.")
        }
        for across in vertical ? [0.5, 0.25, 0.75, 0.97] : [0.5, 0.35, 0.65, 0.24, 0.97, 0.08] {
            let point = { along in vertical ? CGPoint(x: box.minX + across * box.width, y: along) : CGPoint(x: along, y: box.minY + across * box.height) }
            if !controls.contains(where: { $0.contains(point(start)) && $0.contains(point(end)) }) { return (point(start), point(end)) }
        }
        throw CommandError(code: "swipe_would_tap", message: "Every \(direction) path stays on one control and watchOS would tap it. Use wua_back, wua_tap or another direction.")
    }
}

/// What the caller knows about the screen; nil means unknown. A gesture may only reach what the caller has seen.
struct Seen {
    var app: String?
    var prompt = false

    /// Another app (seen with a recorder) or a system prompt can take the screen between two steps, or leave it. Opening an app
    /// and pressing the crown may leave whatever app is in front, but not a prompt nobody has seen yet.
    func surprised(by now: Screen, leaving: Bool) -> Bool { now.prompt && !prompt || !leaving && app != nil && app != now.app }

    /// After a step of a batch nobody has looked: the app may have changed as planned, but a prompt is new, also when it follows one just answered.
    mutating func stepped(_ op: String, to now: Screen) {
        app = op == "press_button" ? nil : now.app
        prompt = prompt && now.prompt && ["wait", "scroll_find", "swipe", "crown"].contains(op)
    }
}

/// Commands arrive as files: watchOS blocks sockets on hardware (Apple TN3135). A command runs at most once and never after a
/// later one, so the Mac may deliver a file again, and one that arrives too late does nothing.
struct Inbox {
    let folder: URL
    private var last = ""

    init(folder: URL) throws {
        self.folder = folder
        // Earlier sessions' folders go too, so that nothing sent to them can run here.
        try? FileManager.default.removeItem(at: folder.deletingLastPathComponent())
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
    }

    mutating func next() -> (id: String, data: Data)? {
        let files = ((try? FileManager.default.contentsOfDirectory(atPath: folder.path)) ?? []).filter { $0.hasSuffix(".json") }.sorted()
        for name in files {
            let file = folder.appendingPathComponent(name)
            guard name > last else { try? FileManager.default.removeItem(at: file); continue }
            // devicectl does not copy atomically. A JSON object that is cut short is never valid, so a partial file just waits.
            guard let data = try? Data(contentsOf: file), (try? JSONSerialization.jsonObject(with: data)) is [String: Any] else { continue }
            last = name
            return (String(name.dropLast(5)), data)
        }
        return nil
    }
}
