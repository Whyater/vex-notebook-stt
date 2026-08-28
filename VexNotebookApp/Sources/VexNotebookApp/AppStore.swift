import Foundation
import Observation

enum LiveSessionState {
    case none, recording, processing
}

@MainActor
@Observable
final class AppStore {
    var sessions: [SessionSummary] = []
    var speakers: [SpeakerProfile] = []
    var selectedSessionID: Int?
    var detail: SessionDetail?
    var engineOnline = false
    var isLoading = false
    var searchText = ""
    var pendingDeletion: SessionSummary?
    /// Set when the engine is reachable but can't serve data (e.g. a bad database path).
    var engineProblem: String?
    var startupMessage: String?

    var recording: RecordingStatus = .idle
    var enrollment: EnrollmentStatus = .idle
    /// Optimistic until the engine says otherwise, so the Record button isn't disabled
    /// for the moment between launch and the first poll.
    var llm: LLMStatus = .unknown
    var actionError: String?
    var isStopping = false
    var isStarting = false
    var isImporting = false
    /// Surfaced once, after a recording finishes — dropped samples and the like.
    var sessionWarnings: [String] = []
    /// Set when a start was refused because an earlier session is stuck mid-flight.
    var stuckSessionMessage: String?
    /// What the last hand-correction achieved, shown briefly.
    var attributionNote: String?
    /// Remembered so "Clear It and Record" can retry the same session name.
    private var lastAttemptedTitle: String?

    /// Local anchor for the elapsed-time display. The toolbar renders the clock from
    /// this with a TimelineView, so it ticks every second on its own instead of only
    /// when a poll happens to land (and to survive toolbars not re-rendering on
    /// observable changes).
    var recordingStartedAt: Date?

    /// What's happening to a given session right now, so the sidebar never says
    /// "Recording…" for something that already moved on to processing.
    func liveState(for sessionID: Int) -> LiveSessionState {
        guard recording.sessionID == sessionID else { return .none }
        if recording.isRecording { return .recording }
        if recording.isProcessing || isStopping { return .processing }
        return .none
    }

    var filteredSessions: [SessionSummary] {
        let query = searchText.trimmingCharacters(in: .whitespaces)
        guard !query.isEmpty else { return sessions }
        return sessions.filter { $0.displayTitle.localizedCaseInsensitiveContains(query) }
    }

    var activeSpeakers: [SpeakerProfile] { speakers.filter(\.active) }

    /// Poll fast while something is actively happening, slowly otherwise.
    var wantsFastPolling: Bool {
        recording.isBusy || enrollment.active || enrollment.processing || isStarting
            || isStopping || isImporting
    }

    // MARK: - Startup

    func startUp() async {
        isLoading = true
        startupMessage = "Starting the transcription engine…"
        let ready = await EngineLauncher.shared.ensureRunning()
        startupMessage = nil
        isLoading = false
        if !ready {
            engineOnline = false
            engineProblem = EngineLauncher.shared.launchFailure
            return
        }
        await refresh()
    }

    // MARK: - Data

    /// Set while a lost engine is being brought back, so recovery isn't attempted twice
    /// over from two polls landing together.
    private var isRecoveringEngine = false

    /// Bring the engine back if it has gone away.
    ///
    /// `ensureRunning` used to be called only at launch, so an engine that died later —
    /// crashed, ran out of memory, or was killed — left the window showing "engine
    /// unavailable" until someone found the Restart Engine button. Nothing about that
    /// needed a human: relaunching is exactly what the app already knows how to do.
    func recoverEngineIfNeeded() async {
        guard !engineOnline, !isRecoveringEngine, !recording.isBusy else { return }
        isRecoveringEngine = true
        defer { isRecoveringEngine = false }
        if await EngineLauncher.shared.ensureRunning() {
            engineProblem = nil
            await refresh()
        } else {
            engineProblem = EngineLauncher.shared.launchFailure
        }
    }

    func refresh() async {
        let health = await APIClient.shared.health()
        engineOnline = health != nil
        engineProblem = health?.isHealthy == false ? health?.detail : nil

        guard let health, health.isHealthy else {
            sessions = []
            speakers = []
            detail = nil
            return
        }

        await refreshLiveStatus()

        do {
            sessions = try await APIClient.shared.sessions()
            speakers = try await APIClient.shared.speakers()
        } catch {
            engineProblem = error.localizedDescription
            return
        }

        // Keep the current selection if it still exists; otherwise fall back to the newest.
        if let selected = selectedSessionID, sessions.contains(where: { $0.id == selected }) {
            await loadDetail()
        } else {
            selectedSessionID = sessions.first?.id
            await loadDetail()
        }
    }

    func refreshLiveStatus() async {
        if let status = try? await APIClient.shared.recordingStatus() {
            let finished = status.lastFinishedSession
            recording = status
            syncRecordingClock(with: status)

            // The engine collects these when the audio driver misbehaves; show them
            // before acknowledging, or they'd be cleared without ever being seen.
            if !status.warnings.isEmpty {
                sessionWarnings = status.warnings
                try? await APIClient.shared.clearRecordingWarnings()
            }

            // A failed recording used to leave no trace in the UI at all.
            if let message = status.error, !message.isEmpty {
                actionError = message
                recording = (try? await APIClient.shared.acknowledgeRecording()) ?? .idle
            } else if let finished {
                // Jump to the session that just finished processing.
                selectedSessionID = finished
                try? await APIClient.shared.acknowledgeRecording()
            }
        }
        if let status = try? await APIClient.shared.enrollmentStatus() {
            enrollment = status
        }
        if let status = try? await APIClient.shared.llmStatus() {
            llm = status
        }
    }

