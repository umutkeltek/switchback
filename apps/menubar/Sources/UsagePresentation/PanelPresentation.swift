import Foundation

public enum ReadingState: String, Codable, Sendable {
    case measured, estimated, unavailable
    var spoken: String {
        switch self {
        case .measured: "Current reading"
        case .estimated: "Estimated reading"
        case .unavailable: "Reading unavailable"
        }
    }
}
public struct QuotaRow: Codable, Sendable {
    public let id: String
    public let title: String
    public let qualifier: String?
    public let state: ReadingState
    public let isEstimate: Bool
    public let valueText: String
    public let remainingFraction: Double?
    public let resetText: String
    public let sampleText: String
    public let lastReading: String?
    public let lane: QuotaLane
    /// Short time to a future reset, for example "4h 20m"; nil when unknown or passed.
    public let resetIn: String?
    /// False for tool and other non-generation scopes.
    public let generation: Bool
    /// What was left at the last reading when it no longer counts (for example too old); nil otherwise.
    /// Shown muted, never used as room.
    public var lastFraction: Double? = nil
    public var restarted = false
    public var accessibilityText: String {
        [title, qualifier, state.spoken,
         state == .unavailable ? lastReading ?? "Usage unknown" : valueText + " remaining",
         resetText, sampleText].compactMap { $0 }.joined(separator: ", ")
    }
}
public struct BalanceRow: Codable, Sendable {
    public let id: String
    public let title: String
    public let state: ReadingState
    public let isEstimate: Bool
    public let valueText: String
    public let sampleText: String
    /// The finite amount and its currency code; nil currency when the reading sent none.
    public let amount: Double
    public let currency: String?
    public var accessibilityText: String {
        [title, valueText, state == .unavailable ? isEstimate ? "Last estimate" : "Last reading" : state.spoken,
         sampleText].joined(separator: ", ")
    }
}
public struct AccountPanel: Codable, Sendable {
    public let key: String
    public let label: String
    /// Name for narrow columns; `label` and `slot` keep the full identity.
    public let shortName: String
    public let email: String?
    public let slot: String
    public let pinned: Bool
    public let summary: String
    public let notice: String?
    public let sampleText: String
    /// Compact age of the account's reading, for example "12m", once it is at least 5 minutes old.
    public let ageText: String?
    public let primary: [QuotaRow]
    public let extras: [QuotaRow]
    public let balances: [BalanceRow]
    public let details: [String]
    public let glance: AccountGlance
    /// The last direct check failed, but the account's windows are still fresh and shown.
    public var directCheckFailed = false
    /// Seconds since the account's reading; nil when the sample time is unknown.
    public var ageSeconds: Double? = nil
    /// The provider row this account belongs to, for example "claude".
    public var provider: String = ""
}
public struct ProviderPanel: Codable, Sendable {
    public let key: String
    public let title: String
    public let emptyMessage: String?
    public let accounts: [AccountPanel]
    public let advice: SeatAdvice?
    /// The provider's cost total across all accounts; nil when the snapshot has none to trust.
    public let costTotal: CostTotal?
    public init(key: String, title: String, emptyMessage: String?, accounts: [AccountPanel], advice: SeatAdvice? = nil,
                costTotal: CostTotal? = nil) {
        self.key = key; self.title = title; self.emptyMessage = emptyMessage; self.accounts = accounts
        self.advice = advice; self.costTotal = costTotal
    }
}
public struct PanelPresentation: Codable, Sendable {
    public let status: String
    public let accountCount: Int
    public let pinnedCount: Int
    public let providers: [ProviderPanel]
    /// Seconds since the newest account reading in the snapshot; nil when none has a sample time.
    public var readingsAgeSeconds: Double? = nil
    public init(status: String = "Reading account limits…", accountCount: Int = 0,
                pinnedCount: Int = 0, providers: [ProviderPanel] = []) {
        self.status = status; self.accountCount = accountCount
        self.pinnedCount = pinnedCount; self.providers = providers
    }
}
extension Presenter {
    /// The footer line. While a refresh runs it keeps saying how old the shown data is:
    /// "Checked 5m ago · refreshing". `checked` is nil before the first reading.
    public static func footerStatus(checked: String?, busy: Bool) -> String {
        guard let checked else { return busy ? "Refreshing…" : "Waiting for a reading" }
        return busy ? checked + " · refreshing" : checked
    }
    /// Age past which the footer says the readings are old: the 15-minute trust window of `UsageTime.fresh`.
    public static let readingsOldAfter: TimeInterval = 900
    /// The footer when no refresh failed. A check that ran is not a reading that arrived: once the newest
    /// reading is past the trust window it says "Readings 25m old" (with "· refreshing" while busy) and
    /// `old` asks for the orange dot, instead of "Checked just now".
    public static func footer(checked: String?, readingsAgeSeconds: Double?, busy: Bool) -> (text: String, old: Bool) {
        if let age = readingsAgeSeconds, age > readingsOldAfter {
            return ("Readings " + duration(age) + " old" + (busy ? " · refreshing" : ""), true)
        }
        return (footerStatus(checked: checked, busy: busy), false)
    }
    /// The footer after a failed refresh. The numbers above stay: each window is judged by its own sample time.
    /// "Couldn’t update · showing readings from 3m ago".
    public static func failureFooter(readingsAgeSeconds: Double?, hasReadings: Bool, busy: Bool = false) -> String {
        guard hasReadings else { return busy ? "Couldn’t load readings · refreshing" : "Couldn’t load readings" }
        let age = readingsAgeSeconds.map { $0 < 60 ? "showing the latest readings" : "showing readings from " + duration($0) + " ago" }
        return "Couldn’t update · " + (age ?? "showing saved readings") + (busy ? " · refreshing" : "")
    }
    /// A failed client refresh hides nothing: every window is judged by its own sample time, and the
    /// snapshot only by when it was written. `failure` is kept for the footer.
    static func snapshotIsFresh(_ snapshot: UsageSnapshot, failure: String?, now: Date) -> Bool {
        UsageTime.fresh(snapshot.generatedAt, now: now)
    }
    static func isGeneration(_ window: UsageWindow) -> Bool {
        let scope = window.scope?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return scope == nil || scope == "" || scope == "generation"
    }
    static func windowTitle(_ window: UsageWindow) -> String {
        switch window.name {
        case "five_hour": return "5-hour window"
        case "seven_day": return "Weekly"
        case "primary", "secondary", "tertiary":
            if window.windowMinutes == 300 { return "5-hour window" }
            if window.windowMinutes == 10080 { return "Weekly" }
            if window.windowMinutes == 43200 { return "Monthly" }
            return window.name.capitalized
        case let name where name.hasPrefix("seven_day_") && !(window.model ?? "").isEmpty:
            // A model's own weekly limit; the model name is the row's qualifier.
            return "Weekly"
        default:
            return clean(window.name.replacingOccurrences(of: "_", with: " ").replacingOccurrences(of: "-", with: " ")).capitalized
        }
    }
    /// Age at which a reading shows its age in the compact row; it stays trusted for 15 minutes.
    public static let ageShownAfter: TimeInterval = 300
    /// "12m" or "2h 5m" once a sample is `ageShownAfter` old; nil when newer or the time is unknown.
    public static func compactAge(_ value: String?, now: Date) -> String? {
        guard let date = UsageTime.parse(value) else { return nil }
        let seconds = now.timeIntervalSince(date)
        return seconds >= ageShownAfter ? duration(seconds) : nil
    }
    /// "At limit", or "Fable at limit" when only a model's own limit is used up.
    static func limitNotice(_ account: UsageAccount, snapshotFresh: Bool, now: Date) -> String {
        let out = account.windows.filter { window in
            guard isGeneration(window), valid(window, account: account, snapshotFresh: snapshotFresh, now: now),
                  let left = window.remainingPercent ?? window.usedPercent.map({ 100 - $0 }) else { return false }
            return percent(left) == "0%"
        }
        let models = Set(out.map { clean($0.model ?? "").trimmingCharacters(in: .whitespacesAndNewlines) })
        guard models.count == 1, let model = models.first, !model.isEmpty else { return "At limit" }
        return model + " at limit"
    }
    /// A model's own limit (for example Fable) is used up while the account-wide pin still has room.
    static func modelLimitUsedUp(_ account: UsageAccount, snapshotFresh: Bool, now: Date) -> Bool {
        account.windows.contains { window in
            guard isGeneration(window), !(window.model ?? "").isEmpty,
                  valid(window, account: account, snapshotFresh: snapshotFresh, now: now),
                  let left = window.remainingPercent ?? window.usedPercent.map({ 100 - $0 }) else { return false }
            return percent(left) == "0%"
        }
    }
    static func accountLabel(_ account: UsageAccount) -> String {
        let label = clean(account.label ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if !label.isEmpty && label != account.slot { return label }
        if account.slot.hasPrefix("seat"), Int(account.slot.dropFirst(4)) != nil {
            return "Seat " + account.slot.dropFirst(4)
        }
        return clean(account.slot.replacingOccurrences(of: "_", with: " ")).capitalized
    }
    public static func panel(_ snapshot: UsageSnapshot, now: Date = Date(), pins: Set<String>? = nil,
                             refreshing: Bool = false, failure: String? = nil) -> PanelPresentation {
        let menu = make(snapshot, now: now, pins: pins, refreshing: refreshing, failure: failure)
        let fresh = snapshotIsFresh(snapshot, failure: failure, now: now)
        let selected = pins ?? defaults(snapshot)
        var providers = menu.groups.compactMap { group -> ProviderPanel? in
            let sourceRows = snapshot.accounts.filter { canonical($0.provider) == group.provider }
            let coverage = snapshot.coverage.first { canonical($0.provider) == group.provider && $0.reason != noCollector }
            guard !sourceRows.isEmpty || coverage != nil else { return nil }
            let labelCounts = Dictionary(grouping: sourceRows, by: accountLabel).mapValues(\.count)
            let providerTitle = group.provider == "zai" ? "Z.ai" : group.title
            func short(_ account: UsageAccount) -> String {
                shortName(label: account.label, slot: account.slot, provider: account.provider, title: providerTitle)
            }
            let shortCounts = Dictionary(grouping: sourceRows, by: short).mapValues(\.count)
            let accounts = sourceRows.map { account -> AccountPanel in
                let key = account.key
                let summary = group.accounts.first { $0.key == key }?.summary ?? "?"
                var occurrences: [String: Int] = [:]
                let quotas = account.windows.map { window -> QuotaRow in
                    let base = [key, window.name, window.model ?? "", window.scope ?? ""].joined(separator: "|")
                    let occurrence = occurrences[base, default: 0]
                    occurrences[base] = occurrence + 1
                    let estimate = account.isEstimated || window.isEstimated
                    let good = valid(window, account: account, snapshotFresh: fresh, now: now)
                    let left = window.remainingPercent ?? window.usedPercent.map { 100 - $0 }
                    let measured = good && !estimate
                    let state: ReadingState = measured ? .measured : good && estimate ? .estimated : .unavailable
                    let value = good ? (estimate ? "~" : "") + (percent(left) ?? "—") : "—"
                    let qualifiers = [window.model, isGeneration(window) ? nil : window.scope].compactMap { $0 }.filter { !$0.isEmpty }
                    var row = QuotaRow(id: base + "|\(occurrence)", title: windowTitle(window),
                        qualifier: qualifiers.isEmpty ? nil : qualifiers.map(clean).joined(separator: " · "),
                        state: state, isEstimate: estimate, valueText: value,
                        remainingFraction: measured ? left.map { $0 / 100 } : nil,
                        resetText: reset(window, now: now), sampleText: age(window.sampledAt, now: now),
                        lastReading: !good ? percent(left).map { (estimate ? "Last estimate: " : "Last reading: ") + $0 + " remaining" } : nil,
                        lane: lane(window), resetIn: resetIn(window, now: now), generation: isGeneration(window))
                    row.restarted = !good && !estimate && fiveHourResetPassed(window, account: account, snapshotFresh: fresh, now: now)
                    if !good && !estimate && percent(left) != nil, let left { row.lastFraction = left / 100 }
                    return row
                }
                let generation = account.windows.indices.filter { isGeneration(account.windows[$0]) }
                let aggregates = generation.filter { account.windows[$0].model == nil }
                let preferred = aggregates.filter {
                    ["five_hour", "seven_day", "primary", "secondary"].contains(account.windows[$0].name)
                }
                var ordered: [Int] = []
                for index in preferred + aggregates + generation where !ordered.contains(index) { ordered.append(index) }
                let primaryIndices = Array(ordered.prefix(2))
                let primarySet = Set(primaryIndices)
                let balances = account.balances.enumerated().compactMap { index, balance -> BalanceRow? in
                    guard let value = balance.balance, value.isFinite else { return nil }
                    let currency = clean(balance.currencyCode ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                    let estimate = account.isEstimated || balance.isEstimated
                    let good = !currency.isEmpty && !estimate && validAccount(account, snapshotFresh: fresh, now: now)
                    let state: ReadingState = good ? .measured : estimate && !currency.isEmpty && validAccount(account, snapshotFresh: fresh, now: now) ? .estimated : .unavailable
                    let valueText = currency.isEmpty ? "—" : currency + " " + String(format: "%.2f", value)
                    return BalanceRow(id: key + "|balance|\(index)", title: balance.kind == "prepaid" ? "Prepaid balance" : "Balance",
                                      state: state, isEstimate: estimate, valueText: valueText, sampleText: age(account.observedAt, now: now),
                                      amount: value, currency: currency.isEmpty ? nil : currency)
                }
                let notice: String?
                let trusted = validAccount(account, snapshotFresh: fresh, now: now)
                if account.enabled == false { notice = "Disabled" }
                else if account.reloginRequired == true ||
                        account.refreshError.map({ signInErrors.contains($0) && $0 != "identity_mismatch" }) == true {
                    notice = "Sign in needed"
                }
                // Switchback could not tell which account is signed in: the reading is hidden, but nothing says it changed.
                else if account.identityState == "unknown" { notice = noReadingNotice }
                else if hidesReading(account) { notice = "Account changed" }
                // A failed direct check hides nothing while the windows are fresh; details still say it failed.
                else if account.refreshError != nil && !trusted { notice = "Refresh unavailable" }
                else if !trusted { notice = "Older reading" }
                else if account.isEstimated { notice = "Estimated" }
                else if summary == "0%" || modelLimitUsedUp(account, snapshotFresh: fresh, now: now) {
                    notice = limitNotice(account, snapshotFresh: fresh, now: now)
                }
                else if summary == "?" && !account.windows.isEmpty { notice = "Partial reading" }
                else { notice = nil }
                let label = accountLabel(account)
                let primaryWindows: [UsageWindow] = primaryIndices.map { account.windows[$0] }
                let accountGlance: AccountGlance = glance(account, primary: primaryWindows, snapshotFresh: fresh, now: now)
                let fullLabel = labelCounts[label, default: 0] > 1 ? label + " · " + clean(account.slot) : label
                let shortLabel = short(account)
                var panel = AccountPanel(key: key, label: fullLabel,
                    shortName: shortCounts[shortLabel, default: 0] > 1 ? clean(account.slot) : shortLabel,
                    email: account.email.map(clean), slot: clean(account.slot), pinned: selected.contains(key),
                    summary: summary, notice: notice, sampleText: age(account.observedAt, now: now),
                    ageText: compactAge(account.observedAt, now: now),
                    primary: primaryIndices.map { quotas[$0] },
                    extras: quotas.enumerated().filter { !primarySet.contains($0.offset) }.map(\.element),
                    balances: balances, details: group.accounts.first { $0.key == key }?.lines ?? [],
                    glance: accountGlance)
                panel.directCheckFailed = account.refreshError != nil && trusted
                panel.ageSeconds = UsageTime.parse(account.observedAt).map { now.timeIntervalSince($0) }
                panel.provider = group.provider
                return panel
            }
            let message = accounts.isEmpty ? group.unavailable ?? "No usage reported yet" : nil
            return ProviderPanel(key: group.provider, title: group.provider == "zai" ? "Z.ai" : group.title,
                                 emptyMessage: message, accounts: accounts,
                                 advice: group.provider == "claude" ? bestSeat(snapshot, now: now, failure: failure) : nil,
                                 costTotal: costTotal(snapshot.costSummary, provider: group.provider, title: providerTitle, now: now))
        }
        for gap in snapshot.coverage where gap.watched == true {
            let key = canonical(gap.provider)
            guard !providers.contains(where: { $0.key == key }) else { continue }
            providers.append(ProviderPanel(key: key, title: name(key), emptyMessage: issue(gap.reason), accounts: []))
        }
        var result = PanelPresentation(status: menu.status, accountCount: providers.reduce(0) { $0 + $1.accounts.count },
                                       pinnedCount: providers.flatMap(\.accounts).filter(\.pinned).count, providers: providers)
        result.readingsAgeSeconds = readingsAge(snapshot, now: now)
        return result
    }
    /// Seconds since the newest Claude reading, or since the newest reading of any provider when the snapshot
    /// has no Claude row. `sb` can exit cleanly while every collector failed, so the footer judges the readings
    /// themselves, not whether the last command succeeded.
    static func readingsAge(_ snapshot: UsageSnapshot, now: Date) -> Double? {
        let claude = snapshot.accounts.filter { canonical($0.provider) == "claude" }
        let rows = claude.isEmpty ? snapshot.accounts : claude
        return rows.compactMap { UsageTime.parse($0.observedAt) }.max().map { max(0, now.timeIntervalSince($0)) }
    }
    /// The notice of an account whose signed-in identity is unknown.
    public static let noReadingNotice = "No reading"
}

extension PanelPresentation {
    public func filtered(provider selected: String = "all", query: String = "", pinnedOnly: Bool = false) -> [ProviderPanel] {
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        return providers.compactMap { provider -> ProviderPanel? in
            let matches = selected == "all" || provider.key == selected ||
                (selected == "opencode" && ["opencodego", "opencodezen"].contains(provider.key))
            guard matches else { return nil }
            let providerMatches = provider.title.localizedCaseInsensitiveContains(term)
            let rows = provider.accounts.filter { account in
                (!pinnedOnly || account.pinned) && (term.isEmpty || providerMatches ||
                [account.label, account.email ?? "", account.slot].contains { $0.localizedCaseInsensitiveContains(term) })
            }
            if rows.isEmpty && (!provider.accounts.isEmpty || pinnedOnly || (!term.isEmpty && !providerMatches)) { return nil }
            return ProviderPanel(key: provider.key, title: provider.title, emptyMessage: provider.emptyMessage, accounts: rows,
                                 advice: provider.advice, costTotal: provider.costTotal)
        }
    }
    /// The same presentation with only the given providers, keeping the readings' age.
    public func with(providers: [ProviderPanel]) -> PanelPresentation {
        var copy = PanelPresentation(status: status, accountCount: accountCount, pinnedCount: pinnedCount, providers: providers)
        copy.readingsAgeSeconds = readingsAgeSeconds
        return copy
    }
}
