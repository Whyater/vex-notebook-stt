import Foundation
import UniformTypeIdentifiers

struct SessionSummary: Codable, Identifiable, Hashable {
    let id: Int
    let startedAt: String
    let endedAt: String?
    let title: String?
    let status: String
    let sttModel: String?
    let structurerUsed: String?
    let notes: String?
    let segmentCount: Int

    enum CodingKeys: String, CodingKey {
        case id
        case startedAt = "started_at"
        case endedAt = "ended_at"
        case title
        case status
        case sttModel = "stt_model"
        case structurerUsed = "structurer_used"
        case notes
        case segmentCount = "segment_count"
    }

    var displayTitle: String {
        if let title, !title.isEmpty { return title }
        return "Untitled Session"
    }

    var startedDate: Date? { Timestamp.parse(startedAt) }
}

struct TranscriptSegment: Codable, Identifiable, Hashable {
    let id: Int
    let sessionId: Int
    let speakerId: Int?
    let speakerLabel: String?
    let startMs: Int
    let endMs: Int
    let text: String
    let confidence: Double?
    let sttConfidence: Double?
    /// True once a person assigned this line by hand; re-attribution leaves it alone.
    let manuallySet: Bool

    enum CodingKeys: String, CodingKey {
        case id
        case sessionId = "session_id"
        case speakerId = "speaker_id"
        case speakerLabel = "speaker_label"
        case startMs = "start_ms"
        case endMs = "end_ms"
        case text
        case confidence
        case sttConfidence = "stt_confidence"
        case manuallySet = "manually_set"
    }

    var isUnattributed: Bool {
        speakerLabel == nil || speakerLabel == "Unknown"
    }

    var speakerName: String {
        if let speakerLabel, !speakerLabel.isEmpty { return speakerLabel }
        if let speakerId { return "Speaker \(speakerId)" }
        return "Unknown"
    }

    var timecode: String {
        let totalSeconds = startMs / 1000
        return String(format: "%d:%02d", totalSeconds / 60, totalSeconds % 60)
    }
}

struct NotebookEntry: Codable, Hashable {
    let id: Int
    let sessionId: Int
    let generatedAt: String
    let source: String
    let attendees: String?
    let problemGoal: String?
    let designDecisions: String?
    let buildTestingSteps: String?
    let resultsObservations: String?
    let nextStepsActions: String?
    let rawJson: String?
    let edited: Bool

    enum CodingKeys: String, CodingKey {
        case id
        case sessionId = "session_id"
        case generatedAt = "generated_at"
        case source
        case attendees
        case problemGoal = "problem_goal"
        case designDecisions = "design_decisions"
        case buildTestingSteps = "build_testing_steps"
        case resultsObservations = "results_observations"
        case nextStepsActions = "next_steps_actions"
        case rawJson = "raw_json"
        case edited
    }

    struct Section: Identifiable {
        let id = UUID()
        let label: String
        let symbol: String
        let body: String?
    }

    var sections: [Section] {
        [
            .init(label: "Attendees", symbol: "person.2", body: attendees),
            .init(label: "Problem / Goal", symbol: "target", body: problemGoal),
            .init(label: "Design Decisions", symbol: "lightbulb", body: designDecisions),
            .init(label: "Build & Testing Steps", symbol: "wrench.and.screwdriver", body: buildTestingSteps),
            .init(label: "Results & Observations", symbol: "chart.line.uptrend.xyaxis", body: resultsObservations),
            .init(label: "Next Steps", symbol: "arrow.right.circle", body: nextStepsActions)
        ]
    }

    private var populatedSections: [Section] {
        sections.filter { $0.body?.isEmpty == false }
    }

    /// Plain-text rendering suitable for pasting straight into the engineering notebook.
    var plainText: String {
        populatedSections
            .map { "\($0.label)\n\($0.body ?? "")" }
            .joined(separator: "\n\n")
    }

    func markdown(title: String, date: String) -> String {
        var out = "# \(title)\n\n*\(date)*\n"
        for section in populatedSections {
            out += "\n## \(section.label)\n\n\(section.body ?? "")\n"
        }
        return out
    }
}

