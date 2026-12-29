import SwiftUI
import UserNotifications

/// Placeholder host required by XCUITest. Its controls double as the end-to-end fixture.
@main
struct HostApp: App {
    @State private var count = 0
    @State private var held = 0
    @State private var text = ""
    @State private var twinA = 0
    @State private var twinB = 0
    @State private var slowRuns = 0
    @State private var slowReady = false
    @State private var asking = false
    // Shown on the buttons themselves: how many rows fit below them depends on the watch.
    @State private var answer = "none"
    @State private var access = "none"
    @State private var notifies = false
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            NavigationStack {
                List {
                    Button("Count \(count)") { count += 1 }
                        // Kept on purpose: this combination swallows XCUIElement.tap().
                        .onLongPressGesture {}
                        .accessibilityIdentifier("fixture.count")
                    TextField("Input", text: $text).accessibilityIdentifier("fixture.input")
                    Text("echo:" + text).accessibilityIdentifier("fixture.echo")
                    Text("Held \(held)")
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .contentShape(Rectangle())
                        .onLongPressGesture { held += 1 }
                        .accessibilityIdentifier("fixture.held")
                    ForEach(0..<12, id: \.self) { Text("Row \($0)") }
                    NavigationLink("Pages") {
                        // The spinner never rests, and XCTest would wait for it around every event.
                        TabView { ForEach(1..<4) { page in VStack { Text("Page \(page)"); ProgressView() } } }.tabViewStyle(.page)
                    }.accessibilityIdentifier("fixture.pages")
                    Button("Ask \(answer)") { asking = true }.accessibilityIdentifier("fixture.ask")
                    // Asks after the tap has been reported, so the next step is the first to meet the prompt.
                    Button("System \(access)") {
                        DispatchQueue.main.asyncAfter(deadline: .now() + 2) {
                            UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { granted, _ in
                                DispatchQueue.main.async { access = granted ? "allowed" : "denied" }
                            }
                        }
                    }.accessibilityIdentifier("fixture.ask.system")
                    // Sent once another app is in front: watchOS shows no banner for the app being used.
                    Button(notifies ? "Notify later" : "Notify") { notifies = true }.accessibilityIdentifier("fixture.notify")
                    Text(slowReady ? "Slow Ready \(slowRuns)" : "Idle")
                        .accessibilityIdentifier(slowReady ? "fixture.slow.done" : "fixture.slow.idle")
                    Button("Trigger Slow") {
                        slowReady = false
                        slowRuns += 1
                        let run = slowRuns
                        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                            if slowRuns == run { slowReady = true }
                        }
                    }.accessibilityIdentifier("fixture.slow")
                    Button("Twin") { twinA += 1 }.accessibilityIdentifier("fixture.twin.0")
                    Button("Twin") { twinB += 1 }.accessibilityIdentifier("fixture.twin.1")
                    Text("Twins \(twinA):\(twinB)").accessibilityIdentifier("fixture.twins")
                }
                .alert("Fixture Alert", isPresented: $asking) {
                    Button("Keep", role: .cancel) { answer = "keep" }
                    Button("Change") { answer = "change" }
                }
                .navigationTitle("iWatch-use")
                .onChange(of: phase) {
                    let center = UNUserNotificationCenter.current()
                    if phase == .active { center.removeAllDeliveredNotifications() }
                    guard phase == .background, notifies else { return }
                    notifies = false
                    let content = UNMutableNotificationContent()
                    content.title = "Fixture notification"
                    content.body = "Leaves by itself"
                    center.add(UNNotificationRequest(identifier: "fixture", content: content, trigger: UNTimeIntervalNotificationTrigger(timeInterval: 2, repeats: false)))
                }
            }
        }
    }
}
