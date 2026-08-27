import SwiftUI
import UniformTypeIdentifiers

struct DetailView: View {
    @Environment(AppStore.self) private var store
    @State private var tab: Tab = .draft

    enum Tab: String, CaseIterable, Identifiable {
        case draft = "Notebook Draft"
        case transcript = "Transcript"
        var id: String { rawValue }
    }

    var body: some View {
        Group {
            if !store.engineOnline {
                EngineOfflineView()
            } else if let problem = store.engineProblem {
                EngineProblemView(detail: problem)
            } else if let id = store.selectedSessionID,
                      store.liveState(for: id) == .recording {
                LiveRecordingView()
            } else if let id = store.selectedSessionID,
                      store.liveState(for: id) == .processing {
                ProcessingView()
            } else if let detail = store.detail {
                content(for: detail)
            } else if store.sessions.isEmpty {
                ContentUnavailableView {
                    Label("No Sessions Yet", systemImage: "mic")
                } description: {
                    Text("Press Record to capture your first build session.")
                }
            } else {
                ContentUnavailableView(
                    "No Session Selected",
                    systemImage: "sidebar.left",
                    description: Text("Choose a session from the sidebar.")
                )
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(.background)
    }

    @ViewBuilder
    private func content(for detail: SessionDetail) -> some View {
        VStack(spacing: 0) {
            SessionHeader(
                session: detail.session,
                segmentCount: detail.segments.count,
                durationMs: detail.durationMs
            )

            if let note = detail.session.notes, !note.isEmpty {
                LowSpeechNotice(note: note, audioPath: detail.audioPath)
                    .padding(.horizontal, 24)
                    .padding(.bottom, 14)
            }

            Picker("View", selection: $tab) {
                ForEach(Tab.allCases) { Text($0.rawValue).tag($0) }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .frame(maxWidth: 320)
            .padding(.bottom, 14)

            Divider()

            // Let the body claim the remaining height so the header stays pinned to
            // the top even when the body is a compact empty state.
            Group {
                switch tab {
                case .draft:
                    NotebookDraftView(entry: detail.notebookEntry, session: detail.session)
                case .transcript:
                    TranscriptView(segments: detail.segments)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(maxHeight: .infinity, alignment: .top)
    }
}

private struct SessionHeader: View {
    let session: SessionCore
    let segmentCount: Int
    let durationMs: Int?

    /// One quiet line instead of a row of badges. A completed session says nothing
    /// about being completed — that's just what a session is.
    private var metadata: String {
        var parts: [String] = []
        if let started = Timestamp.parse(session.startedAt) {
            parts.append(started.formatted(date: .long, time: .shortened))
        }
        if session.status == "error" {
            parts.append("didn't finish")
        }
        if session.status == "no_speech" {
            parts.append("no speech detected")
        }
        if segmentCount > 0 {
            parts.append("\(segmentCount) line\(segmentCount == 1 ? "" : "s")")
        }
        if let durationMs, durationMs > 0 {
            parts.append(durationMs.durationLabel)
        }
        return parts.joined(separator: "  ·  ")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(session.title?.isEmpty == false ? session.title! : "Untitled Session")
                .font(.largeTitle.weight(.semibold))
                .lineLimit(2)

            Text(metadata)
                .font(.callout)
                .foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 24)
        .padding(.top, 22)
        .padding(.bottom, 16)
    }
}

struct NotebookDraftView: View {
    let entry: NotebookEntry?
    let session: SessionCore
    var hadNoSpeech: Bool { session.status == "no_speech" }
    @State private var didCopy = false
    @State private var exportError: String?

    private var documentTitle: String {
        session.title?.isEmpty == false ? session.title! : "Build Session"
    }

    private var documentDate: String {
        String(session.startedAt.prefix(10))
    }

    var body: some View {
        if let entry {
            ScrollView {
                VStack(alignment: .leading, spacing: 24) {
                    SourceBanner(source: entry.source)

                    ForEach(entry.sections) { section in
                        if let body = section.body, !body.isEmpty {
                            VStack(alignment: .leading, spacing: 8) {
                                Label(section.label, systemImage: section.symbol)
                                    .font(.headline)
                                Text(body)
                                    .font(.body)
                                    .foregroundStyle(.secondary)
                                    .textSelection(.enabled)
                                    .fixedSize(horizontal: false, vertical: true)
                                    .lineSpacing(2)
                            }
                        }
                    }

                    HStack(spacing: 10) {
                        Button {
                            copy(entry.plainText)
                        } label: {
                            Label(
                                didCopy ? "Copied to Clipboard" : "Copy Draft for Notebook",
                                systemImage: didCopy ? "checkmark" : "doc.on.doc"
                            )
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(didCopy)
                        .animation(.easeInOut(duration: 0.15), value: didCopy)

                        Button {
                            export(entry)
                        } label: {
                            Label("Export…", systemImage: "square.and.arrow.up")
                        }
                    }
                    .controlSize(.large)
                    .padding(.top, 4)
                }
                .frame(maxWidth: 720, alignment: .leading)
                .padding(28)
            }
            .alert(
                "Couldn't Save the Export",
                isPresented: Binding(
                    get: { exportError != nil },
                    set: { if !$0 { exportError = nil } }
                )
            ) {
                Button("OK", role: .cancel) { exportError = nil }
            } message: {
                Text(exportError ?? "")
            }
        } else if hadNoSpeech {
            ContentUnavailableView(
                "No Speech Detected",
                systemImage: "waveform.slash",
                description: Text(
                    "Nothing audible was captured, so no draft was written. "
                    + "Check that the right microphone is selected and try again."
                )
            )
        } else {
            ContentUnavailableView(
                "No Draft Yet",
                systemImage: "doc.text",
                description: Text("A structured notebook draft is generated once the session finishes processing.")
            )
        }
    }

    private func copy(_ text: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        didCopy = true
        Task {
            try? await Task.sleep(for: .seconds(2))
            didCopy = false
        }
    }

    private func export(_ entry: NotebookEntry) {
        let panel = NSSavePanel()
        panel.title = "Export Notebook Draft"
        panel.nameFieldStringValue = "\(documentTitle.slugified).md"
        panel.allowedContentTypes = [UTType(filenameExtension: "md"), .plainText].compactMap { $0 }
        panel.canCreateDirectories = true

        guard panel.runModal() == .OK, let url = panel.url else { return }
        let isMarkdown = url.pathExtension.lowercased() == "md"
        let contents = isMarkdown
            ? entry.markdown(title: documentTitle, date: documentDate)
            : "\(documentTitle)\n\(documentDate)\n\n\(entry.plainText)"

        do {
            try contents.write(to: url, atomically: true, encoding: .utf8)
        } catch {
            // Saving into an unwritable location used to fail with no feedback at all,
            // leaving the user believing the export succeeded.
            exportError = error.localizedDescription
        }
    }
}

private struct SourceBanner: View {
    let source: String

    private var isLLM: Bool { source.lowercased().hasPrefix("llm") }

    var body: some View {
        HStack(alignment: .top, spacing: 9) {
            Image(systemName: isLLM ? "sparkles" : "exclamationmark.triangle.fill")
                .foregroundStyle(isLLM ? Color.accentColor : Color.orange)
            VStack(alignment: .leading, spacing: 2) {
                Text(isLLM ? "AI-structured draft" : "Rule-based draft — needs editing")
                    .font(.callout.weight(.medium))
                Text(isLLM
                     ? "Written by the local language model. Worth a quick read against the transcript."
                     : "No local language model was running, so this only groups raw sentences by keyword.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 0)
        }
        .padding(13)
        .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }
}

struct TranscriptView: View {
    let segments: [TranscriptSegment]
    @State private var didCopy = false

    private var unknownCount: Int {
        segments.filter { $0.speakerLabel == "Unknown" || $0.speakerLabel == nil }.count
    }

    var body: some View {
        if segments.isEmpty {
            ContentUnavailableView(
                "No Transcript",
                systemImage: "waveform",
                description: Text("No speech was transcribed for this session.")
            )
        } else {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 18) {
                    if unknownCount > 0 {
                        UnattributedNotice(count: unknownCount, total: segments.count)
                    }

                    ForEach(segments) { segment in
                        SegmentRow(segment: segment)
                    }

                    Button {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(segments.plainText, forType: .string)
                        didCopy = true
                        Task {
                            try? await Task.sleep(for: .seconds(2))
                            didCopy = false
                        }
                    } label: {
                        Label(
                            didCopy ? "Copied to Clipboard" : "Copy Full Transcript",
                            systemImage: didCopy ? "checkmark" : "doc.on.doc"
                        )
                    }
                    .controlSize(.large)
                    .disabled(didCopy)
                    .animation(.easeInOut(duration: 0.15), value: didCopy)
                    .padding(.top, 8)
                }
                .frame(maxWidth: 720, alignment: .leading)
                .padding(28)
            }
        }
    }
}

private struct UnattributedNotice: View {
    let count: Int
    let total: Int

    var body: some View {
        HStack(alignment: .top, spacing: 9) {
            Image(systemName: "person.crop.circle.badge.questionmark")
                .foregroundStyle(.orange)
            VStack(alignment: .leading, spacing: 2) {
                Text("\(count) of \(total) lines aren't attributed")
                    .font(.callout.weight(.medium))
                Text("Right-click any line to say who spoke it — the voice is learned from "
                     + "that line and the rest of the session is re-checked automatically.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 0)
        }
        .padding(13)
        .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .padding(.bottom, 6)
    }
}

private struct SegmentRow: View {
    @Environment(AppStore.self) private var store
    let segment: TranscriptSegment
    @State private var namingNewPerson = false
    @State private var newName = ""

    private var isUncertain: Bool {
        guard let confidence = segment.confidence else { return false }
        return confidence < 0.7
    }

    var body: some View {
        HStack(alignment: .top, spacing: 14) {
            Text(segment.timecode)
                .font(.system(.caption, design: .monospaced))
                .foregroundStyle(.tertiary)
                .frame(width: 46, alignment: .trailing)
                .padding(.top, 3)

            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Text(segment.speakerName)
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(segment.isUnattributed ? .secondary : .primary)
                    if segment.manuallySet {
                        Image(systemName: "checkmark.seal.fill")
                            .font(.caption2)
                            .foregroundStyle(.tint)
                            .help("You assigned this line")
                    } else if let confidence = segment.confidence {
                        Text("\(Int(confidence * 100))%")
                            .font(.caption2)
                            .foregroundStyle(isUncertain ? Color.orange : Color.secondary)
                            .help(isUncertain
                                  ? "Low confidence in who said this — right-click to correct it"
                                  : "Speaker match confidence")
                    }
                }
                Text(segment.text)
                    .font(.body)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                    .lineSpacing(2)
            }
        }
        .contentShape(Rectangle())
        .contextMenu { assignMenu }
        .sheet(isPresented: $namingNewPerson) {
            NameNewSpeakerSheet(quote: segment.text) { name in
                Task { await store.assign(segment: segment, to: name) }
            }
        }
    }

    /// Correcting a line is also the fastest way to teach a voice: the engine learns
    /// from that line's audio and re-checks the rest of the session.
    @ViewBuilder
    private var assignMenu: some View {
        Section("Who said this?") {
            ForEach(store.activeSpeakers) { speaker in
                Button(speaker.name) {
                    Task { await store.assign(segment: segment, to: speaker.name) }
                }
                .disabled(speaker.name == segment.speakerLabel)
            }
            Button("Someone else…") { namingNewPerson = true }
        }
        if !segment.isUnattributed {
            Divider()
            Button("Clear attribution") {
                Task { await store.assign(segment: segment, to: nil) }
            }
        }
    }
}

/// Names a person who isn't on the roster yet, straight from a line they spoke.
private struct NameNewSpeakerSheet: View {
    @Environment(\.dismiss) private var dismiss
    let quote: String
    let onName: (String) -> Void
    @State private var name = ""
    @FocusState private var focused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("Who said this?")
                .font(.title2.weight(.semibold))
            Text("“\(quote)”")
                .font(.callout)
                .foregroundStyle(.secondary)
                .lineLimit(3)
                .padding(.top, 6)
                .padding(.bottom, 16)

            TextField("Name", text: $name, prompt: Text("Abyan"))
                .textFieldStyle(.roundedBorder)
                .controlSize(.large)
                .focused($focused)
                .onSubmit(submit)

            Text("Their voice profile is built from this line, and the rest of the "
                 + "session is re-checked against it.")
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, 10)

            HStack {
                Spacer()
                Button("Cancel") { dismiss() }
                    .keyboardShortcut(.cancelAction)
                Button("Assign", action: submit)
                    .keyboardShortcut(.defaultAction)
                    .buttonStyle(.borderedProminent)
                    .disabled(name.trimmingCharacters(in: .whitespaces).isEmpty)
            }
            .controlSize(.large)
            .padding(.top, 22)
        }
        .padding(24)
        .frame(width: 460)
        .onAppear { focused = true }
    }

    private func submit() {
        let trimmed = name.trimmingCharacters(in: .whitespaces)
        guard !trimmed.isEmpty else { return }
        onName(trimmed)
        dismiss()
    }
}

struct CommandHint: View {
    let command: String

    var body: some View {
        Text(command)
            .font(.system(.callout, design: .monospaced))
            .padding(.horizontal, 10)
            .padding(.vertical, 5)
            .background(.quaternary, in: RoundedRectangle(cornerRadius: 6))
            .textSelection(.enabled)
    }
}

/// The engine is running but can't serve data — usually a database path that
/// doesn't exist or isn't writable. Saying "offline" here would send the user
/// off restarting a server that's already up.
struct EngineProblemView: View {
    @Environment(AppStore.self) private var store
    let detail: String

    var body: some View {
        ContentUnavailableView {
            Label("Database Unavailable", systemImage: "externaldrive.badge.questionmark")
        } description: {
            VStack(spacing: 10) {
                Text(detail)
                    .multilineTextAlignment(.center)
                Text("The notebook database couldn't be opened at its configured location.")
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
            }
        } actions: {
            Button("Try Again") { Task { await store.refresh() } }
                .controlSize(.large)
        }
    }
}

struct EngineOfflineView: View {
    @Environment(AppStore.self) private var store

    var body: some View {
        ContentUnavailableView {
            Label("Engine Not Running", systemImage: "bolt.horizontal.circle")
        } description: {
            Text("The transcription engine isn't responding. Trying again will restart it.")
                .multilineTextAlignment(.center)
        } actions: {
            Button("Restart Engine") { Task { await store.startUp() } }
                .controlSize(.large)
                .buttonStyle(.borderedProminent)
        }
    }
}


/// What you see while a session is actively being captured: the conversation as it
/// happens, rather than a waveform and a stopwatch.
///
/// Everything on screen here is provisional — a smaller model's read of the last few
/// seconds, thrown away when Stop is pressed. The footer says so, because a panel of
/// attributed lines looks exactly like the transcript that does get kept, and the two
/// must not be confused: this one is for following along, not for reading back.
struct LiveRecordingView: View {
    @Environment(AppStore.self) private var store

    private var transcript: LiveTranscript? { store.recording.liveTranscript }
    private var lines: [LiveLine] { transcript?.lines ?? [] }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            header
            transcriptBody
            footer
        }
        .padding(20)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    private var header: some View {
        HStack(spacing: 10) {
            // phaseAnimator, not .symbolEffect: that one only drives SF Symbol images,
            // so on a plain Circle it compiles and then does nothing at all.
            Circle()
                .fill(.red)
                .frame(width: 9, height: 9)
                .phaseAnimator([1.0, 0.25]) { view, opacity in
                    view.opacity(opacity)
                } animation: { _ in .easeInOut(duration: 0.8) }

            TimelineView(.periodic(from: .now, by: 1)) { context in
                Text(clock(at: context.date))
                    .font(.system(size: 26, weight: .light, design: .rounded).monospacedDigit())
            }

            Text(store.recording.title ?? "Recording")
                .font(.headline)

            Spacer()

            Text(enrolledSummary)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    @ViewBuilder
    private var transcriptBody: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 9) {
                    ForEach(lines) { line in
                        HStack(alignment: .firstTextBaseline, spacing: 7) {
                            if let speaker = line.speaker {
                                Text("\(speaker):")
                                    .font(.body.weight(line.isUnknown ? .regular : .semibold))
                                    .foregroundStyle(line.isUnknown ? AnyShapeStyle(.tertiary)
                                                                    : AnyShapeStyle(Color.accentColor))
                            }
                            Text(line.text)
                                .textSelection(.enabled)
                        }
                        .id(line.id)
                        .transition(.opacity)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(12)
            }
            .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 8))
            .overlay {
                if lines.isEmpty { emptyState }
            }
            // Follow the conversation as it arrives. Keyed on the last id rather than
            // the array so this fires once per new line, not on every poll.
            .onChange(of: lines.last?.id) { _, newValue in
                guard let newValue else { return }
                withAnimation(.easeOut(duration: 0.2)) {
                    proxy.scrollTo(newValue, anchor: .bottom)
                }
            }
        }
    }

