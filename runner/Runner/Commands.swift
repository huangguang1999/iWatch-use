import XCTest

struct CommandError: Error {
    let code: String
    let message: String
    /// False only when the runner refused before sending any input to the watch.
    var executed = false
    var details: [String: Any] = [:]

    var dictionary: [String: Any] {
        var out: [String: Any] = ["code": code, "message": message, "action_executed": executed]
        out.merge(details) { current, _ in current }
        return out
    }
}

@MainActor
final class Commands {
    static let watchFace = "com.apple.Carousel"
    private let shell = Commands.application(Commands.watchFace)
    private var app = XCUIApplication()
    private(set) var bundle = ""
    /// What was in front after the previous step, or nil when that step was meant to change it.
    var reported: Front?
    /// Many MCP clients give up on a call after 60 s, so a whole batch shares one deadline.
    private var deadline = Date.distantFuture

    struct Front {
        let app: String
        /// watchOS covers the screen with a question or a message of its own.
        let prompt: Bool
    }

    private struct MergedNode {
        var dict: [String: Any]
        var frame: CGRect
        var label: String
        var value: String
        var rawId: String
        var elementType: XCUIElement.ElementType
    }

    private struct Query {
        let label: String?
        let labelContains: String?
        let elementId: String?
        let type: String?
        let index: Int?

        var summary: String {
            var parts: [String] = []
            if let label = label { parts.append("label='\(label)'") }
            if let labelContains = labelContains { parts.append("label_contains='\(labelContains)'") }
            if let elementId = elementId { parts.append("element_id='\(elementId)'") }
            if let type = type { parts.append("type='\(type)'") }
            if let index = index { parts.append("index=\(index)") }
            return parts.joined(separator: ", ")
        }
    }

    /// Before every event XCTest answers prompts that are in the way by itself: it swipes them, then presses Cancel
    /// or Don't Allow. That is the user's decision. The switch is private API, so it is looked up at run time.
    private static func application(_ id: String) -> XCUIApplication {
        let app = XCUIApplication(bundleIdentifier: id)
        if app.responds(to: NSSelectorFromString("setDoesNotHandleUIInterruptions:")) { app.setValue(true, forKey: "doesNotHandleUIInterruptions") }
        return app
    }

    /// An Ultra 2 always reports one more alert that fills the screen and holds nothing, so only one with content counts.
    private var prompt: XCUIElement { shell.alerts.containing(NSPredicate(format: "label != ''")).firstMatch }

    private var appInFront: Bool { !["", Self.watchFace].contains(bundle) && app.state == .runningForeground }

    /// Some system pages are no alert: the Action button's first-use page, or "Do Not Disturb failed". The app below still
    /// counts as in front and takes no touches. Behind an app the shell otherwise has no button (watchOS 27.2).
    private var systemPage: Bool {
        guard appInFront, let root = try? shell.snapshot() else { return false }
        func covers(_ s: any XCUIElementSnapshot) -> Bool {
            s.elementType == .button && s.frame.maxY > root.frame.height / 2 || s.children.contains(where: covers)
        }
        return covers(root)
    }

    /// What a person sees: a system prompt, else the last opened app while it is in front, else the shell (face, app
    /// list, Dock). A prompt, such as one for location access, belongs to the shell and covers an app that still
    /// counts as in front; the shell's own tree leaves its content out.
    private func target() -> XCUIElement {
        let prompt = self.prompt
        if prompt.exists { return prompt }
        return appInFront && !systemPage ? app : shell
    }

    func front() -> Front {
        let covered = prompt.exists || systemPage
        return Front(app: appInFront && !covered ? bundle : Self.watchFace, prompt: covered)
    }

    private(set) var waitedForNotification = false

    /// A notification banner looks like a prompt but fills only the top of the screen and leaves by itself after about 5 s.
    @discardableResult
    func waitOutBanner() -> Bool {
        let banner = { [self] in
            prompt.exists && ((try? collectNodes()) ?? []).allSatisfy { $0.frame.maxY < shell.frame.height / 2 }
        }
        guard banner() else { return false }
        waitedForNotification = true
        return poll(8) { !banner() }
    }

    func execute(_ op: String, _ c: [String: Any], checkIssues: () throws -> Void) throws -> [String: Any] {
        deadline = .distantFuture
        waitedForNotification = false
        if op == "batch" {
            return try runBatch(c, checkIssues: checkIssues)
        }
        return try executeSingle(op, c, checkIssues: checkIssues)
    }

