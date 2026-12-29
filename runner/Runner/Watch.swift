import XCTest

/// Carries out commands with XCUITest. Everything that can be decided without a watch is in Rules.swift.
@MainActor
final class Watch {
    /// Before every event XCTest answers prompts that are in the way by itself: it swipes them, then presses Cancel
    /// or Don't Allow. That is the user's decision. The switch is private API, so it is looked up at run time.
    private static func application(_ id: String) -> XCUIApplication {
        let app = XCUIApplication(bundleIdentifier: id)
        if app.responds(to: NSSelectorFromString("setDoesNotHandleUIInterruptions:")) { app.setValue(true, forKey: "doesNotHandleUIInterruptions") }
        return app
    }

    /// One look at the watch. Each query costs about 50 ms on hardware, so everything about one moment is decided from one look.
    private struct Look {
        var screen: Screen
        var root: XCUIElement
    }

    private let shell = Watch.application(Screen.face)
    private var app: XCUIApplication?
    private var opened = ""
    private var seen = Seen()
    private var bannerTime: TimeInterval = 0
    /// Many MCP clients give up on a call after 60 s, so whatever a command does shares one deadline.
    private var deadline = Date.distantFuture
    /// Until then the last gesture's animation runs. A row that still moves must not be touched where it was.
    private var still = Date.distantPast
    /// Until then the system may be busy with a turn of the crown, and drops or delays every other gesture.
    private var turning = Date.distantPast
    /// What XCTest reported during the current step.
    nonisolated(unsafe) var issues: [String] = []
    let size: CGSize

    init() { size = shell.frame.size }

    // MARK: Looking

    private var prompt: XCUIElement { shell.alerts.containing(Screen.content).firstMatch }

    /// A prompt, such as one for location access, belongs to the shell and covers an app that still counts as in front; the
    /// shell's own tree leaves its content out.
    private func look() -> Look {
        pause(still.timeIntervalSinceNow)
        let prompt = self.prompt
        if prompt.exists, let tree = try? prompt.snapshot() { return Look(screen: Screen(prompt: true, tree: Element(tree), size: size), root: prompt) }
        let page = (try? shell.snapshot()).map(Element.init) ?? Element()
        guard let app = app, app.state == .runningForeground else { return Look(screen: Screen(tree: page, size: size), root: shell) }
        if Screen.covered(by: page, height: size.height) { return Look(screen: Screen(prompt: true, tree: page, size: size), root: shell) }
        return Look(screen: Screen(app: opened, tree: (try? app.snapshot()).map(Element.init) ?? Element(), size: size), root: app)
    }

    /// A look without a notification banner, which hides the app's controls until it leaves.
    private func settled() -> Look {
        var now = look()
        guard now.screen.banner else { return now }
        let start = Date()
        while now.screen.banner, Date().timeIntervalSince(start) < 8, Date() < deadline {
            pause(0.1)
            now = look()
        }
        bannerTime += Date().timeIntervalSince(start)
        return now
    }

    /// A look at what the caller has seen. Refuses when something else has taken the screen for more than a moment.
    private func expected(leaving: Bool = false) throws -> Look {
        while Date() < turning {
            try reserve(0)
            pause(0.05)
            issues = []  // A late complaint about the crown is not about this step.
        }
        let start = Date()
        while true {
            let now = settled()
            guard seen.surprised(by: now.screen, leaving: leaving) else { return now }
            guard Date().timeIntervalSince(start) < 1 else {
                throw CommandError(code: "foreground_changed", message: "\(now.screen.prompt ? "A system prompt" : "Something else") took the screen from \(seen.app ?? "the last app"), so nothing was sent. Look at the new screenshot before continuing.")
            }
            pause(0.1)
        }
    }

    /// Looks until `body` finds something. Time spent waiting for a banner does not count.
    private func find<T>(within timeout: TimeInterval, _ next: () throws -> Look, _ body: (Look) throws -> T?) rethrows -> T? {
        let start = Date(), waited = bannerTime
        while true {
            if let found = try body(next()) { return found }
            guard Date().timeIntervalSince(start) - (bannerTime - waited) < timeout, Date() < deadline else { return nil }
            pause(0.1)
        }
    }

