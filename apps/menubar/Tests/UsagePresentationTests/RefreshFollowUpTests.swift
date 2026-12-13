import Foundation
import Testing
@testable import UsagePresentation

@MainActor @Test func coalescedRefreshShowsProgressAndDoesNotForceTwice() async throws {
    var reads: [RefreshRequest] = []
    var waits: [Int] = []
    try await RefreshRequest.forced.collect(read: { request in
        reads.append(request)
        return reads.count < 3 ? "in_progress" : "not_due"
    }, wait: { waits.append($0) })
    #expect(reads == [.forced, .scheduled, .scheduled])
    #expect(waits == [2, 4])
}

@MainActor @Test func completedAndSavedReadsDoNotPoll() async throws {
    var reads: [RefreshRequest] = []
    for request in [RefreshRequest.saved, .scheduled, .forced] {
        try await request.collect(read: {
            reads.append($0)
            return $0 == .saved ? nil : "completed"
        }, wait: { _ in Issue.record("Unexpected retry") })
    }
    #expect(reads == [.saved, .scheduled, .forced])
}

@MainActor @Test func coalescedRefreshIsBoundedAndCancellable() async throws {
    var delays: [Int] = []
    do {
        try await RefreshRequest.scheduled.collect(read: { _ in "in_progress" }, wait: { delays.append($0) })
        Issue.record("A pending batch cannot report success")
    } catch OwnerError.timedOut {}
    #expect(delays.reduce(0, +) == 600)
    #expect(delays.prefix(6) == [2, 4, 8, 16, 30, 30])
    var calls = 0
    do {
        try await RefreshRequest.forced.collect(read: { _ in
            calls += 1
            return "in_progress"
        }, wait: { _ in throw CancellationError() })
        Issue.record("Cancellation was swallowed")
    } catch is CancellationError {}
    #expect(calls == 1)
}

@MainActor @Test func aSlowBorrowedBatchStillEndsWithItsReadings() async throws {
    var elapsed = 0
    try await RefreshRequest.forced.collect(read: { _ in elapsed >= 200 ? "completed" : "in_progress" },
                                            wait: { elapsed += $0 })
    #expect(elapsed >= 200 && elapsed < 240)
}
