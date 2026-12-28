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
    @State private var answer = "none"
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
                    Button("Ask") { asking = true }.accessibilityIdentifier("fixture.ask")
                    Button("Ask System") {
                        UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { granted, _ in
                            DispatchQueue.main.async { answer = granted ? "allowed" : "denied" }
                        }
                    }.accessibilityIdentifier("fixture.ask.system")
                    Text("Answer \(answer)").accessibilityIdentifier("fixture.answer")
                    Button("Notify") {
                        let content = UNMutableNotificationContent()
                        content.title = "Fixture notification"
                        content.body = "Leaves by itself"
                        // Shown only while another app is in front.
                        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: "fixture", content: content, trigger: UNTimeIntervalNotificationTrigger(timeInterval: 3, repeats: false)))
                    }.accessibilityIdentifier("fixture.notify")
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
                .onChange(of: phase) { if phase == .active { UNUserNotificationCenter.current().removeAllDeliveredNotifications() } }
            }
        }
    }
}