    private func pause(_ seconds: TimeInterval) { if seconds > 0 { RunLoop.current.run(until: Date().addingTimeInterval(seconds)) } }

    private func rest() { still = Date().addingTimeInterval(0.4) }

    /// Refuses a gesture that would last beyond the deadline.
    private func reserve(_ seconds: TimeInterval) throws {
        guard Date().addingTimeInterval(seconds) < deadline else {
            throw CommandError(code: "time_budget", message: "This would last longer than this call may. Observe, then send it on its own or in smaller parts.")
        }
    }

    /// Reads the screen for the caller, who has then seen it.
    func observe(_ mode: String) -> [String: Any] {
        deadline = Date().addingTimeInterval(8)
        var now = settled(), out: [String: Any] = [:]
        if mode == "screenshot" || mode == "both" {
            var image = XCUIScreen.main.screenshot()
            if !now.screen.prompt, prompt.exists {  // It came up in between: the picture must show what the nodes say.
                now = settled()
                image = XCUIScreen.main.screenshot()
            }
            out["png"] = image.pngRepresentation.base64EncodedString()
        }
        if mode == "tree" || mode == "both" {
            let nodes = now.screen.nodes
            out["nodes"] = nodes.prefix(80).map(\.dictionary)
            out["truncated"] = nodes.count > 80
        }
        out["foreground"] = now.screen.app
        if now.screen.prompt { out["system_prompt"] = true }
        if bannerTime > 0 { out["waited_for_notification"] = true }
        seen = Seen(app: now.screen.app, prompt: now.screen.prompt)
        return out
    }

    // MARK: Acting

    func execute(_ c: Command) throws -> [String: Any] {
        bannerTime = 0
        deadline = Date().addingTimeInterval(35)
        guard let steps = c.steps else { return try step(c) }
        var done: [[String: Any]] = []
        func stopped(_ error: CommandError) -> [String: Any] { ["completed": done.count, "steps": done, "stopped_at": done.count, "error": error.dictionary] }
        for next in steps {
            let started = Date()
            guard done.isEmpty || started < deadline else { return stopped(CommandError(code: "time_budget", message: "Batch used up its 35 s before step \(done.count).")) }
            do {
                let out = try step(next)
                done.append(out.merging(["op": next.op, "action_ms": started.elapsed]) { $1 })
                if done.count < steps.count { seen.stepped(next.op, to: settled().screen) }
            } catch let error as CommandError { return stopped(error) }
        }
        return ["completed": done.count, "steps": done]
    }

    private func step(_ c: Command) throws -> [String: Any] {
        issues = []
        var out = try perform(c)
        guard issues.isEmpty else { throw CommandError(code: "xctest_issue", message: issues.joined(separator: "; "), executed: true) }
        if let wanted = c.expect {
            guard find(within: 3, settled, { shows(wanted, $0) }) != nil else {
                throw CommandError(code: "expect_failed", message: "Expected \(wanted.summary) did not appear within 3 s.", executed: true)
            }
            out["expect_met"] = true
        }
        return out
    }

    private func shows(_ wanted: Target, _ now: Look) -> Node? {
        let found = now.screen.matches(wanted), index = wanted.index ?? 0
        return index < found.count ? found[index] : nil
    }