    @ViewBuilder
    private var emptyState: some View {
        if transcript?.isWarming ?? false {
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text("Warming up the transcriber…")
            }
            .font(.callout)
            .foregroundStyle(.secondary)
        } else {
            Text(emptyMessage)
                .font(.callout)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 380)
        }
    }

    /// No transcript at all means an engine older than this feature — the app and the
    /// engine are installed separately, so that pairing is entirely normal after an
    /// update. Fall back to what this screen used to say rather than spinning forever.
    private var isPreviewAbsent: Bool { transcript == nil || (transcript?.isOff ?? false) }

    private var emptyMessage: String {
        if isPreviewAbsent {
            return "Talk normally — everything is being captured. Press Stop when you're done "
                 + "and the notebook draft gets written automatically."
        }
        if transcript?.isUnavailable ?? false {
            return "The live preview isn't running. Your recording is unaffected."
        }
        return "Listening. What's said will appear here as you talk."
    }

    /// The note is the warning channel and carries the detail; `emptyMessage` only ever
    /// gives the one-line version, so the two never say the same thing twice.
    private var footer: some View {
        let note = transcript?.note ?? ""
        let fallback: String
        if transcript == nil {
            fallback = ""   // nothing to promise: this engine has no preview to speak of
        } else if transcript?.isOff ?? false {
            fallback = "Live preview is off — turn it on with: vex-notebook config set live_preview true"
        } else {
            fallback = "Live preview — the saved transcript is re-made from the full recording when you stop."
        }
        return Text(note.isEmpty ? fallback : note)
            .font(.caption)
            .foregroundStyle(note.isEmpty ? AnyShapeStyle(.tertiary) : AnyShapeStyle(Color.orange))
            .multilineTextAlignment(.center)
            .frame(maxWidth: .infinity)
    }

    private var enrolledSummary: String {
        if isPreviewAbsent { return "" }
        let count = store.activeSpeakers.count
        guard count > 0 else { return "No voices enrolled — lines won't be named" }
        return "\(count) voice\(count == 1 ? "" : "s") enrolled"
    }

    private func clock(at now: Date) -> String {
        let start = store.recordingStartedAt ?? now
        let seconds = max(0, Int(now.timeIntervalSince(start)))
        return String(format: "%d:%02d", seconds / 60, seconds % 60)
    }
}