struct SessionDetail: Codable {
    let session: SessionCore
    let segments: [TranscriptSegment]
    let notebookEntry: NotebookEntry?
    let durationMs: Int?
    /// Set while the raw audio is still on disk, so a thin transcript can be re-run.
    let audioPath: String?

    enum CodingKeys: String, CodingKey {
        case session, segments
        case notebookEntry = "notebook_entry"
        case durationMs = "duration_ms"
        case audioPath = "audio_path"
    }
}

struct SessionCore: Codable, Hashable {
    let id: Int
    let startedAt: String
    let endedAt: String?
    let title: String?
    let status: String
    let sttModel: String?
    let structurerUsed: String?
    /// Advisory note recorded during processing, e.g. barely any speech was captured.
    let notes: String?

    enum CodingKeys: String, CodingKey {
        case id
        case startedAt = "started_at"
        case endedAt = "ended_at"
        case title
        case status
        case sttModel = "stt_model"
        case structurerUsed = "structurer_used"
        case notes
    }
}

struct SpeakerProfile: Codable, Identifiable, Hashable {
    let id: Int
    let name: String
    let enrolledAt: String
    let sampleCount: Int
    let active: Bool

    enum CodingKeys: String, CodingKey {
        case id, name, active
        case enrolledAt = "enrolled_at"
        case sampleCount = "sample_count"
    }
}

enum Timestamp {
    private static let withFraction: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    private static let withoutFraction: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    /// Python omits fractional seconds when microseconds happen to be zero,
    /// so a single strict formatter would intermittently fail to parse.
    static func parse(_ value: String?) -> Date? {
        guard let value else { return nil }
        return withFraction.date(from: value) ?? withoutFraction.date(from: value)
    }
}

extension Int {
    /// Renders a millisecond duration as "12m 05s".
    var durationLabel: String {
        let seconds = self / 1000
        if seconds < 60 { return "\(seconds)s" }
        return String(format: "%dm %02ds", seconds / 60, seconds % 60)
    }
}

extension Array where Element == TranscriptSegment {
    /// Speaker-tagged transcript for pasting into an appendix or sharing with the team.
    var plainText: String {
        map { "[\($0.timecode)] \($0.speakerName): \($0.text)" }.joined(separator: "\n")
    }
}

extension String {
    /// Filename-safe version of a session title.
    var slugified: String {
        let cleaned = components(separatedBy: CharacterSet.alphanumerics.inverted)
            .filter { !$0.isEmpty }
            .joined(separator: "-")
        return cleaned.isEmpty ? "session" : cleaned.lowercased()
    }
}

// MARK: - Live recording

/// One provisional line of the running transcript shown while recording.
///
/// Provisional is the operative word: this comes from a smaller model working a few
/// seconds at a time, it is never stored, and it is discarded the moment recording
/// stops. The transcript that gets kept is re-made from the whole recording afterwards.
struct LiveLine: Codable, Identifiable, Hashable {
    /// Monotonic and never reused, so the view can append only what it hasn't shown.
    let id: Int
    let speaker: String?
    let text: String
    let atSeconds: Double
    let confidence: Double?

    enum CodingKeys: String, CodingKey {
        case id = "seq"
        case speaker, text, confidence
        case atSeconds = "at_seconds"
    }

    /// The engine says "Unknown" when no enrolled voice matched well enough. It refuses
    /// to guess, and so does this.
    var isUnknown: Bool { speaker == "Unknown" }
}

struct LiveTranscript: Codable {
    let status: String
    let note: String
    let lines: [LiveLine]

    var isWarming: Bool { status == "warming" }
    var isUnavailable: Bool { status == "unavailable" }
    /// Recording with the preview switched off — distinct from "not recording", and
    /// distinct from "still loading". A UI that conflates them sits on a spinner for
    /// the whole session.
    var isOff: Bool { status == "off" }
}

struct RecordingStatus: Codable {
    let phase: String
    let sessionID: Int?
    let title: String?
    let elapsedSeconds: Double
    let detail: String
    let error: String?
    let lastFinishedSession: Int?
    let warnings: [String]
    /// Present only while the microphone is open.
    let liveTranscript: LiveTranscript?