    private func executeSingle(_ op: String, _ c: [String: Any], checkIssues: () throws -> Void) throws -> [String: Any] {
        let expectSelector = try parseSelector(c["expect"], required: false)
        if c["expect"] != nil, expectSelector == nil {
            throw CommandError(code: "invalid_argument", message: "expect needs label, label_contains, element_id or type.")
        }
        waitOutBanner()
        if !["ping", "observe", "wait"].contains(op) { try checkForeground(leaving: op == "open_app" || c["name"] as? String == "crown") }
        var out = try perform(op, c)
        try checkIssues()
        if let expectSel = expectSelector {
            let met = search(3) {
                let matches = (try? collectNodes()).map { matchNodes(expectSel, in: $0) } ?? []
                if let idx = expectSel.index { return idx < matches.count }
                return !matches.isEmpty
            }
            guard met else {
                throw CommandError(code: "expect_failed", message: "Expected \(expectSel.summary) did not appear within 3 s.", executed: true)
            }
            out["expect_met"] = true
        }
        return out
    }

    /// Another app (seen with a recorder) or a system prompt can take the screen between two steps; a gesture meant for the first must not land there.
    /// The crown and open_app may leave whatever app is in front, but not a prompt nobody has seen yet.
    private func checkForeground(leaving: Bool = false, afterSwipes swipes: Int = 0) throws {
        guard let reported = reported else { return }
        let changed = { [self] in
            let now = front()
            return now.prompt && !reported.prompt || !leaving && reported.app == bundle && now.app != bundle
        }
        guard changed(), !(waitOutBanner() && !changed()) else { return }
        let prompt = front().prompt
        throw CommandError(code: "foreground_changed", message: "\(prompt ? "A system prompt" : "Something else") took the screen from \(reported.app), so nothing \(swipes > 0 ? "more " : "")was sent. Look at the new screenshot before continuing.",
                           executed: swipes > 0, details: swipes > 0 ? ["swipes": swipes] : [:])
    }

    func perform(_ op: String, _ c: [String: Any]) throws -> [String: Any] {
        switch op {
        case "ping", "observe":
            break
        case "open_app":
            let id = try string(c, "bundle_id")
            // The prompt would stay on top of the new app, or leave without the user's answer.
            guard !front().prompt else { throw CommandError(code: "system_prompt", message: "A system prompt covers the screen, so \(id) was not opened. Ask the user how to answer it first.") }
            app = Self.application(id)
            bundle = id
            fast(on: app) { app.activate() }
            guard poll(10, { app.state == .runningForeground }) else { throw CommandError(code: "app_not_foreground", message: "\(id) did not come to the foreground; check that it is installed.", executed: true) }
        case "tap":
            let p = try targetCoordinate(c); fast { p.tap() }
        case "long_press":
            let seconds = double(c, "seconds") ?? 1
            let p = try targetCoordinate(c); fast { p.press(forDuration: seconds) }
        case "swipe":
            let (from, to) = try swipePath(try string(c, "direction"), region: c["region"])
            // At the default 500 pt/s a 100 pt drag flings 309 pt and skips whole rows; at 150 pt/s it scrolls 90 pt.
            fast { from.press(forDuration: 0.01, thenDragTo: to, withVelocity: 150, thenHoldForDuration: 0.1) }
        case "scroll_find":
            return try scrollFind(c)
        case "wait":
            return try waitElement(c)
        case "back":
            var back: [XCUIElement] = []
            // During a push the new content is readable before its back button is.
            guard search(2, {
                back = target().buttons.matching(identifier: "BackButton").allElementsBoundByIndex.filter { $0.isHittable }
                return back.count == 1
            }) else { throw CommandError(code: "no_back_button", message: "This screen has no back button; tap its close control or press the crown.") }
            let p = center(back[0])
            fast { p.tap() }
        case "crown":
            guard let turns = double(c, "turns") else { throw CommandError(code: "invalid_argument", message: "crown needs turns") }
            // Apple's header says positive scrolls up; measured on watchOS 27.2 positive moves toward the end.
            fast { XCUIDevice.shared.rotateDigitalCrown(delta: turns, velocity: XCUIGestureVelocity(2)) }
        case "press_button":
            switch try string(c, "name") {
            case "crown": XCUIDevice.shared.press(.home)
            case "action":
                guard XCUIDevice.shared.hasHardwareButton(.action) else { throw CommandError(code: "unsupported_button", message: "This watch has no Action button.") }
                XCUIDevice.shared.press(.action)
            default: throw CommandError(code: "unsupported_button", message: "Only crown and action are available to XCUITest.")
            }
        case "double_tap_gesture":
            guard XCUIDevice.shared.supportsHandGestures else { throw CommandError(code: "unsupported_gesture", message: "This watch does not support hand gestures.") }
            XCUIDevice.shared.perform(handGesture: .doubleTap)
        case "type_text":
            return try type(c)
        default:
            throw CommandError(code: "unknown_op", message: "Unknown or unreadable command: \(op)")
        }
        return [:]
    }

