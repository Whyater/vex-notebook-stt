import AppKit
import SwiftUI
import UniformTypeIdentifiers

/// Shuts the engine down when the app quits, so nothing is left running behind it.
final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationWillTerminate(_ notification: Notification) {
        MainActor.assumeIsolated { EngineLauncher.shared.stopIfOwned() }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }
}

@main
struct VexNotebookApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @State private var store = AppStore()

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environment(store)
                .frame(minWidth: 940, minHeight: 600)
                .task { await store.startUp() }
                .task { await pollForUpdates() }
        }
        .defaultSize(width: 1080, height: 720)
        .windowToolbarStyle(.unified)
        .commands {
            CommandGroup(replacing: .newItem) {
                Button("New Recording") {
                    NotificationCenter.default.post(name: .startRecordingRequested, object: nil)
                }
                .keyboardShortcut("n", modifiers: .command)
                .disabled(store.recording.isBusy || store.enrollment.active
                          || store.enrollment.processing || !store.engineOnline
                          || store.recordingBlockedByLLM)

                Button("Import a Recording…") {
                    NotificationCenter.default.post(name: .importRecordingRequested, object: nil)
                }
                .keyboardShortcut("i", modifiers: [.command, .shift])
                // Not gated on the language model the way recording is: the audio
                // already exists, so there is no session to waste by starting at a
                // bad moment.
                .disabled(store.recording.isBusy || store.enrollment.active
                          || store.enrollment.processing || !store.engineOnline)

                Button("Enroll a Voice…") {
                    NotificationCenter.default.post(name: .enrollVoiceRequested, object: nil)
                }
                .keyboardShortcut("e", modifiers: [.command, .shift])
                .disabled(store.recording.isBusy || store.enrollment.active
                          || store.enrollment.processing || !store.engineOnline)
            }
            CommandGroup(after: .toolbar) {
                Button("Refresh") { Task { await store.refresh() } }
                    .keyboardShortcut("r", modifiers: .command)
            }
        }
    }

    /// Picks up state changes without the user having to hit Refresh. Ticks quickly
    /// while a recording or enrollment is live so the timer and progress stay honest.
    @MainActor
    private func pollForUpdates() async {
        while !Task.isCancelled {
            let interval: Duration = store.wantsFastPolling ? .milliseconds(900) : .seconds(12)
            try? await Task.sleep(for: interval)
            guard !Task.isCancelled else { return }
            if store.wantsFastPolling {
                await store.refreshLiveStatus()
                if !store.recording.isBusy { await store.refresh() }
            } else {
                await store.refresh()
                // An engine that died after launch used to strand the window on
                // "engine unavailable" until someone pressed Restart Engine.
                await store.recoverEngineIfNeeded()
            }
        }
    }
}

extension Notification.Name {
    static let startRecordingRequested = Notification.Name("startRecordingRequested")
    static let enrollVoiceRequested = Notification.Name("enrollVoiceRequested")
    static let importRecordingRequested = Notification.Name("importRecordingRequested")
    static let reinforceVoiceRequested = Notification.Name("reinforceVoiceRequested")
}

struct ContentView: View {
    @Environment(AppStore.self) private var store
    @State private var showingNewRecording = false
    @State private var showingEnrollment = false
    @State private var reinforcingSpeaker: String?
    @State private var isImporting = false