    /// True when a draft could not be written, so recording would waste the session.
    var recordingBlockedByLLM: Bool { llm.blockReason != nil }

    func loadDetail() async {
        guard let id = selectedSessionID else {
            detail = nil
            return
        }
        if let fetched = try? await APIClient.shared.sessionDetail(id: id) {
            detail = fetched
        }
    }

    // MARK: - Recording

    /// Anchors the local clock to the engine's elapsed time, re-syncing only on real
    /// drift so the display doesn't jitter every poll.
    private func syncRecordingClock(with status: RecordingStatus) {
        guard status.isRecording else {
            recordingStartedAt = nil
            return
        }
        let implied = Date().addingTimeInterval(-status.elapsedSeconds)
        if let current = recordingStartedAt, abs(current.timeIntervalSince(implied)) < 1.5 {
            return
        }
        recordingStartedAt = implied
    }

    func startRecording(title: String?) async {
        lastAttemptedTitle = title
        isStarting = true
        defer { isStarting = false }
        do {
            let status = try await APIClient.shared.startRecording(title: title)
            recording = status
            syncRecordingClock(with: status)
            await refresh()
        } catch {
            // A session left mid-flight by a crash blocks every future recording, and the
            // CLI used to be the only way out, so it is offered as a fix right here. But
            // only for that cause: this used to key off the 409 alone, and every other
            // refusal — a microphone already in use, an enrolment still running — was
            // presented as a stuck session too, with a "Clear It and Record" button that
            // cleared nothing, failed identically, and could be pressed forever.
            if case APIError.refused(_, let code, let message) = error {
                if code == "stuck_session" {
                    stuckSessionMessage = message
                } else {
                    actionError = message
                }
            } else {
                actionError = "Couldn't start recording. \(error.localizedDescription)"
            }
        }
    }

    /// Clears interrupted sessions, then retries the recording the user asked for.
    func clearStuckSessionsAndRetry() async {
        stuckSessionMessage = nil
        do {
            try await APIClient.shared.repairSessions()
        } catch {
            actionError = "Couldn't clear the stuck session. \(error.localizedDescription)"
            return
        }
        await refresh()
        await startRecording(title: lastAttemptedTitle)
    }

    /// Write up a recording made elsewhere — usually a voice memo off someone's phone.
    ///
    /// The engine routes this through the same processing phase a live recording uses,
    /// so from here on the progress line, the errors and the jump to the finished
    /// session are the ones that already exist.
    func importRecording(from url: URL, title: String? = nil) async {
        // A file chosen through the open panel is security-scoped; without this the
        // read fails for a sandboxed app with a permission error and no explanation.
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }

        isImporting = true
        defer { isImporting = false }
        do {
            recording = try await APIClient.shared.importRecording(from: url, title: title)
            await refresh()
        } catch {
            if case APIError.refused(_, _, let message) = error {
                actionError = message
            } else {
                actionError = "Couldn't import that recording. \(error.localizedDescription)"
            }
        }
    }

    func stopRecording() async {
        guard !isStopping else { return }
        isStopping = true
        // Registered before any early exit below, so a failure can't leave the button
        // wedged showing "Stopping…" forever.
        defer { isStopping = false }
        do {
            recording = try await APIClient.shared.stopRecording()
            recordingStartedAt = nil
        } catch {
            actionError = "Couldn't stop recording. \(error.localizedDescription)"
        }
    }

    /// Abandoning the enroll sheet mid-recording used to leave the microphone open and
    /// the engine stuck "enrolling", which permanently disabled the Record button.
    func cancelEnrollmentIfActive() async {
        guard enrollment.active else { return }
        enrollment = (try? await APIClient.shared.cancelEnrollment()) ?? .idle
    }

    // MARK: - Enrollment

    func startEnrollment(name: String, label: String = "default") async {
        do {
            enrollment = try await APIClient.shared.startEnrollment(name: name, label: label)
        } catch {
            actionError = "Couldn't start enrollment. \(error.localizedDescription)"
        }
    }

    func stopEnrollment() async {
        do {
            enrollment = try await APIClient.shared.stopEnrollment()
        } catch {
            actionError = "Couldn't finish enrollment. \(error.localizedDescription)"
        }
    }

    func dismissEnrollmentError() async {
        enrollment = (try? await APIClient.shared.acknowledgeEnrollment()) ?? .idle
        await refresh()
    }

    // MARK: - Attribution

    /// Assign a transcript line to someone. Correcting one line teaches the profile,
    /// so the rest of the session usually follows.
    func assign(segment: TranscriptSegment, to speaker: String?) async {
        do {
            let result = try await APIClient.shared.assignSpeaker(
                sessionID: segment.sessionId, segmentID: segment.id, speaker: speaker
            )
            attributionNote = result.detail
            await loadDetail()
            await refresh()
        } catch {
            actionError = "Couldn't reassign that line. \(error.localizedDescription)"
        }
    }

    // MARK: - Deletion

    /// Takes the session explicitly: SwiftUI clears `pendingDeletion` when the
    /// confirmation dialog dismisses, which happens *before* the button's action
    /// runs — reading it here would always find nil and silently delete nothing.
    func delete(_ session: SessionSummary) async {
        do {
            try await APIClient.shared.deleteSession(id: session.id)
        } catch {
            actionError = "Couldn't delete that session. \(error.localizedDescription)"
            return
        }
        if selectedSessionID == session.id { selectedSessionID = nil }
        await refresh()
    }
}
