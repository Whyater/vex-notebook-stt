import Foundation

/// Starts and supervises the local Python engine so the app is self-contained —
/// the user never has to run anything in a terminal.
///
/// The engine's lifetime is tied to the app from both ends: we terminate it on quit,
/// and we pass our process id so it exits on its own if the app dies without getting
/// the chance (force quit, crash, power loss). macOS does not kill child processes
/// when a parent exits, so without both halves an engine could outlive every app run
/// and sit on the port and the microphone indefinitely.
@MainActor
final class EngineLauncher {
    static let shared = EngineLauncher()

    private var process: Process?
    private(set) var launchFailure: String?
    private(set) var didLaunchEngine = false

    /// Where engine output goes, so a failed launch can say why instead of vanishing.
    static var logURL: URL {
        let dir = FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Logs/VEXNotebook", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent("engine.log")
    }

    /// The venv's Python interpreter. Baked in at bundle time (see bundle.sh), with a
    /// fallback search so a moved project still works.
    ///
    /// We deliberately run `python -m vex_notebook_stt` rather than the generated
    /// `vex-notebook` console script: this project's path contains spaces, so pip writes
    /// that script as a /bin/sh polyglot that re-execs Python, and that extra sh hop
    /// hangs when spawned by the app (it never binds the port, and the log stays empty).
    /// It must be the venv's interpreter, not the framework binary it symlinks to —
    /// the venv path is what makes site-packages resolvable.
    private var pythonURL: URL? {
        if let stored = UserDefaults.standard.string(forKey: "EnginePythonPath"),
           FileManager.default.isExecutableFile(atPath: stored) {
            return URL(fileURLWithPath: stored)
        }
        if let bundled = Bundle.main.object(forInfoDictionaryKey: "VEXPythonPath") as? String,
           FileManager.default.isExecutableFile(atPath: bundled) {
            return URL(fileURLWithPath: bundled)
        }
        // Only ever fall back to unprotected locations. A venv under ~/Desktop,
        // ~/Documents or ~/Downloads is unreadable to this app when it's launched
        // from Finder, and the child would hang on its first file import.
        let home = FileManager.default.homeDirectoryForCurrentUser
        let runtime = home.appendingPathComponent("Library/Application Support/VEXNotebook/engine/bin")
        for name in ["python3.11", "python3", "python"] {
            let url = runtime.appendingPathComponent(name)
            if FileManager.default.isExecutableFile(atPath: url.path) { return url }
        }
        return nil
    }

    /// The project directory the engine should run from, so `-m vex_notebook_stt`
    /// resolves even if the package was never pip-installed into the venv.
    private var projectDirectory: URL? {
        pythonURL?.deletingLastPathComponent()  // .venv/bin
            .deletingLastPathComponent()        // .venv
            .deletingLastPathComponent()        // project root
    }

    /// True once the engine answers on its port, launching it first if needed.
    /// Safe to call repeatedly; it reuses an engine that is already healthy.
    func ensureRunning() async -> Bool {
        if await APIClient.shared.health() != nil {
            launchFailure = nil
            return true
        }

        // Already spawned and still alive — it just hasn't finished booting.
        if let process, process.isRunning {
            return await waitForHealth()
        }

        guard let pythonURL else {
            launchFailure = """
            The transcription engine isn't installed yet.

            Run this once from the project folder:
                ./scripts/install_engine.sh
            """
            return false
        }

        let log = Self.logURL
        FileManager.default.createFile(atPath: log.path, contents: nil)
        let handle = try? FileHandle(forWritingTo: log)

        let task = Process()
        task.executableURL = pythonURL
        task.arguments = [
            "-m", "vex_notebook_stt", "serve",
            "--parent-pid", String(ProcessInfo.processInfo.processIdentifier)
        ]
        if let projectDirectory { task.currentDirectoryURL = projectDirectory }
        task.standardInput = FileHandle.nullDevice
        // A Finder-launched app inherits a minimal environment from LaunchServices;
        // handing that straight to Python leaves it stalled in dyld before it ever
        // reaches our code. Give the child a complete, explicit environment instead.
        var env = ProcessInfo.processInfo.environment
        env["HOME"] = FileManager.default.homeDirectoryForCurrentUser.path
        env["PATH"] = env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"
        env["TMPDIR"] = env["TMPDIR"] ?? NSTemporaryDirectory()
        env["LANG"] = env["LANG"] ?? "en_US.UTF-8"
        env["PYTHONUNBUFFERED"] = "1"   // otherwise the log stays empty and useless
        env["PYTHONHOME"] = nil          // must not leak in; it breaks venv resolution
        // LaunchServices hands a Finder-launched app these, and Process passes them to
        // children. python.org's interpreter re-execs into Python.app (a GUI bundle),
        // which then tries to register under *our* identity and stalls in AppKit before
        // reaching any Python code. Clearing them keeps the engine headless.
        for inherited in ["__CFBundleIdentifier", "XPC_SERVICE_NAME", "CFFIXED_USER_HOME",
                          "__CF_USER_TEXT_ENCODING", "SECURITYSESSIONID"] {
            env[inherited] = nil
        }
        // Diagnostic escape hatch for a failing launch:
        //   defaults write com.vexnotebook.stt EngineVerboseLogging -bool true
        // Writes Python's import trace to ~/Library/Logs/VEXNotebook/engine.log.
        if UserDefaults.standard.bool(forKey: "EngineVerboseLogging") {
            env["PYTHONVERBOSE"] = "1"
            env["PYTHONFAULTHANDLER"] = "1"
        }
        task.environment = env
        if let handle {
            task.standardOutput = handle
            task.standardError = handle
        }
        do {
            try task.run()
            process = task
            didLaunchEngine = true
        } catch {
            launchFailure = "Couldn't start the engine: \(error.localizedDescription)"
            return false
        }

        // A cold start after a reboot is much slower than a warm one (page cache,
        // Gatekeeper checks), so be patient here rather than declaring failure early.
        if await waitForHealth(timeout: 60) { return true }

        if let process, !process.isRunning {
            launchFailure = "The engine exited immediately.\n\n\(recentLog())"
        } else {
            launchFailure = "The engine started but never became ready.\n\n\(recentLog())"
        }
        return false
    }

    private func waitForHealth(timeout: TimeInterval = 60) async -> Bool {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if await APIClient.shared.health() != nil {
                launchFailure = nil
                return true
            }
            if let process, !process.isRunning { return false }
            try? await Task.sleep(for: .milliseconds(400))
        }
        return false
    }

    /// The tail of the engine log, for showing the user why a launch failed.
    private func recentLog() -> String {
        guard let text = try? String(contentsOf: Self.logURL, encoding: .utf8) else {
            return "No engine log was written."
        }
        let lines = text.split(separator: "\n").suffix(6)
        return lines.isEmpty ? "The engine log is empty." : lines.joined(separator: "\n")
    }

    /// Only stops an engine this app started — never one the user is running themselves.
    func stopIfOwned() {
        guard let process, process.isRunning else { return }
        process.terminate()
        // Give it a moment to release the port and the microphone cleanly.
        let deadline = Date().addingTimeInterval(3)
        while process.isRunning && Date() < deadline {
            usleep(100_000)
        }
        if process.isRunning { kill(process.processIdentifier, SIGKILL) }
        self.process = nil
    }
}