/// Shown between pressing Stop and the draft being ready, with whatever step the
/// engine is currently on. Saying "No Draft Yet" here implied nothing was happening.
struct ProcessingView: View {
    @Environment(AppStore.self) private var store

    var body: some View {
        VStack(spacing: 16) {
            ProgressView()
                .controlSize(.large)
            Text("Writing up this session")
                .font(.title3.weight(.medium))
            Text(store.recording.detail.isEmpty
                 ? "Transcribing and drafting…"
                 : store.recording.detail)
                .font(.callout)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 420)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

/// Shown when a recording captured far less speech than its length implies — the case
/// where a closed MacBook lid silently disconnects the microphone in hardware.
struct LowSpeechNotice: View {
    let note: String
    let audioPath: String?
    @State private var copied = false

    var body: some View {
        HStack(alignment: .top, spacing: 9) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(.orange)
            VStack(alignment: .leading, spacing: 4) {
                Text("Very little speech was captured")
                    .font(.callout.weight(.medium))
                Text(note)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                if let audioPath {
                    Button {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(
                            "vex-notebook record import '\(audioPath)'", forType: .string)
                        copied = true
                        Task {
                            try? await Task.sleep(for: .seconds(2))
                            copied = false
                        }
                    } label: {
                        Label(copied ? "Command copied" : "Copy command to re-run this recording",
                              systemImage: copied ? "checkmark" : "arrow.clockwise")
                    }
                    .controlSize(.small)
                    .padding(.top, 3)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(13)
        .background(.quaternary.opacity(0.5),
                    in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }
}