    enum CodingKeys: String, CodingKey {
        case phase, title, detail, error, warnings
        case sessionID = "session_id"
        case elapsedSeconds = "elapsed_seconds"
        case lastFinishedSession = "last_finished_session"
        case liveTranscript = "live_transcript"
    }

    static let idle = RecordingStatus(
        phase: "idle", sessionID: nil, title: nil, elapsedSeconds: 0,
        detail: "", error: nil, lastFinishedSession: nil, warnings: [], liveTranscript: nil
    )

    var isRecording: Bool { phase == "recording" }
    var isProcessing: Bool { phase == "processing" }
    var isBusy: Bool { isRecording || isProcessing }

    /// Elapsed time as "1:04", the format people expect on a recorder.
    var clock: String {
        let total = Int(elapsedSeconds)
        return String(format: "%d:%02d", total / 60, total % 60)
    }
}

/// A named recording condition for someone's voice. Illness and whispering shift a
/// voice far enough that one averaged profile stops matching, so each gets its own.
struct VoiceCondition: Identifiable, Hashable {
    let id: String
    let title: String
    let blurb: String

    static let all: [VoiceCondition] = [
        .init(id: "default", title: "Normal", blurb: "How they usually sound in the shop."),
        .init(id: "sick", title: "Unwell", blurb: "Cold, sore throat, congested."),
        .init(id: "whisper", title: "Quiet / whispering", blurb: "Talking low across a noisy bay."),
        .init(id: "loud", title: "Raised voice", blurb: "Calling out over machinery or a match."),
        .init(id: "headset", title: "Different mic", blurb: "Headset or a second microphone.")
    ]
}

/// Whether a language model is actually loaded and able to write a draft.
///
/// "The server answered" is not the same thing: LM Studio lists every downloaded model
/// on its OpenAI-compatible endpoint whether or not any of them is resident, so the
/// engine inspects the load state through LM Studio's own API instead.
struct LLMStatus: Codable {
    let ready: Bool
    let model: String?
    /// loaded | loading | no_model | no_server | unknown
    let state: String
    let detail: String
    let requiredToRecord: Bool

    enum CodingKeys: String, CodingKey {
        case ready, model, state, detail
        case requiredToRecord = "required_to_record"
    }

    static let unknown = LLMStatus(
        ready: true, model: nil, state: "unknown", detail: "", requiredToRecord: false
    )

    var isLoading: Bool { state == "loading" }

    /// Why the Record button is unavailable, phrased for a tooltip.
    var blockReason: String? {
        guard requiredToRecord, !ready else { return nil }
        switch state {
        case "loading": return "The language model is still loading…"
        case "no_model": return "Load a chat model in LM Studio before recording"
        default: return "Start LM Studio and load a chat model before recording"
        }
    }
}

struct EnrollmentStatus: Codable {
    let active: Bool
    let processing: Bool
    let name: String?
    let label: String?
    let elapsedSeconds: Double
    let detail: String
    let error: String?

    enum CodingKeys: String, CodingKey {
        case active, processing, name, label, detail, error
        case elapsedSeconds = "elapsed_seconds"
    }

    static let idle = EnrollmentStatus(
        active: false, processing: false, name: nil, label: nil,
        elapsedSeconds: 0, detail: "", error: nil
    )

    var clock: String {
        let total = Int(elapsedSeconds)
        return String(format: "%d:%02d", total / 60, total % 60)
    }
}

/// What the import panel will let someone choose.
///
/// Voice memos are the point of this: an iPhone writes .m4a, and so does Samsung's
/// Voice Recorder. Older Android handsets write .3ga or .amr, which is why `audio` is
/// listed too — it catches anything conforming that isn't named individually. The
/// engine decides in the end; this only shapes the file panel.
enum AudioImport {
    static let types: [UTType] = [
        .audio, .mpeg4Audio, .mp3, .wav, .aiff,
        UTType(filenameExtension: "m4a") ?? .mpeg4Audio,
        UTType(filenameExtension: "3ga") ?? .audio,
        UTType(filenameExtension: "amr") ?? .audio,
        UTType(filenameExtension: "ogg") ?? .audio,
        UTType(filenameExtension: "opus") ?? .audio,
        UTType(filenameExtension: "caf") ?? .audio,
        UTType(filenameExtension: "flac") ?? .audio,
    ]
}
