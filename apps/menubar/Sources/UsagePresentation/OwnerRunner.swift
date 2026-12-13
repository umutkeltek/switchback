import Foundation
import Darwin

public enum RefreshRequest: Sendable {
    case saved, scheduled, forced
    public var timeout: TimeInterval {
        switch self {
        case .saved: 30
        case .scheduled, .forced: 600
        }
    }
    /// What to read after this request fails: the cheap saved read, so the panel holds the latest saved data.
    public var afterFailure: RefreshRequest? {
        switch self {
        case .saved: nil
        case .scheduled, .forced: .saved
        }
    }
    @MainActor public func collect(read: (RefreshRequest) async throws -> String?,
                                   wait: (Int) async throws -> Void = { try await Task.sleep(for: .seconds($0)) }) async throws {
        let state = try await read(self)
        guard self != .saved, state == "in_progress" else { return }
        var waited = 0, delay = 2
        while waited < Int(timeout) {
            try await wait(delay)
            waited += delay
            try Task.checkCancellation()
            if try await read(.scheduled) != "in_progress" { return }
            delay = min(delay * 2, 30)
        }
        throw OwnerError.timedOut
    }
    public var arguments: [String] {
        switch self {
        case .saved: ["limits", "--json"]
        case .scheduled: ["limits", "--refresh-if-due", "--json"]
        case .forced: ["limits", "--refresh", "--json"]
        }
    }
}
public enum OwnerError: Error, Sendable, Equatable {
    case missingExecutable, launchFailed, timedOut, cancelled, outputTooLarge, failed
    public var message: String {
        switch self {
        case .missingExecutable: "Switchback command unavailable"
        case .launchFailed: "Could not start Switchback"
        case .timedOut: "Switchback refresh timed out"
        case .cancelled: "Refresh cancelled"
        case .outputTooLarge: "Switchback usage response is too large"
        case .failed: "Switchback could not read account usage"
        }
    }
}
public enum OwnerRunner {
    public static func executable() -> URL? {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let paths = [home + "/.local/bin/sb", home + "/.switchback/bin/sb",
                     "/opt/homebrew/bin/sb", "/usr/local/bin/sb"]
        return paths.first { FileManager.default.isExecutableFile(atPath: $0) }.map { URL(fileURLWithPath: $0) }
    }
    // The app sends fixed owner arguments only. It never invokes a shell or touches credentials.
    @concurrent public static func run(_ request: RefreshRequest, executable: URL,
                                      timeout: TimeInterval? = nil, maximumBytes: Int = 1_048_576) async throws -> Data {
        guard !Task.isCancelled else { throw OwnerError.cancelled }
        let process = Process()
        let pipe = Pipe()
        process.executableURL = executable
        process.arguments = request.arguments
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        var environment = ProcessInfo.processInfo.environment
        environment["PATH"] = [home + "/.local/bin", home + "/.switchback/bin", "/opt/homebrew/bin",
                               "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"].joined(separator: ":")
        process.environment = environment
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = pipe
        process.standardError = FileHandle.nullDevice
        do { try process.run() } catch { throw OwnerError.launchFailed }
        pipe.fileHandleForWriting.closeFile()
        let descriptor = pipe.fileHandleForReading.fileDescriptor
        _ = fcntl(descriptor, F_SETFL, O_NONBLOCK)
        defer { pipe.fileHandleForReading.closeFile() }
        let deadline = ProcessInfo.processInfo.systemUptime + max(0.01, timeout ?? request.timeout)
        var output = Data()
        var buffer = [UInt8](repeating: 0, count: 8192)
        func stopOwnProcess() {
            if process.isRunning { process.terminate() }
            let grace = Date().addingTimeInterval(0.3)
            while process.isRunning && Date() < grace { usleep(10_000) }
            if process.isRunning { _ = kill(process.processIdentifier, SIGKILL) }
            process.waitUntilExit()
        }
        while true {
            if Task.isCancelled { stopOwnProcess(); throw OwnerError.cancelled }
            if ProcessInfo.processInfo.systemUptime >= deadline { stopOwnProcess(); throw OwnerError.timedOut }
            let count = read(descriptor, &buffer, buffer.count)
            if count > 0 {
                guard output.count + count <= maximumBytes else {
                    stopOwnProcess(); throw OwnerError.outputTooLarge
                }
                output.append(contentsOf: buffer.prefix(count))
            } else if count == 0 {
                if !process.isRunning { break }
                usleep(10_000)
            } else if errno == EAGAIN || errno == EWOULDBLOCK {
                usleep(10_000)
            } else {
                stopOwnProcess(); throw OwnerError.failed
            }
        }
        process.waitUntilExit()
        guard process.terminationStatus == 0 else { throw OwnerError.failed }
        return output
    }
}

/// The one running refresh. A timer tick or a panel opening while it runs starts nothing and never replaces
/// the handle, so quitting cancels, and can wait for, the refresh that is really running.
@MainActor public final class RefreshSlot {
    public private(set) var task: Task<Void, Never>?
    public init() {}
    public var busy: Bool { task != nil }
    /// Runs `work` unless a refresh is running; returns false when one is. `done` runs when the work ends.
    @discardableResult
    public func start(_ work: @escaping @MainActor () async -> Void, done: @escaping @MainActor () -> Void = {}) -> Bool {
        guard task == nil else { return false }
        task = Task { @MainActor [weak self] in
            await work()
            self?.task = nil
            done()
        }
        return true
    }
    /// Runs `steps` in order unless a refresh is running, and calls `afterEach` as each step ends, so what a
    /// step read is drawn at once: at launch the fast saved read shows before the slow scheduled refresh ends.
    /// `done` runs when every step has ended or the refresh was cancelled.
    @discardableResult
    public func start<Step: Sendable>(_ steps: [Step], run: @escaping @MainActor (Step) async -> Void,
                                      afterEach: @escaping @MainActor () -> Void,
                                      done: @escaping @MainActor () -> Void = {}) -> Bool {
        start({
            for step in steps {
                guard !Task.isCancelled else { break }
                await run(step)
                afterEach()
            }
        }, done: done)
    }
}