    var body: some View {
        @Bindable var store = store

        NavigationSplitView {
            SidebarView()
                .navigationSplitViewColumnWidth(min: 240, ideal: 280, max: 380)
        } detail: {
            DetailView()
        }
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                RecordControl(
                    onStart: { showingNewRecording = true },
                    onStop: { Task { await store.stopRecording() } }
                )
            }
        }
        .sheet(isPresented: $showingNewRecording) {
            NewRecordingSheet { title in
                Task { await store.startRecording(title: title) }
            }
        }
        .sheet(isPresented: $showingEnrollment) {
            EnrollVoiceSheet(reinforcing: reinforcingSpeaker)
        }
        .onReceive(NotificationCenter.default.publisher(for: .startRecordingRequested)) { _ in
            showingNewRecording = true
        }
        .onReceive(NotificationCenter.default.publisher(for: .importRecordingRequested)) { _ in
            isImporting = true
        }
        .fileImporter(isPresented: $isImporting, allowedContentTypes: AudioImport.types) { result in
            guard case .success(let url) = result else { return }
            Task { await store.importRecording(from: url) }
        }
        .onReceive(NotificationCenter.default.publisher(for: .enrollVoiceRequested)) { _ in
            reinforcingSpeaker = nil
            showingEnrollment = true
        }
        .onReceive(NotificationCenter.default.publisher(for: .reinforceVoiceRequested)) { note in
            reinforcingSpeaker = note.object as? String
            showingEnrollment = true
        }
        // Pass the session into the action: SwiftUI clears `pendingDeletion` on dismiss
        // before the button runs, so reading it inside the action always found nil.
        .confirmationDialog(
            "Delete “\(store.pendingDeletion?.displayTitle ?? "")”?",
            isPresented: Binding(
                get: { store.pendingDeletion != nil },
                set: { if !$0 { store.pendingDeletion = nil } }
            ),
            titleVisibility: .visible,
            presenting: store.pendingDeletion
        ) { session in
            Button("Delete Session", role: .destructive) {
                Task { await store.delete(session) }
            }
            Button("Cancel", role: .cancel) {}
        } message: { _ in
            Text("This removes the transcript and notebook draft for good.")
        }
        .alert(
            "A Session Is Still Open",
            isPresented: Binding(
                get: { store.stuckSessionMessage != nil },
                set: { if !$0 { store.stuckSessionMessage = nil } }
            )
        ) {
            Button("Clear It and Record") { Task { await store.clearStuckSessionsAndRetry() } }
            Button("Cancel", role: .cancel) { store.stuckSessionMessage = nil }
        } message: {
            Text(store.stuckSessionMessage ?? "")
        }
        .alert(
            "Recording Finished With Warnings",
            isPresented: Binding(
                get: { !store.sessionWarnings.isEmpty },
                set: { if !$0 { store.sessionWarnings = [] } }
            )
        ) {
            Button("OK", role: .cancel) { store.sessionWarnings = [] }
        } message: {
            Text(store.sessionWarnings.joined(separator: "\n\n"))
        }
        .alert(
            "Something Went Wrong",
            isPresented: Binding(
                get: { store.actionError != nil },
                set: { if !$0 { store.actionError = nil } }
            )
        ) {
            Button("OK", role: .cancel) { store.actionError = nil }
        } message: {
            Text(store.actionError ?? "")
        }
    }
}

/// The one control that matters: start a session, or stop the one in progress.
///
/// Everything is rendered inside a TimelineView. Toolbar items don't reliably re-render
/// on observable changes, so without a clock driving them the elapsed time froze and —
/// worse — pressing Stop appeared to do nothing, because the button kept drawing its
/// old state until something else happened to invalidate it. Ticking gives every state
/// change a guaranteed repaint deadline.
private struct RecordControl: View {
    @Environment(AppStore.self) private var store
    let onStart: () -> Void
    let onStop: () -> Void

    /// Repaint often while something is in flight, lazily when idle.
    private var cadence: TimeInterval {
        (store.recording.isBusy || store.isStopping || store.isStarting) ? 0.2 : 2
    }

    var body: some View {
        TimelineView(.periodic(from: .now, by: cadence)) { context in
            content(now: context.date)
                // Without this the toolbar sizes the item to the text alone and the
                // icon/spinner spills outside the button's background.
                .fixedSize()
        }
    }

    @ViewBuilder
    private func content(now: Date) -> some View {
        if store.isStarting {
            // Opening the microphone can take several seconds the first time in a
            // fresh engine process; without this the button looks dead.
            busy("Starting…")
        } else if store.isStopping {
            // Shown the instant the button is pressed, before the engine replies.
            busy("Stopping…")
        } else if store.recording.isRecording {
            Button(action: onStop) {
                Label(clock(at: now), systemImage: "stop.fill")
                    .labelStyle(.titleAndIcon)
                    .monospacedDigit()
            }
            .buttonStyle(.borderedProminent)
            .tint(.red)
            .help("Stop recording and build the notebook draft")
        } else if store.recording.isProcessing {
            busy("Processing…")
        } else if store.llm.isLoading && store.llm.requiredToRecord {
            // Autostart is still bringing the model up. Saying so beats a disabled
            // button with no explanation, and it resolves itself within seconds.
            busy("Loading model…")
        } else {
            Button(action: onStart) {
                Label("Record", systemImage: "record.circle")
                    // Toolbars collapse to icon-only by default; this is the app's
                    // primary action, so it keeps its word.
                    .labelStyle(.titleAndIcon)
            }
            .buttonStyle(.borderedProminent)
            // Also gated on the language model: a session recorded without one still
            // transcribes, but its write-up silently comes from the rule-based writer,
            // and a build session can't be re-run once everyone has gone home.
            .disabled(!store.engineOnline || store.enrollment.active
                      || store.recordingBlockedByLLM)
            .help(store.llm.blockReason ?? "Start recording a build session")
        }
    }

    private func busy(_ text: String) -> some View {
        HStack(spacing: 6) {
            ProgressView().controlSize(.small)
            Text(text)
        }
        .font(.callout)
        .foregroundStyle(.secondary)
    }

    private func clock(at now: Date) -> String {
        let start = store.recordingStartedAt ?? now
        let seconds = max(0, Int(now.timeIntervalSince(start)))
        return String(format: "%d:%02d", seconds / 60, seconds % 60)
    }
}