    private func perform(_ c: Command) throws -> [String: Any] {
        switch c.op {
        case "open_app":
            let id = c.bundleId ?? ""
            // The prompt would stay on top of the new app, or leave without the user's answer.
            guard try !expected(leaving: true).screen.prompt else { throw CommandError(code: "system_prompt", message: "A system prompt covers the screen, so \(id) was not opened. Ask the user how to answer it first.") }
            let app = Self.application(id)
            (self.app, opened) = (app, id)
            fast(on: app) { app.activate() }
            still = .distantPast  // Look for it at once and rest when it is there.
            guard find(within: 10, settled, { _ in app.state == .runningForeground ? true : nil }) != nil else {
                throw CommandError(code: "app_not_foreground", message: "\(id) did not come to the foreground; check that it is installed.", executed: true)
            }
            rest()
        case "tap":
            let p = try locate(c)
            fast { p.tap() }
        case "long_press":
            let p = try locate(c)
            try reserve(c.seconds ?? 1)
            fast { p.press(forDuration: c.seconds ?? 1) }
        case "swipe": drag(try expected().screen.swipe(c.direction ?? "up", in: c.region))
        case "scroll_find": return try scrollFind(c)
        case "wait":
            guard let wanted = c.selector, let node = find(within: c.timeoutSeconds ?? 5, settled, { shows(wanted, $0) }) else {
                throw CommandError(code: "wait_timeout", message: "Timed out waiting for \(c.selector?.summary ?? "").")
            }
            return ["found": node.dictionary]
        case "back":
            // During a push the new content is readable before its back button is.
            guard let p = try find(within: 2, { try expected() }, { now in
                self.only(now.screen.tree.all.filter { $0.type == "Button" && $0.id == "BackButton" }, now)
            }) else { throw CommandError(code: "no_back_button", message: "This screen has no back button; tap its close control or press the crown.") }
            fast { p.tap() }
        case "crown":
            _ = try expected()
            try turn(c.turns ?? 0)
        case "press_button":
            let crown = c.name == "crown"
            _ = try expected(leaving: crown)
            guard crown || XCUIDevice.shared.hasHardwareButton(.action) else { throw CommandError(code: "unsupported_button", message: "This watch has no Action button.") }
            if !crown { try reserve(6) }
            XCUIDevice.shared.press(crown ? .home : .action)
            rest()
        case "double_tap_gesture":
            _ = try expected()
            guard XCUIDevice.shared.supportsHandGestures else { throw CommandError(code: "unsupported_gesture", message: "This watch does not support hand gestures.") }
            XCUIDevice.shared.perform(handGesture: .doubleTap)
            rest()
        case "type_text": return try type(c)
        default: break  // observe: the caller looks afterwards anyway.
        }
        return [:]
    }