    private func runBatch(_ c: [String: Any], checkIssues: () throws -> Void) throws -> [String: Any] {
        guard let rawSteps = c["steps"] as? [[String: Any]], !rawSteps.isEmpty else {
            throw CommandError(code: "invalid_argument", message: "batch needs non-empty steps.")
        }
        deadline = Date().addingTimeInterval(35)
        var completed: [[String: Any]] = []
        for (index, step) in rawSteps.enumerated() {
            if index > 0, Date() > deadline {
                return [
                    "completed": completed.count,
                    "steps": completed,
                    "stopped_at": index,
                    "error": CommandError(code: "time_budget", message: "Batch used up its 35 s before step \(index).").dictionary,
                ]
            }
            let stepOp = step["op"] as? String ?? ""
            let stepStarted = Date()
            do {
                if ["batch", "quit", "observe", "ping"].contains(stepOp) {
                    throw CommandError(code: "invalid_argument", message: "Unsupported batch step op: \(stepOp)")
                }
                let out = try executeSingle(stepOp, step, checkIssues: checkIssues)
                var entry: [String: Any] = ["op": stepOp, "action_ms": Int(Date().timeIntervalSince(stepStarted) * 1000)]
                entry.merge(out) { _, new in new }
                completed.append(entry)
                if stepOp != "scroll_find" {
                    RunLoop.current.run(until: Date().addingTimeInterval(0.4))
                }
                reported = stepOp == "press_button" ? nil : front()
            } catch let error as CommandError {
                return ["completed": completed.count, "steps": completed, "stopped_at": index, "error": error.dictionary]
            } catch {
                let err = CommandError(code: "runner_error", message: "\(error)", executed: true)
                return ["completed": completed.count, "steps": completed, "stopped_at": index, "error": err.dictionary]
            }
        }
        return ["completed": completed.count, "steps": completed]
    }

