import Foundation

enum APIError: LocalizedError {
    case engineUnreachable
    case badResponse(Int)
    /// The engine refused, and said why. `code` is machine-readable (see live.py); it is
    /// what lets the UI tell a stuck session — which clearing actually fixes — from a
    /// microphone that won't open, which it does not.
    case refused(status: Int, code: String?, message: String)

    var errorDescription: String? {
        switch self {
        case .engineUnreachable:
            return "Can't reach the transcription engine."
        case .badResponse(let code):
            return "The engine returned an unexpected response (\(code))."
        case .refused(_, _, let message):
            return message
        }
    }

    var recoveryHint: String {
        switch self {
        case .engineUnreachable:
            return "Start it from Terminal with:  vex-notebook serve"
        case .badResponse:
            return "Check the engine's Terminal output for details."
        case .refused:
            return ""
        }
    }
}

/// The body FastAPI sends with a refusal.
private struct ErrorBody: Decodable {
    let detail: String?
    let code: String?
}

actor APIClient {
    static let shared = APIClient()

    private let base = URL(string: "http://127.0.0.1:8756")!
    private let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 10
        return URLSession(configuration: config)
    }()

    private func get<T: Decodable>(_ path: String) async throws -> T {
        try await request(path, method: "GET")
    }

    private func request<T: Decodable>(
        _ path: String,
        method: String,
        body: [String: Any?]? = nil,
        timeout: TimeInterval = 10
    ) async throws -> T {
        var req = URLRequest(url: base.appendingPathComponent(path))
        req.httpMethod = method
        req.timeoutInterval = timeout
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(
                withJSONObject: body.mapValues { $0 ?? NSNull() }
            )
        }
        do {
            let (data, response) = try await session.data(for: req)
            guard let http = response as? HTTPURLResponse else { throw APIError.engineUnreachable }
            guard (200..<300).contains(http.statusCode) else {
                // Keep the body. Throwing away the engine's explanation is what left the
                // app guessing at why a recording wouldn't start, and guessing wrong.
                if let body = try? JSONDecoder().decode(ErrorBody.self, from: data),
                   let detail = body.detail {
                    throw APIError.refused(status: http.statusCode, code: body.code, message: detail)
                }
                throw APIError.badResponse(http.statusCode)
            }
            return try JSONDecoder().decode(T.self, from: data)
        } catch let error as APIError {
            throw error
        } catch is DecodingError {
            throw APIError.badResponse(200)
        } catch {
            throw APIError.engineUnreachable
        }
    }

    struct Health: Decodable {
        let status: String
        let dbPath: String?
        let detail: String?
        /// The process this engine is tied to, or nil if it was started by hand.
        let parentPID: Int32?

        enum CodingKeys: String, CodingKey {
            case status, detail
            case dbPath = "db_path"
            case parentPID = "parent_pid"
        }

        var isHealthy: Bool { status == "ok" }

        /// An engine supervised by a process that no longer exists is seconds away from
        /// exiting on its own. Adopting it means losing the engine moments later.
        var isAbandoned: Bool {
            guard let parentPID, parentPID != ProcessInfo.processInfo.processIdentifier else {
                return false
            }
            return kill(parentPID, 0) != 0 && errno == ESRCH
        }
    }

    /// Returns nil when the engine itself is unreachable, otherwise its self-report
    /// (which may still describe an unusable database).
    func health() async -> Health? {
        try? await get("health")
    }

    func sessions() async throws -> [SessionSummary] {
        try await get("sessions")
    }

    func llmStatus() async throws -> LLMStatus {
        try await get("llm/status")
    }

    /// Hand an existing recording to the engine to be written up.
    ///
    /// Uploaded from a file URL rather than read into memory: a two-hour voice memo is
    /// hundreds of megabytes, and there is no reason for the app to hold that. The body
    /// is the raw file, which is also what keeps the engine free of a multipart
    /// dependency it would otherwise need installed to work offline.
    func importRecording(from url: URL, title: String?) async throws -> RecordingStatus {
        var components = URLComponents(
            url: base.appendingPathComponent("sessions/import"), resolvingAgainstBaseURL: false
        )!
        var query = [URLQueryItem(name: "filename", value: url.lastPathComponent)]
        if let title, !title.isEmpty { query.append(URLQueryItem(name: "title", value: title)) }
        components.queryItems = query

        var req = URLRequest(url: components.url!)
        req.httpMethod = "POST"
        req.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        // No timeout: transcoding is the engine's problem, but the upload itself can
        // take a while for a long recording over a slow disk.
        req.timeoutInterval = 3600

        let (data, response) = try await session.upload(for: req, fromFile: url)
        guard let http = response as? HTTPURLResponse else { throw APIError.engineUnreachable }
        guard (200..<300).contains(http.statusCode) else {
            if let body = try? JSONDecoder().decode(ErrorBody.self, from: data),
               let detail = body.detail {
                throw APIError.refused(status: http.statusCode, code: body.code, message: detail)
            }
            throw APIError.badResponse(http.statusCode)
        }
        return try JSONDecoder().decode(RecordingStatus.self, from: data)
    }

    func sessionDetail(id: Int) async throws -> SessionDetail {
        try await get("sessions/\(id)")
    }

    func speakers() async throws -> [SpeakerProfile] {
        try await get("speakers")
    }

    @discardableResult
    func repairSessions() async throws -> [Int] {
        struct Repaired: Decodable { let cleared: [Int] }
        let result: Repaired = try await request("sessions/repair", method: "POST")
        return result.cleared
    }

    func deleteSession(id: Int) async throws {
        struct Deleted: Decodable { let deleted: Int }
        let _: Deleted = try await request("sessions/\(id)", method: "DELETE")
    }

    // ---- live recording ----

    func recordingStatus() async throws -> RecordingStatus {
        try await get("recording/status")
    }

    @discardableResult
    func startRecording(title: String?) async throws -> RecordingStatus {
        try await request("recording/start", method: "POST", body: ["title": title], timeout: 45)
    }

    @discardableResult
    func stopRecording() async throws -> RecordingStatus {
        try await request("recording/stop", method: "POST", timeout: 45)
    }

    @discardableResult
    func acknowledgeRecording() async throws -> RecordingStatus {
        try await request("recording/acknowledge", method: "POST")
    }

    @discardableResult
    func clearRecordingWarnings() async throws -> RecordingStatus {
        try await request("recording/clear-warnings", method: "POST")
    }

    struct Correction: Decodable {
        let speaker: String?
        let learned: Bool
        let alsoAttributed: Int
        let detail: String

        enum CodingKeys: String, CodingKey {
            case speaker, learned, detail
            case alsoAttributed = "also_attributed"
        }
    }

    /// Attribute one transcript line by hand. The engine learns the voice from that
    /// line's audio and re-checks the rest of the session against it.
    func assignSpeaker(sessionID: Int, segmentID: Int, speaker: String?) async throws -> Correction {
        try await request(
            "sessions/\(sessionID)/segments/\(segmentID)", method: "PATCH",
            body: ["speaker": speaker, "learn": true, "spread": true], timeout: 120
        )
    }

    // ---- voice enrollment ----

    func enrollmentStatus() async throws -> EnrollmentStatus {
        try await get("enrollment/status")
    }

    @discardableResult
    func startEnrollment(name: String, label: String) async throws -> EnrollmentStatus {
        try await request(
            "enrollment/start", method: "POST",
            body: ["name": name, "label": label], timeout: 45
        )
    }

    @discardableResult
    func stopEnrollment() async throws -> EnrollmentStatus {
        try await request("enrollment/stop", method: "POST", timeout: 45)
    }

    @discardableResult
    func acknowledgeEnrollment() async throws -> EnrollmentStatus {
        try await request("enrollment/acknowledge", method: "POST")
    }

    @discardableResult
    func cancelEnrollment() async throws -> EnrollmentStatus {
        try await request("enrollment/cancel", method: "POST")
    }
}