    /// watchOS edits text in a system sheet.
    private func type(_ c: Command) throws -> [String: Any] {
        let text = c.text ?? "", replace = c.replace ?? false
        guard let sheet = try find(within: 4, { try expected() }, { $0.screen.inputSheet ? $0 : nil }) else {
            throw CommandError(code: "input_sheet_missing", message: "No text input sheet is open; tap the text field first.")
        }
        func written(_ now: Look) -> String { now.screen.tree.all.first { $0.type == "TextView" }?.value ?? "" }
        let old = replace ? written(sheet) : ""
        try reserve(0.02 * Double(old.count + text.count))
        fast(on: app) {
            if !old.isEmpty { sheet.root.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: old.count)) }
            sheet.root.typeText(text)
        }
        if c.verify ?? false {
            var actual = ""
            guard find(within: 1, settled, { now in
                actual = written(now)
                return (replace ? actual == text : actual.hasSuffix(text)) ? true : nil
            }) != nil else {
                throw CommandError(code: "input_mismatch", message: "Input sheet has '\(actual)', expected \(replace ? "" : "it to end with ")'\(text)'.", executed: true, details: ["actual": actual])
            }
        }
        guard c.submit ?? true else { return ["submitted": false] }
        let rightToLeft = Locale.Language(identifier: Locale.preferredLanguages.first ?? "en").characterDirection == .rightToLeft
        guard let confirm = find(within: 1, settled, { only($0.screen.confirmButtons(rightToLeft: rightToLeft), $0) }) else {
            throw CommandError(code: "confirm_not_found", message: "Text was typed but the sheet's confirm button is ambiguous; observe and tap it.", executed: true)
        }
        fast { confirm.tap() }
        still = .distantPast
        guard find(within: 4, settled, { $0.screen.inputSheet ? nil : true }) != nil else {
            throw CommandError(code: "sheet_still_open", message: "Text was typed but the input sheet stayed open.", executed: true)
        }
        rest()
        return ["submitted": true]
    }

    private func scrollFind(_ c: Command) throws -> [String: Any] {
        let wanted = c.selector ?? c.target
        var direction = c.direction ?? "up", swipes = 0, before: Screen?
        do {
            while true {
                let now = try expected(), node = try now.screen.pick(wanted)
                let ended = before.map(now.screen.unmoved) ?? false
                let last = ended || swipes >= c.maxSwipes ?? 8 || Date() > deadline
                // A sliver at the edge counts only when the list cannot bring the target further in.
                if let node = node, last || now.screen.centered(node.main.frame), touch(node, now) != nil { return ["found": node.dictionary, "swipes": swipes] }
                guard !last else {
                    throw CommandError(code: "element_not_found", message: ended ? "Reached the end after \(swipes) swipe(s) without finding \(wanted.summary)." : "Did not find \(wanted.summary) within \(swipes) swipe(s); call again to continue.", details: ["reached_end": ended])
                }
                if swipes == 0, let node = node { direction = now.screen.direction(to: node.main.frame, planned: direction) }
                before = now.screen
                drag(try now.screen.swipe(direction))
                swipes += 1
            }
        } catch var error as CommandError {
            error.executed = swipes > 0
            error.details["swipes"] = swipes
            throw error
        }
    }

    // MARK: Touching

    private func locate(_ c: Command) throws -> XCUICoordinate {
        if let x = c.x, let y = c.y {
            _ = try expected()
            guard x <= size.width, y <= size.height else { throw CommandError(code: "point_outside_screen", message: "(\(x), \(y)) is outside the \(Int(size.width))x\(Int(size.height)) pt screen.") }
            return at(CGPoint(x: x, y: y))
        }
        var problem = CommandError(code: "element_not_found", message: "No element matching \(c.target.summary) on screen.")
        guard let p = try find(within: 2, { try expected() }, { now -> XCUICoordinate? in
            guard let node = try now.screen.pick(c.target) else { return nil }
            problem = CommandError(code: "element_not_hittable", message: "Matched element (\(c.target.summary)) exists but is covered or off screen; scroll first.")
            return touch(node, now)
        }) else { throw problem }
        return p
    }

    /// XCUIElement.tap() is silently swallowed by watchOS buttons that also carry a long-press gesture (measured 0/9 on 27.2);
    /// a coordinate tap is not (9/9).
    private func at(_ p: CGPoint) -> XCUICoordinate { shell.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: p.x, dy: p.y)) }

    private func touch(_ node: Node, _ now: Look) -> XCUICoordinate? {
        for part in node.parts.filter({ $0.type != "Cell" }) + node.parts.filter({ $0.type == "Cell" }) {
            if let p = now.screen.touchPoint(part.frame), hittable(part, now) { return at(p) }
        }
        return nil
    }

    private func only(_ buttons: [Element], _ now: Look) -> XCUICoordinate? {
        let ready = buttons.filter { hittable($0, now) }
        return ready.count == 1 ? now.screen.touchPoint(ready[0].frame).map(at) : nil
    }

    private func hittable(_ e: Element, _ now: Look) -> Bool {
        now.root.descendants(matching: .any).matching(NSPredicate { other, _ in
            guard let other = other as? XCUIElementAttributes else { return false }
            return other.frame == e.frame && other.label == e.label && Element.names[other.elementType] ?? "Other" == e.type
        }).firstMatch.isHittable
    }

    /// Faster than about 300 pt/s the list goes on by itself and skips whole rows: a drag of 138 pt moves it 128 pt at 150 and
    /// 300 pt/s, and about 360 pt at 600.
    private func drag(_ line: (from: CGPoint, to: CGPoint)) {
        let from = at(line.from), to = at(line.to)
        fast { from.press(forDuration: 0.01, thenDragTo: to, withVelocity: 300, thenHoldForDuration: 0.1) }
    }

    /// Apple's header says positive scrolls up; measured on watchOS 27.2 positive moves toward the end. XCTest's own call returns
    /// only 5 s after the crown has stopped. So that the caller sees the result at once, the same event is sent without waiting, by
    /// private API that is looked up at run time; `turning` delays what comes next instead.
    private func turn(_ turns: Double) throws {
        let seconds = abs(turns) / 2, device = XCUIDevice.shared
        let make = NSSelectorFromString("deviceEventForDigitalCrownRotation:velocity:"), interface = NSSelectorFromString("deviceEventAndStateInterface"), send = NSSelectorFromString("performDeviceEvent:completion:")
        try reserve(seconds + 6)
        guard let events: AnyClass = NSClassFromString("XCDeviceEvent"), let maker = class_getClassMethod(events, make), device.responds(to: interface),
              let sender = device.perform(interface)?.takeUnretainedValue() as? NSObject, sender.responds(to: send) else { return device.rotateDigitalCrown(delta: turns, velocity: 2) }
        typealias Make = @convention(c) (AnyClass, Selector, Double, Double) -> NSObject
        typealias Send = @convention(c) (NSObject, Selector, NSObject, @escaping @convention(block) (Bool, NSError?) -> Void) -> Void
        let event = unsafeBitCast(method_getImplementation(maker), to: Make.self)(events, make, turns, 2)
        turning = Date().addingTimeInterval(seconds + 10)  // Should the system never report the end.
        unsafeBitCast(sender.method(for: send), to: Send.self)(sender, send, event) { @Sendable _, error in  // Called on a queue of its own.
            DispatchQueue.main.async {
                self.turning = .distantPast
                if let error = error { self.issues.append(error.localizedDescription) }
            }
        }
        pause(seconds + 0.3)
        var now = look().screen, before: Screen
        repeat { pause(0.1); before = now; now = look().screen } while !now.unmoved(since: before) && Date() < deadline
    }

    /// XCTest waits up to 60 s for the app to go idle around every event, which animated watch screens never do.
    /// The skip is private API, so it is looked up at run time and XCTest's own behavior is kept without it.
    /// Approach from callstack/agent-device (MIT); see THIRD_PARTY_NOTICES.md.
    private func fast(on other: XCUIApplication? = nil, _ body: () -> Void) {
        let app = other ?? shell, selector = NSSelectorFromString("_performWithInteractionOptions:block:")
        defer { rest() }
        guard app.responds(to: selector) else { return body() }
        typealias Perform = @convention(c) (NSObject, Selector, UInt, @convention(block) () -> Void) -> Void
        let perform = unsafeBitCast(app.method(for: selector), to: Perform.self)
        let skipBeforeAndAfter: UInt = 1 | 2
        withoutActuallyEscaping(body) { perform(app, selector, skipBeforeAndAfter, $0) }
    }
}

extension Date {
    var elapsed: Int { Int(Date().timeIntervalSince(self) * 1000) }
}

extension Element {
    init(_ s: any XCUIElementSnapshot) {
        self.init(type: Self.names[s.elementType] ?? "Other", label: s.label, id: s.identifier.hasPrefix("_Tt") ? "" : s.identifier,
                  value: s.value.map { "\($0)" } ?? "", enabled: s.isEnabled, frame: Self.sane(s.frame), children: s.children.map(Element.init))
    }

    static let names: [XCUIElement.ElementType: String] = [
        .button: "Button", .staticText: "Text", .cell: "Cell", .textField: "TextField", .secureTextField: "SecureTextField", .textView: "TextView",
        .switch: "Switch", .toggle: "Toggle", .slider: "Slider", .image: "Image", .navigationBar: "NavigationBar", .alert: "Alert", .link: "Link",
        .key: "Key", .keyboard: "Keyboard", .application: "Application", .window: "Window", .picker: "Picker", .pickerWheel: "PickerWheel", .progressIndicator: "Progress", .tab: "Tab", .icon: "Icon", .searchField: "SearchField",
    ]
}