    /// watchOS edits text in a system sheet. Its confirm button is localized, so it is located by
    /// position (top trailing) in the sheet, never by an English label.
    private func type(_ c: [String: Any]) throws -> [String: Any] {
        let text = try string(c, "text")
        var app = target()
        let replace = c["replace"] as? Bool ?? false
        // Watches without room for a QWERTY keyboard (SE, 40-44 mm) open the same sheet with Scribble and no keyboard element.
        let open = { [self] in
            app = target()
            return app.keyboards.firstMatch.exists || app.descendants(matching: .any).matching(identifier: "TextInputHost").firstMatch.exists
        }
        guard search(4, open) else {
            throw CommandError(code: "input_sheet_missing", message: "No text input sheet is open; tap the text field first.")
        }
        fast {
            let field = app.textViews.firstMatch
            if replace, field.exists, let old = field.value as? String, !old.isEmpty {
                app.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: old.count))
            }
            app.typeText(text)
        }
        var out: [String: Any] = [:]
        if c["verify"] as? Bool ?? false {
            var actual = ""
            let matched = poll(1) {
                let field = app.textViews.firstMatch
                actual = (field.exists ? field.value as? String : nil) ?? ""
                return replace ? actual == text : actual.hasSuffix(text)
            }
            guard matched else {
                throw CommandError(code: "input_mismatch", message: "Input sheet has '\(actual)', expected \(replace ? "'\(text)'" : "suffix '\(text)'").", executed: true, details: ["actual": actual])
            }
        }
        guard c["submit"] as? Bool ?? true else {
            out["submitted"] = false
            return out
        }
        waitOutBanner()  // It covers the confirm button.
        let width = app.frame.width
        let mirrored = Locale.Language(identifier: Locale.preferredLanguages.first ?? "en").characterDirection == .rightToLeft
        let confirm = app.buttons.allElementsBoundByIndex.filter { $0.isHittable && $0.frame.minY < 45 && ($0.frame.midX > width / 2) != mirrored }
        guard confirm.count == 1 else { throw CommandError(code: "confirm_not_found", message: "Text was typed but the sheet's confirm button is ambiguous; observe and tap it.", executed: true) }
        fast { confirm[0].tap() }
        guard poll(4, { !open() }) else { throw CommandError(code: "sheet_still_open", message: "Text was typed but the input sheet stayed open.", executed: true) }
        out["submitted"] = true
        return out
    }

    private func collectNodes() throws -> [MergedNode] {
        // Not element.frame: XCTest records a failure when a banner leaves at that moment, whereas snapshot() only throws.
        let source = try target().snapshot(), screen = source.frame
        var nodes: [MergedNode] = []
        func visit(_ s: any XCUIElementSnapshot) {
            let f = s.frame, value = s.value.map { "\($0)" } ?? ""
            // Null and infinite frames exist; they cannot be written as JSON or converted to Int.
            let sane = [f.minX, f.minY, f.width, f.height].allSatisfy { $0.magnitude < 100_000 }
            if sane, !(s.label.isEmpty && s.identifier.isEmpty && value.isEmpty), !f.isEmpty, f.intersects(screen), s.elementType != .application, s.elementType != .window {
                let cleanId = (!s.identifier.isEmpty && !s.identifier.hasPrefix("_Tt")) ? s.identifier : ""
                var node: [String: Any] = ["type": Self.names[s.elementType] ?? "Other", "rect": [f.minX, f.minY, f.width, f.height].map { ($0 * 10).rounded() / 10 }]
                if !s.label.isEmpty { node["label"] = s.label }
                if !cleanId.isEmpty, cleanId != s.label { node["id"] = cleanId }
                if !value.isEmpty, value != s.label { node["value"] = value }
                if !s.isEnabled { node["enabled"] = false }
                // SwiftUI repeats a row as cell, button and text at one place: merge them when overlapping, keeping the id and the specific type.
                let bucket = Int(f.midY / 8)
                if !s.label.isEmpty, let index = nodes.firstIndex(where: { $0.label == s.label && $0.value == value && Int($0.frame.midY / 8) == bucket && $0.frame.intersects(f) }) {
                    if nodes[index].dict["id"] == nil, let id = node["id"] { nodes[index].dict["id"] = id }
                    if nodes[index].rawId.isEmpty, !cleanId.isEmpty { nodes[index].rawId = cleanId }
                    if nodes[index].dict["type"] as? String == "Cell" {
                        nodes[index].dict["type"] = node["type"]
                        nodes[index].elementType = s.elementType
                    }
                } else if node.count > 2 {
                    nodes.append(MergedNode(dict: node, frame: f, label: s.label, value: value, rawId: cleanId, elementType: s.elementType))
                }
            }
            s.children.forEach(visit)
        }
        visit(source)
        return nodes
    }

    func tree(limit: Int) throws -> [String: Any] {
        let all = try collectNodes()
        return ["nodes": all.prefix(limit).map { $0.dict }, "truncated": all.count > limit]
    }

    private func parseSelector(_ raw: Any?, required: Bool) throws -> Query? {
        guard let raw = raw else {
            if required { throw CommandError(code: "invalid_argument", message: "Missing selector.") }
            return nil
        }
        guard let dict = raw as? [String: Any] else {
            throw CommandError(code: "invalid_argument", message: "selector must be an object.")
        }
        func optionalString(_ key: String) throws -> String? {
            guard let v = dict[key] else { return nil }
            guard let s = v as? String, !s.isEmpty else {
                throw CommandError(code: "invalid_argument", message: "\(key) must be a non-empty string.")
            }
            return s
        }
        let label = try optionalString("label")
        let labelContains = try optionalString("label_contains")
        let elementId = try optionalString("element_id")
        let type = try optionalString("type")
        let idx: Int?
        if dict["index"] != nil {
            guard let parsed = integer(dict, "index"), parsed >= 0 else {
                throw CommandError(code: "invalid_argument", message: "index must be a non-negative integer.")
            }
            idx = parsed
        } else {
            idx = nil
        }
        let hasFilter = label != nil || labelContains != nil || elementId != nil || type != nil
        if !hasFilter {
            if idx != nil {
                throw CommandError(code: "invalid_argument", message: "index must be combined with label, label_contains, element_id or type.")
            }
            if required {
                throw CommandError(code: "invalid_argument", message: "selector needs label, label_contains, element_id or type.")
            }
            return nil
        }
        return Query(label: label, labelContains: labelContains, elementId: elementId, type: type, index: idx)
    }

    private func matchNodes(_ selector: Query, in nodes: [MergedNode]) -> [MergedNode] {
        var deduped: [MergedNode] = []
        for node in nodes {
            let nodeLabel = node.dict["label"] as? String
            let nodeId = (node.dict["id"] as? String) ?? (node.rawId.isEmpty ? nil : node.rawId)
            let nodeType = node.dict["type"] as? String
            if let wanted = selector.label, nodeLabel != wanted { continue }
            if let wanted = selector.labelContains, !(nodeLabel?.contains(wanted) ?? false) { continue }
            if let wanted = selector.elementId, nodeId != wanted { continue }
            if let wanted = selector.type, nodeType != wanted { continue }
            let mid = CGPoint(x: node.frame.midX, y: node.frame.midY)
            if !deduped.contains(where: { $0.frame.contains(mid) }) {
                deduped.append(node)
            }
        }
        return deduped
    }

    private func candidates(_ nodes: [MergedNode]) -> [[String: Any]] {
        nodes.prefix(10).enumerated().map { index, node in
            [
                "index": index,
                "type": node.dict["type"] ?? "Other",
                "label": node.dict["label"] ?? NSNull(),
                "id": node.dict["id"] ?? NSNull(),
                "rect": node.dict["rect"] ?? [],
            ]
        }
    }

    /// Verifies the matched element at this specific frame is hittable, and returns its visible center.
    /// XCUIElement.tap() is silently swallowed by watchOS buttons that also carry a long-press gesture
    /// (measured 0/9 on 27.2); a coordinate tap is not (9/9).
    private func hittableCoordinate(for node: MergedNode) -> XCUICoordinate? {
        let app = target()
        let elements: [XCUIElement]
        if !node.rawId.isEmpty {
            elements = app.descendants(matching: .any).matching(identifier: node.rawId).allElementsBoundByIndex
        } else if !node.label.isEmpty {
            elements = app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", node.label)).allElementsBoundByIndex
        } else {
            elements = app.descendants(matching: node.elementType).allElementsBoundByIndex
        }
        let box = node.frame.insetBy(dx: -2, dy: -2)
        let nodeMid = CGPoint(x: node.frame.midX, y: node.frame.midY)
        let local = elements.filter { el in
            let ef = el.frame
            guard !ef.isEmpty else { return false }
            let elMid = CGPoint(x: ef.midX, y: ef.midY)
            return (box.contains(elMid) && ef.width <= node.frame.width + 4 && ef.height <= node.frame.height + 4)
                || (ef.insetBy(dx: -2, dy: -2).contains(nodeMid) && abs(ef.midY - node.frame.midY) <= 8)
        }
        guard let hit = local.first(where: { $0.elementType != .cell && $0.isHittable }) ?? local.first(where: { $0.isHittable }) else {
            return nil
        }
        var visible = hit.frame.intersection(app.frame)
        let nav = app.navigationBars.firstMatch
        if nav.exists {
            let navBottom = nav.frame.maxY
            // The translucent NavigationBar swallows taps on rows scrolled under it, yet they still report isHittable.
            // Its own controls lie entirely inside it and are left alone.
            if visible.minY < navBottom, visible.maxY > navBottom {
                guard visible.maxY > navBottom + 6 else { return nil }
                visible = CGRect(x: visible.minX, y: navBottom, width: visible.width, height: visible.maxY - navBottom)
            }
        }
        guard !visible.isEmpty else { return nil }
        return app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: visible.midX, dy: visible.midY))
    }

    private func centerVisible(_ node: MergedNode) -> Bool {
        let app = target(), screen = app.frame, nav = app.navigationBars.firstMatch
        return node.frame.midY > (nav.exists ? nav.frame.maxY : screen.minY) && node.frame.midY < screen.maxY
            && node.frame.midX > screen.minX && node.frame.midX < screen.maxX
    }

    private func targetCoordinate(_ c: [String: Any]) throws -> XCUICoordinate {
        let selector = try parseSelector(c, required: false)
        let hasPoint = c["x"] != nil || c["y"] != nil
        if selector != nil, hasPoint {
            throw CommandError(code: "invalid_argument", message: "\(op(c)) accepts either selector fields or x/y, not both.")
        }
        if let selector = selector {
            return try resolveElement(selector)
        }
        return try point(c, "x", "y")
    }

    private func resolveElement(_ selector: Query) throws -> XCUICoordinate {
        var matches: [MergedNode] = []
        _ = search(2) {
            matches = (try? collectNodes()).map { matchNodes(selector, in: $0) } ?? []
            return !matches.isEmpty
        }
        guard !matches.isEmpty else {
            throw CommandError(code: "element_not_found", message: "No element matching \(selector.summary) on screen.")
        }
        let chosen: MergedNode
        if let index = selector.index {
            guard index < matches.count else {
                throw CommandError(code: "element_not_found", message: "index \(index) is out of range for \(matches.count) match(es) of \(selector.summary).")
            }
            chosen = matches[index]
        } else if matches.count > 1 {
            throw CommandError(code: "ambiguous_target", message: "\(matches.count) elements match \(selector.summary); pass index from candidates.", details: ["candidates": candidates(matches)])
        } else {
            chosen = matches[0]
        }
        guard let coord = hittableCoordinate(for: chosen) ?? (waitOutBanner() ? hittableCoordinate(for: chosen) : nil) else {
            throw CommandError(code: "element_not_hittable", message: "Matched element (\(selector.summary)) exists but is covered or off screen; scroll first.")
        }
        return coord
    }

    private func waitElement(_ c: [String: Any]) throws -> [String: Any] {
        guard let selector = try parseSelector(c["selector"], required: true) else {
            throw CommandError(code: "invalid_argument", message: "wait needs selector.")
        }
        let timeout = double(c, "timeout_seconds") ?? 5
        guard timeout >= 0, timeout <= 20 else {
            throw CommandError(code: "invalid_argument", message: "timeout_seconds must be 0...20.")
        }
        var found: MergedNode?
        let ok = search(min(timeout, max(0, deadline.timeIntervalSinceNow))) {
            let matches = (try? collectNodes()).map { matchNodes(selector, in: $0) } ?? []
            if let idx = selector.index {
                guard idx < matches.count else { return false }
                found = matches[idx]
                return true
            }
            guard let first = matches.first else { return false }
            found = first
            return true
        }
        guard ok, let node = found else {
            throw CommandError(code: "wait_timeout", message: "Timed out after \(timeout) s waiting for \(selector.summary).")
        }
        return ["found": node.dict]
    }

    private func nodeSignature(_ nodes: [MergedNode]) -> [String] {
        nodes.map { n in
            let f = n.frame
            let type = n.dict["type"] as? String ?? ""
            let id = n.dict["id"] as? String ?? ""
            return "\(type)|\(n.label)|\(id)|\(n.value)|\(Int((f.minX / 2).rounded())),\(Int((f.minY / 2).rounded())),\(Int((f.width / 2).rounded())),\(Int((f.height / 2).rounded()))"
        }
    }

    private func scrollFind(_ c: [String: Any]) throws -> [String: Any] {
        guard let selector = try parseSelector(c["selector"], required: true) else {
            throw CommandError(code: "invalid_argument", message: "scroll_find needs selector.")
        }
        let direction = (c["direction"] as? String) ?? "up"
        guard ["up", "down", "left", "right"].contains(direction) else {
            throw CommandError(code: "invalid_argument", message: "direction must be up, down, left or right")
        }
        let maxSwipes = integer(c, "max_swipes") ?? 8
        guard (0...15).contains(maxSwipes) else {
            throw CommandError(code: "invalid_argument", message: "max_swipes must be 0...15.")
        }
        var swipes = 0
        var previousSignature: [String]?
        // Give up before the Mac does, or the watch would keep swiping unattended.
        let deadline = min(self.deadline, Date().addingTimeInterval(30))
        while true {
            try checkForeground(afterSwipes: swipes)
            let current = try collectNodes()
            let matches = matchNodes(selector, in: current)
            if selector.index == nil, matches.count > 1 {
                throw CommandError(code: "ambiguous_target", message: "\(matches.count) elements match \(selector.summary); pass index from candidates.", executed: swipes > 0, details: ["candidates": candidates(matches), "swipes": swipes])
            }
            let chosen: MergedNode?
            if let idx = selector.index {
                chosen = idx < matches.count ? matches[idx] : nil
            } else {
                chosen = matches.first
            }
            let signature = nodeSignature(current), ended = previousSignature == signature
            // A sliver at the edge counts only when the list cannot bring the target further in.
            if let chosen = chosen, hittableCoordinate(for: chosen) != nil, centerVisible(chosen) || ended || swipes >= maxSwipes || Date() > deadline {
                return ["found": chosen.dict, "swipes": swipes]
            }
            if ended {
                throw CommandError(code: "element_not_found", message: "Reached the end after \(swipes) swipe(s) without finding \(selector.summary).", executed: true, details: ["reached_end": true, "swipes": swipes])
            }
            if swipes >= maxSwipes || Date() > deadline {
                throw CommandError(code: "element_not_found", message: "Did not find \(selector.summary) within \(swipes) swipe(s); call again to continue.", executed: swipes > 0, details: ["reached_end": false, "swipes": swipes])
            }
            previousSignature = signature
            let path: (XCUICoordinate, XCUICoordinate)
            do {
                path = try swipePath(direction)
            } catch var error as CommandError {
                error.executed = swipes > 0
                error.details["swipes"] = swipes
                throw error
            }
            fast { path.0.press(forDuration: 0.01, thenDragTo: path.1, withVelocity: 150, thenHoldForDuration: 0.1) }
            swipes += 1
            RunLoop.current.run(until: Date().addingTimeInterval(0.4))
        }
    }

    /// A drag that starts and ends on one row is delivered as a tap at any speed (17 of 18 horizontal drags
    /// over Settings rows on 27.2), so choose a line that no single control covers, or refuse. A real touch has
    /// width: a line 0.15 pt outside a row tapped it 3 of 3 times on an Ultra 2, so the 4 pt gaps between rows are out too.
    private func swipePath(_ direction: String, region: Any? = nil) throws -> (XCUICoordinate, XCUICoordinate) {
        let app = target(), size = app.frame.size
        var box = CGRect(origin: .zero, size: size)
        if let rawRegion = region {
            guard let r = rawRegion as? [String: Any],
                  let rx = double(r, "x"), let ry = double(r, "y"),
                  let rw = double(r, "width"), let rh = double(r, "height"),
                  rw > 0, rh > 0 else {
                throw CommandError(code: "invalid_argument", message: "region needs x, y and positive width, height.")
            }
            guard rx >= 0, ry >= 0, rx + rw <= size.width, ry + rh <= size.height else {
                throw CommandError(code: "point_outside_screen", message: "region (\(rx), \(ry), \(rw), \(rh)) exceeds the \(Int(size.width))x\(Int(size.height)) pt screen.")
            }
            box = CGRect(x: rx, y: ry, width: rw, height: rh)
        }
        var controls: [CGRect] = []
        func visit(_ s: any XCUIElementSnapshot) {
            // A page of a paged view is a cell as large as the screen; dragging it is how pages are turned.
            let page = s.elementType == .cell && s.frame.height > size.height * 0.8
            if !page, [.button, .cell, .link, .switch, .toggle, .slider, .textField].contains(s.elementType) { controls.append(s.frame.insetBy(dx: -4, dy: -4)) }
            s.children.forEach(visit)
        }
        visit(try app.snapshot())
        let along: (CGFloat, CGFloat), vertical = direction == "up" || direction == "down"
        // Started near the edge, a sideways drag goes back instead of turning the page: up to 36 pt on 40 mm, 27 pt on an Ultra 2.
        let side = region == nil ? max(0.15, 44 / box.width) : 0.15
        switch direction {
        case "up": along = (0.8, 0.25)
        case "down": along = (0.3, 0.85)
        case "left": along = (1 - side, 0.1)
        case "right": along = (side, 0.9)
        default: throw CommandError(code: "invalid_argument", message: "direction must be up, down, left or right")
        }
        for across in (vertical ? [0.5, 0.25, 0.75, 0.97] : [0.5, 0.35, 0.65, 0.24, 0.97, 0.08]) as [CGFloat] {
            let points = [along.0, along.1].map {
                vertical
                    ? CGPoint(x: box.minX + across * box.width, y: box.minY + $0 * box.height)
                    : CGPoint(x: box.minX + $0 * box.width, y: box.minY + across * box.height)
            }
            if !controls.contains(where: { $0.contains(points[0]) && $0.contains(points[1]) }) {
                let line = points.map { app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: $0.x, dy: $0.y)) }
                return (line[0], line[1])
            }
        }
        throw CommandError(code: "swipe_would_tap", message: "Every \(direction) path stays on one control and watchOS would tap it. Use wua_back, wua_tap or another direction.")
    }

    private func center(_ element: XCUIElement) -> XCUICoordinate {
        let app = target(), visible = element.frame.intersection(app.frame)
        return app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: visible.midX, dy: visible.midY))
    }

    private func point(_ c: [String: Any], _ x: String, _ y: String) throws -> XCUICoordinate {
        let app = target(), size = app.frame.size
        guard let px = double(c, x), let py = double(c, y) else { throw CommandError(code: "invalid_argument", message: "\(op(c)) needs a selector or \(x)/\(y)") }
        guard px >= 0, py >= 0, px <= size.width, py <= size.height else { throw CommandError(code: "point_outside_screen", message: "(\(px), \(py)) is outside the \(Int(size.width))x\(Int(size.height)) pt screen.") }
        return app.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: px, dy: py))
    }

    private func op(_ c: [String: Any]) -> String { c["op"] as? String ?? "command" }

    private func string(_ c: [String: Any], _ key: String) throws -> String {
        guard let value = c[key] as? String, !value.isEmpty else { throw CommandError(code: "invalid_argument", message: "\(op(c)) needs \(key)") }
        return value
    }

    private func double(_ c: [String: Any], _ key: String) -> Double? {
        guard let n = c[key] as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() else { return nil }
        return n.doubleValue
    }

    private func integer(_ c: [String: Any], _ key: String) -> Int? {
        guard let n = c[key] as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() else { return nil }
        let d = n.doubleValue
        guard d.rounded() == d else { return nil }
        return n.intValue
    }

    /// waitForExistence always sleeps a second before its first check; most elements are already there.
    /// Looks again when a banner came up meanwhile: until it leaves, the app's own controls cannot be read.
    private func search(_ timeout: TimeInterval, _ condition: () -> Bool) -> Bool {
        poll(timeout, condition) || (waitOutBanner() && poll(min(timeout, 2), condition))
    }

    private func poll(_ timeout: TimeInterval, _ condition: () -> Bool) -> Bool {
        let deadline = Date().addingTimeInterval(timeout)
        while !condition() {
            guard Date() < deadline else { return false }
            RunLoop.current.run(until: Date().addingTimeInterval(0.1))
        }
        return true
    }

    /// XCTest waits up to 60 s for the app to go idle around every event, which animated watch screens never do.
    /// The skip is private API, so it is looked up at run time and XCTest's own behavior is kept without it.
    /// Approach from callstack/agent-device (MIT); see THIRD_PARTY_NOTICES.md.
    private func fast(on other: XCUIApplication? = nil, _ body: () -> Void) {
        let app = other ?? (self.app.state == .runningForeground ? self.app : shell), selector = NSSelectorFromString("_performWithInteractionOptions:block:")
        guard app.responds(to: selector) else { return body() }
        typealias Perform = @convention(c) (NSObject, Selector, UInt, @convention(block) () -> Void) -> Void
        let perform = unsafeBitCast(app.method(for: selector), to: Perform.self)
        let skipBeforeAndAfter: UInt = 1 | 2
        withoutActuallyEscaping(body) { perform(app, selector, skipBeforeAndAfter, $0) }
    }

    private static let names: [XCUIElement.ElementType: String] = [
        .button: "Button", .staticText: "Text", .cell: "Cell", .textField: "TextField", .secureTextField: "SecureTextField", .textView: "TextView",
        .switch: "Switch", .toggle: "Toggle", .slider: "Slider", .image: "Image", .navigationBar: "NavigationBar", .alert: "Alert", .link: "Link",
        .key: "Key", .picker: "Picker", .pickerWheel: "PickerWheel", .progressIndicator: "Progress", .tab: "Tab", .icon: "Icon", .searchField: "SearchField",
    ]
}
