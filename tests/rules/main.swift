import Foundation

// Answers questions about Rules.swift, one JSON object per line, so that tests/test_rules.py can try it with random screens.

struct Question: Decodable {
    struct Shown: Decodable {
        var app: String?
        var prompt: Bool?
        var tree: Element
        var size: [Double]
        var screen: Screen { Screen(app: app ?? Screen.face, prompt: prompt ?? false, tree: tree, size: CGSize(width: size[0], height: size[1])) }
    }
    struct Step: Decodable { var op: String; var app: String; var prompt: Bool }
    var ask: String
    var screen, before: Shown?
    var target: Target?
    var direction: String?
    var region: Region?
    var frame: CGRect?
    var steps: [Step]?
    var folder: String?
}

func list(_ p: CGPoint) -> [Double] { [p.x, p.y] }
func list(_ r: CGRect) -> [Double] { [r.minX, r.minY, r.width, r.height] }
var inbox: Inbox?

func reply(_ q: Question) throws -> [String: Any] {
    let screen = q.screen?.screen ?? Screen(size: .zero)
    switch q.ask {
    case "nodes": return ["nodes": screen.nodes.map { ["node": $0.dictionary, "frame": list($0.main.frame), "parts": $0.parts.map { list($0.frame) }] as [String: Any] }]
    case "matches": return ["found": screen.matches(q.target!).map(\.dictionary), "pick": try screen.pick(q.target!)?.dictionary ?? NSNull()]
    case "swipe":
        let line = try screen.swipe(q.direction!, in: q.region)
        return ["from": list(line.from), "to": list(line.to)]
    case "touch": return ["point": screen.touchPoint(q.frame!).map(list) ?? NSNull(), "centered": screen.centered(q.frame!), "direction": screen.direction(to: q.frame!, planned: q.direction ?? "up")]
    case "facts": return ["banner": screen.banner, "covered": Screen.covered(by: screen.tree, height: screen.size.height), "sheet": screen.inputSheet,
                          "content": screen.tree.all.contains { Screen.content.evaluate(with: ["label": $0.label]) },
                          "confirm": [false, true].map { screen.confirmButtons(rightToLeft: $0).map { list($0.frame) } }]
    case "sane": return ["frame": list(Element.sane(q.frame!))]
    case "unmoved": return ["unmoved": screen.unmoved(since: q.before!.screen)]
    case "command":  // What the runner understands of a command the Mac has accepted.
        let c = try decoder.decode(Command.self, from: Data(q.folder!.utf8))
        return ["op": c.op, "steps": (c.steps ?? []).map(\.op), "target": c.target.summary, "expect": c.expect?.summary ?? "", "text": c.text ?? "", "point": [c.x ?? -1, c.y ?? -1], "region": c.region != nil]
    case "seen":  // The first step is what the caller was shown; the rest is one batch.
        var seen = Seen(app: q.steps![0].app, prompt: q.steps![0].prompt), out: [Bool] = []
        for (i, step) in q.steps!.enumerated().dropFirst() {
            let now = Screen(app: step.app, prompt: step.prompt, size: .zero)
            out.append(seen.surprised(by: now, leaving: step.op == "open_app"))
            if i + 1 < q.steps!.count { seen.stepped(step.op, to: now) }
        }
        return ["surprised": out]
    case "inbox": inbox = try Inbox(folder: URL(fileURLWithPath: q.folder!)); return [:]
    case "next": return ["id": inbox!.next()?.id ?? NSNull()]
    default: fatalError(q.ask)
    }
}

let decoder = JSONDecoder()
decoder.keyDecodingStrategy = .convertFromSnakeCase
decoder.nonConformingFloatDecodingStrategy = .convertFromString(positiveInfinity: "inf", negativeInfinity: "-inf", nan: "nan")
while let line = readLine() {
    var out: [String: Any]
    do { out = try reply(decoder.decode(Question.self, from: Data(line.utf8))) } catch let error as CommandError { out = ["error": error.dictionary] }
    FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: out) + Data("\n".utf8))
}
