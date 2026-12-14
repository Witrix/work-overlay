import Cocoa
import SwiftUI
import Darwin
import ServiceManagement
import CryptoKit

let claudeDir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".claude")
let projectsDir = claudeDir.appendingPathComponent("projects")
let sessionsDir = claudeDir.appendingPathComponent("sessions")

let updateRepo = "Witrix/work-overlay"
let updatePublicKey = "fMlBrVMV8y2LBfwMYPm1ChQGfmg6HfFxczQkEWa6e1c="

func usesEnglish() -> Bool {
    switch UserDefaults.standard.string(forKey: "language") {
    case "fr": return false
    case "en": return true
    default: return !(Locale.preferredLanguages.first ?? "en").hasPrefix("fr")
    }
}

var english = usesEnglish()

func t(_ fr: String, _ en: String) -> String { english ? en : fr }

struct Release {
    let version: String
    let notes: String
    let assets: [String: URL]
}

final class HTTPResult {
    var status = 0
    var data = Data()
}

func httpGet(_ url: URL, accept: String) -> HTTPResult {
    var req = URLRequest(url: url, timeoutInterval: 60)
    req.setValue(accept, forHTTPHeaderField: "Accept")
    let result = HTTPResult()
    let sem = DispatchSemaphore(value: 0)
    URLSession.shared.dataTask(with: req) { data, resp, _ in
        result.status = (resp as? HTTPURLResponse)?.statusCode ?? 0
        result.data = data ?? Data()
        sem.signal()
    }.resume()
    sem.wait()
    return result
}

func shell(_ script: String, _ args: [String]) -> (ok: Bool, output: String) {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/bin/zsh")
    p.arguments = ["-c", script, "update"] + args
    let pipe = Pipe()
    p.standardOutput = pipe
    p.standardError = pipe
    guard (try? p.run()) != nil else { return (false, "") }
    let output = String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
    p.waitUntilExit()
    return (p.terminationStatus == 0, output)
}

func isNewer(_ candidate: String, than current: String) -> Bool {
    let a = candidate.split(separator: ".").map { Int($0) ?? 0 }
    let b = current.split(separator: ".").map { Int($0) ?? 0 }
    for i in 0..<max(a.count, b.count) {
        let x = i < a.count ? a[i] : 0
        let y = i < b.count ? b[i] : 0
        if x != y { return x > y }
    }
    return false
}

func validSignature(_ signature: Data, for data: Data) -> Bool {
    let text = String(decoding: signature, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
    guard let raw = Data(base64Encoded: updatePublicKey),
          let key = try? Curve25519.Signing.PublicKey(rawRepresentation: raw),
          let sig = Data(base64Encoded: text) else { return false }
    return key.isValidSignature(sig, for: data)
}

func latestRelease() -> (release: Release?, error: String) {
    let url = URL(string: "https://api.github.com/repos/\(updateRepo)/releases/latest")!
    let r = httpGet(url, accept: "application/vnd.github+json")
    guard r.status == 200,
          let o = try? JSONSerialization.jsonObject(with: r.data) as? [String: Any],
          let tag = o["tag_name"] as? String else {
        switch r.status {
        case 0: return (nil, t("GitHub est injoignable.", "GitHub is unreachable."))
        case 404: return (nil, t("Aucune release publiée.", "No release published."))
        default: return (nil, t("GitHub a répondu HTTP \(r.status).", "GitHub answered HTTP \(r.status)."))
        }
    }
    var assets: [String: URL] = [:]
    for a in o["assets"] as? [[String: Any]] ?? [] {
        if let name = a["name"] as? String, let u = (a["url"] as? String).flatMap({ URL(string: $0) }) {
            assets[name] = u
        }
    }
    let version = tag.hasPrefix("v") ? String(tag.dropFirst()) : tag
    return (Release(version: version, notes: o["body"] as? String ?? "", assets: assets), "")
}

func installRelease(_ release: Release, over bundle: URL) -> String? {
    guard let zipURL = release.assets["WorkOverlay.zip"], let sigURL = release.assets["WorkOverlay.zip.sig"] else {
        return t("La release ne contient pas WorkOverlay.zip et sa signature.", "The release has no WorkOverlay.zip and its signature.")
    }
    let zip = httpGet(zipURL, accept: "application/octet-stream")
    let sig = httpGet(sigURL, accept: "application/octet-stream")
    guard zip.status == 200, sig.status == 200 else {
        return t("Téléchargement impossible (HTTP \(zip.status) / \(sig.status)).", "Download failed (HTTP \(zip.status) / \(sig.status)).")
    }
    guard validSignature(sig.data, for: zip.data) else {
        return t("Signature invalide : mise à jour refusée.", "Invalid signature: update refused.")
    }
    let fm = FileManager.default
    do {
        let tmp = try fm.url(for: .itemReplacementDirectory, in: .userDomainMask, appropriateFor: bundle, create: true)
        defer { try? fm.removeItem(at: tmp) }
        let zipFile = tmp.appendingPathComponent("WorkOverlay.zip")
        try zip.data.write(to: zipFile)
        let unzip = shell("/usr/bin/ditto -x -k \"$1\" \"$2\" 2>&1", [zipFile.path, tmp.path])
        let app = tmp.appendingPathComponent("WorkOverlay.app")
        let info = NSDictionary(contentsOf: app.appendingPathComponent("Contents/Info.plist"))
        guard unzip.ok, fm.fileExists(atPath: app.appendingPathComponent("Contents/MacOS/WorkOverlay").path) else {
            return t("Archive illisible.", "Unreadable archive.")
        }
        guard info?["CFBundleShortVersionString"] as? String == release.version else {
            return t("L'archive ne correspond pas à la version annoncée.", "The archive does not match the announced version.")
        }
        _ = try fm.replaceItemAt(bundle, withItemAt: app)
    } catch {
        return error.localizedDescription
    }
    return nil
}

struct AgentRow: Identifiable, Equatable {
    let id: String
    let label: String
    let kind: String
    let activity: String
    let running: Bool
    let updated: Date
}

struct GitInfo: Equatable {
    let branch: String
    let files: Int
    let added: Int
    let removed: Int
}

func parseGitInfo(status: String, shortstat: String) -> GitInfo? {
    var branch = "", oid = "", files = 0
    for line in status.split(separator: "\n") {
        if line.hasPrefix("# branch.head ") { branch = String(line.dropFirst(14)) }
        else if line.hasPrefix("# branch.oid ") { oid = String(line.dropFirst(13)) }
        else if ["1 ", "2 ", "u ", "? "].contains(where: { line.hasPrefix($0) }) { files += 1 }
    }
    if branch.isEmpty { return nil }
    if branch == "(detached)" { branch = String(oid.prefix(7)) }
    func count(_ word: String) -> Int {
        guard let r = shortstat.range(of: "[0-9]+ \(word)", options: .regularExpression) else { return 0 }
        return Int(shortstat[r].prefix { $0.isNumber }) ?? 0
    }
    return GitInfo(branch: branch, files: files, added: count("insertion"), removed: count("deletion"))
}

func fmtFiles(_ n: Int) -> String {
    n > 1 ? "\(n) \(t("fichiers", "files"))" : "\(n) \(t("fichier", "file"))"
}

struct PRInfo: Equatable {
    let number: Int
    let state: String
    let draft: Bool
    let checks: String
    let review: String
    let url: String
}

// statusCheckRollup mixes check runs (status + conclusion) and commit statuses (state). A cancelled run is
// left out: it is usually one that a newer push replaced.
func checksRollup(_ items: [[String: Any]]) -> String {
    if items.isEmpty { return "" }
    var pending = false
    for c in items {
        let conclusion = (c["conclusion"] as? String ?? "").uppercased()
        let state = (c["state"] as? String ?? "").uppercased()
        let status = (c["status"] as? String ?? "").uppercased()
        if ["FAILURE", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"].contains(conclusion) || ["FAILURE", "ERROR"].contains(state) { return "fail" }
        if (!status.isEmpty && status != "COMPLETED") || ["PENDING", "EXPECTED"].contains(state) { pending = true }
    }
    return pending ? "pending" : "pass"
}

let prFields = "number,state,isDraft,reviewDecision,statusCheckRollup,url"

func parsePR(_ text: String) -> PRInfo? {
    guard let o = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any],
          let number = o["number"] as? Int else { return nil }
    return PRInfo(number: number,
                  state: o["state"] as? String ?? "",
                  draft: o["isDraft"] as? Bool ?? false,
                  checks: checksRollup(o["statusCheckRollup"] as? [[String: Any]] ?? []),
                  review: o["reviewDecision"] as? String ?? "",
                  url: o["url"] as? String ?? "")
}

// What changed on a PR since the last fetch, worth a notification. Nothing the first time a PR is seen.
func prEvents(old: PRInfo?, new: PRInfo?) -> [String] {
    guard let old, let new, old.number == new.number else { return [] }
    if new.state == "MERGED" { return old.state == "MERGED" ? [] : [t("fusionnée", "merged")] }
    var out: [String] = []
    if new.checks == "fail" && old.checks != "fail" { out.append(t("CI en échec", "CI failed")) }
    if new.checks == "pass" && old.checks == "pending" { out.append(t("CI verte", "CI passed")) }
    if new.review != old.review && new.review == "APPROVED" { out.append(t("approuvée", "approved")) }
    if new.review != old.review && new.review == "CHANGES_REQUESTED" { out.append(t("modifications demandées", "changes requested")) }
    return out
}

func prChecksLabel(_ c: String) -> String {
    switch c {
    case "pass": return "CI ✓"
    case "fail": return "CI ✗"
    case "pending": return "CI …"
    default: return ""
    }
}

func prReviewLabel(_ r: String) -> String {
    switch r {
    case "APPROVED": return t("approuvée", "approved")
    case "CHANGES_REQUESTED": return t("modifs demandées", "changes requested")
    case "REVIEW_REQUIRED": return t("en review", "in review")
    default: return ""
    }
}

func prHelp(_ p: PRInfo) -> String {
    var parts = ["PR #\(p.number)"]
    if p.state == "MERGED" { parts.append(t("fusionnée", "merged")) }
    else if p.state == "CLOSED" { parts.append(t("fermée", "closed")) }
    else {
        if p.draft { parts.append(t("brouillon", "draft")) }
        switch p.checks {
        case "pass": parts.append(t("CI verte", "CI passed"))
        case "fail": parts.append(t("CI en échec", "CI failed"))
        case "pending": parts.append(t("CI en cours", "CI running"))
        default: break
        }
        if !prReviewLabel(p.review).isEmpty { parts.append(prReviewLabel(p.review)) }
    }
    return parts.joined(separator: " · ") + " — " + t("cliquer pour l'ouvrir", "click to open it")
}

let ghPath: String? = ["/opt/homebrew/bin/gh", "/usr/local/bin/gh", "/usr/bin/gh", NSHomeDirectory() + "/.local/bin/gh"]
    .first { FileManager.default.isExecutableFile(atPath: $0) }

// The PR of each session's branch, read with gh off the scan queue: a session shows what the last fetch
// found, refreshed every 2 minutes (5 without a PR, 10 once merged or closed). A failed fetch keeps the
// PR already known.
final class PRWatcher {
    private let lock = NSLock()
    private var cache: [String: (date: Date, info: PRInfo?)] = [:]
    private var pending = Set<String>()
    private let queue = DispatchQueue(label: "work-overlay.pr", attributes: .concurrent)

    func get(cwd: String, branch: String, now: Date) -> PRInfo? {
        guard let gh = ghPath, !cwd.isEmpty, !["main", "master"].contains(branch) else { return nil }
        let key = cwd + "\n" + branch
        lock.lock()
        defer { lock.unlock() }
        let c = cache[key]
        let ttl: TimeInterval = c?.info == nil ? 300 : c?.info?.state == "OPEN" ? 120 : 600
        if (c == nil || now.timeIntervalSince(c?.date ?? .distantPast) >= ttl) && !pending.contains(key) {
            pending.insert(key)
            queue.async { self.fetch(gh: gh, key: key, cwd: cwd, branch: branch) }
        }
        return c?.info
    }

    private func fetch(gh: String, key: String, cwd: String, branch: String) {
        let info = readPR(gh: gh, cwd: cwd, branch: branch)
        lock.lock()
        let old = cache[key]?.info
        cache[key] = (Date(), info ?? old)
        pending.remove(key)
        lock.unlock()
        let events = prEvents(old: old, new: info)
        if let info, !events.isEmpty {
            notify("PR #\(info.number) · \((cwd as NSString).lastPathComponent)", events.joined(separator: " · "))
        }
    }
}

func readPR(gh: String, cwd: String, branch: String) -> PRInfo? {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: gh)
    p.arguments = ["pr", "view", branch, "--json", prFields]
    p.currentDirectoryURL = URL(fileURLWithPath: cwd)
    var env = ProcessInfo.processInfo.environment
    env["PATH"] = (gh as NSString).deletingLastPathComponent + ":/usr/bin:/bin:" + (env["PATH"] ?? "")
    env["GH_PROMPT_DISABLED"] = "1"
    p.environment = env
    let pipe = Pipe()
    p.standardOutput = pipe
    p.standardError = FileHandle.nullDevice
    guard (try? p.run()) != nil else { return nil }
    let data = pipe.fileHandleForReading.readDataToEndOfFile()
    p.waitUntilExit()
    return p.terminationStatus == 0 ? parsePR(String(decoding: data, as: UTF8.self)) : nil
}

// Tokens in the context at the last reply: what the next request sends. Nothing after a compaction until
// the next reply, nor when the tail holds no reply.
func contextUsage(_ entries: [[String: Any]]) -> (tokens: Int, model: String)? {
    for o in entries.reversed() {
        let type = o["type"] as? String
        if type == "system", o["subtype"] as? String == "compact_boundary" { return nil }
        guard type == "assistant", (o["isSidechain"] as? Bool) != true,
              let msg = o["message"] as? [String: Any],
              let usage = msg["usage"] as? [String: Any] else { continue }
        let model = msg["model"] as? String ?? ""
        let tokens = num(usage["input_tokens"]) + num(usage["cache_creation_input_tokens"])
            + num(usage["cache_read_input_tokens"]) + num(usage["output_tokens"])
        if model == "<synthetic>" || tokens == 0 { continue }
        return (tokens, model)
    }
    return nil
}

// When Claude Code compacts a conversation by itself, per model: the size of the context it compacted
// at, from the last automatic compaction in the transcripts of the last 30 days. Read once in full,
// then only what was appended. The model is the one of the last reply before the compaction.
final class ContextLimits {
    private var offsets: [String: UInt64] = [:]
    private var lastModel: [String: String] = [:]
    private var limits: [String: (date: Date, tokens: Int)] = [:]
    private var scanned = false
    private let lock = NSLock()

    // False until the first scan is over: the thresholds are not known yet.
    var ready: Bool {
        lock.lock()
        defer { lock.unlock() }
        return scanned
    }
    private let boundary = Data("\"compact_boundary\"".utf8)
    private let modelMark = Data("\"model\":\"claude-".utf8)

    func limit(_ model: String) -> Int? {
        lock.lock()
        defer { lock.unlock() }
        return limits[model]?.tokens
    }

    private func model(in line: Data) -> String? {
        guard let r = line.range(of: modelMark, options: .backwards) else { return nil }
        let start = r.lowerBound + 9
        guard let end = line[start...].firstIndex(of: 0x22) else { return nil }
        return String(decoding: line[start..<end], as: UTF8.self)
    }

    func scan() {
        let cutoff = Date().addingTimeInterval(-30 * 86400)
        guard let en = FileManager.default.enumerator(at: projectsDir, includingPropertiesForKeys: [.contentModificationDateKey, .fileSizeKey]) else { return }
        var found: [String: (date: Date, tokens: Int)] = [:]
        for case let url as URL in en where url.pathExtension == "jsonl" {
            let vals = try? url.resourceValues(forKeys: [.contentModificationDateKey, .fileSizeKey])
            guard let m = vals?.contentModificationDate, m >= cutoff else { continue }
            let size = UInt64(vals?.fileSize ?? 0)
            var off = offsets[url.path] ?? 0
            if size < off { off = 0 }
            if size == off { continue }
            guard let h = try? FileHandle(forReadingFrom: url) else { continue }
            try? h.seek(toOffset: off)
            let data = (try? h.readToEnd()) ?? Data()
            try? h.close()
            guard let lastNL = data.lastIndex(of: 0x0A) else { continue }
            let chunk = data[data.startIndex...lastNL]
            offsets[url.path] = off + UInt64(chunk.count)
            if chunk.range(of: boundary) == nil {
                if let m = model(in: chunk) { lastModel[url.path] = m }
                continue
            }
            for line in chunk.split(separator: 0x0A) {
                if line.range(of: boundary) != nil,
                   let o = try? JSONSerialization.jsonObject(with: Data(line)) as? [String: Any],
                   let meta = o["compactMetadata"] as? [String: Any], meta["trigger"] as? String == "auto",
                   let model = lastModel[url.path], let date = parseDate(o["timestamp"]) {
                    let tokens = num(meta["preTokens"])
                    if tokens > 0, date > (found[model]?.date ?? .distantPast) { found[model] = (date, tokens) }
                } else if let m = model(in: Data(line)) {
                    lastModel[url.path] = m
                }
            }
        }
        lock.lock()
        for (model, v) in found where v.date > (limits[model]?.date ?? .distantPast) { limits[model] = v }
        scanned = true
        lock.unlock()
    }
}

func contextLevel(_ tokens: Int, _ limit: Int?) -> Int {
    guard let limit, limit > 0 else { return 0 }
    let pct = tokens * 100 / limit
    return pct >= 90 ? 2 : pct >= 75 ? 1 : 0
}

func contextLabel(_ tokens: Int, _ limit: Int?) -> String {
    guard let limit, limit > 0 else { return "ctx " + fmtTokens(tokens) }
    return "ctx \(tokens * 100 / limit) %"
}

func contextHelp(_ tokens: Int, _ limit: Int?) -> String {
    let base = t("Contexte : \(fmtTokens(tokens)) tokens", "Context: \(fmtTokens(tokens)) tokens")
    guard let limit else { return base + t(" (seuil de compaction encore inconnu pour ce modèle)", " (compaction threshold not known yet for this model)") }
    return base + t(", compaction automatique vers \(fmtTokens(limit))", ", automatic compaction around \(fmtTokens(limit))")
}

struct SessionRow: Identifiable, Equatable {
    let id: String
    let name: String
    let project: String
    let status: String
    let title: String
    let activity: String
    let updated: Date
    let tokens5h: Int
    let pid: Int32
    let agents: [AgentRow]
    let cwd: String
    let sessionId: String
    let inExtension: Bool
    let git: GitInfo?
    var pr: PRInfo? = nil
    var context: Int = 0
    var contextLimit: Int? = nil
}

struct QuotaRow: Identifiable, Equatable, Codable {
    let id: String
    let label: String
    let pct: Double
    let resetsAt: Date?
}

final class Store: ObservableObject {
    @Published var sessions: [SessionRow] = []
    @Published var sessionsLoading = true
    @Published var quotas: [QuotaRow] = []
    @Published var quotasLoading = false
    @Published var quotaError: String?
    @Published var quotaUpdated: Date?
    @Published var tokens5h = 0
    @Published var tokensToday = 0
    @Published var collapsed = UserDefaults.standard.bool(forKey: "collapsed") {
        didSet { UserDefaults.standard.set(collapsed, forKey: "collapsed") }
    }
    // "panel", "mascot" (the chipmunk, Tamia), "shuby" (the cat) or "telula" (the dog).
    @Published var display = UserDefaults.standard.string(forKey: "display") ?? "panel" {
        didSet { UserDefaults.standard.set(display, forKey: "display") }
    }
    var mascot: Bool { ["mascot", "shuby", "telula"].contains(display) }
    // The animation picked in the menu, nil for "auto": the one the sessions give.
    @Published var forcedMood = UserDefaults.standard.string(forKey: "forcedMood").flatMap(Mood.init(rawValue:)) {
        didSet { UserDefaults.standard.set(forcedMood?.rawValue, forKey: "forcedMood") }
    }
    @Published var weather: WeatherNow?
    // The city Open-Meteo did not find, shown in the tooltip and the menu.
    @Published var weatherMissing: String?
    @Published var now = Date()
    @Published var caffeinated = false
    @Published var language = english
    var stopSession: ((SessionRow) -> Void)?
    var stopIdle: (([SessionRow]) -> Void)?
    var toggleCaffeinate: (() -> Void)?
}

let isoFrac: ISO8601DateFormatter = {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return f
}()
let isoPlain = ISO8601DateFormatter()

func parseDate(_ s: Any?) -> Date? {
    guard let s = s as? String else { return nil }
    return isoFrac.date(from: s) ?? isoPlain.date(from: s)
}

func num(_ v: Any?) -> Int { (v as? NSNumber)?.intValue ?? 0 }

func mtime(_ url: URL) -> Date {
    (try? url.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
}

func readTail(_ url: URL, bytes: UInt64) -> [[String: Any]] {
    guard let h = try? FileHandle(forReadingFrom: url) else { return [] }
    defer { try? h.close() }
    let size = (try? h.seekToEnd()) ?? 0
    let start = size > bytes ? size - bytes : 0
    try? h.seek(toOffset: start)
    guard let data = try? h.readToEnd() else { return [] }
    var lines = data.split(separator: 0x0A)
    if start > 0, !lines.isEmpty { lines.removeFirst() }
    return lines.compactMap { try? JSONSerialization.jsonObject(with: Data($0)) as? [String: Any] }
}

func shorten(_ s: String, _ n: Int = 90) -> String {
    let line = s.split(whereSeparator: \.isNewline).first.map(String.init) ?? s
    let t = line.trimmingCharacters(in: .whitespaces)
    return t.count > n ? String(t.prefix(n)) + "…" : t
}

func describeTool(_ name: String, _ input: [String: Any]) -> String {
    let file = (input["file_path"] as? String).map { ($0 as NSString).lastPathComponent }
    switch name {
    case "Bash":
        return "⌘ " + shorten((input["description"] as? String) ?? (input["command"] as? String) ?? "Bash")
    case "Read": return "📖 " + (file ?? "Read")
    case "Edit", "MultiEdit": return "✏️ " + (file ?? name)
    case "Write": return "📝 " + (file ?? name)
    case "Grep", "Glob": return "🔍 " + shorten((input["pattern"] as? String) ?? name)
    case "Agent", "Task": return "🤖 " + shorten((input["description"] as? String) ?? "agent")
    case "WebSearch": return "🌐 " + shorten((input["query"] as? String) ?? name)
    case "WebFetch": return "🌐 " + shorten((input["url"] as? String) ?? name)
    case "TodoWrite": return "☑️ todo list"
    case "Skill": return "📚 skill " + ((input["skill"] as? String) ?? "")
    default:
        if name.hasPrefix("mcp__") {
            let parts = name.split(separator: "_", omittingEmptySubsequences: true)
            return "🔌 " + parts.suffix(2).joined(separator: "_")
        }
        return "🛠 " + name
    }
}

func lastActivity(_ entries: [[String: Any]]) -> (String, Date?) {
    for o in entries.reversed() {
        guard (o["type"] as? String) == "assistant",
              let msg = o["message"] as? [String: Any],
              let content = msg["content"] as? [[String: Any]],
              let block = content.last else { continue }
        let date = parseDate(o["timestamp"])
        switch block["type"] as? String {
        case "tool_use":
            return (describeTool(block["name"] as? String ?? "?", block["input"] as? [String: Any] ?? [:]), date)
        case "text":
            return ("💬 " + shorten(block["text"] as? String ?? ""), date)
        case "thinking", "redacted_thinking":
            return ("💭 " + t("réfléchit…", "thinking…"), date)
        default:
            continue
        }
    }
    return ("", nil)
}

final class Ledger {
    private var offsets: [String: UInt64] = [:]
    private var seen = Set<String>()
    private(set) var events: [(date: Date, tokens: Int, session: String)] = []
    private let usageMarker = Data("\"usage\"".utf8)

    func scan() {
        let cutoff = min(Calendar.current.startOfDay(for: Date()), Date().addingTimeInterval(-5 * 3600))
        guard let en = FileManager.default.enumerator(at: projectsDir, includingPropertiesForKeys: [.contentModificationDateKey, .fileSizeKey]) else { return }
        for case let url as URL in en where url.pathExtension == "jsonl" {
            let vals = try? url.resourceValues(forKeys: [.contentModificationDateKey, .fileSizeKey])
            guard let m = vals?.contentModificationDate, m >= cutoff else { continue }
            let size = UInt64(vals?.fileSize ?? 0)
            var off = offsets[url.path] ?? 0
            if size < off { off = 0 }
            if size == off { continue }
            guard let h = try? FileHandle(forReadingFrom: url) else { continue }
            try? h.seek(toOffset: off)
            let data = (try? h.readToEnd()) ?? Data()
            try? h.close()
            guard let lastNL = data.lastIndex(of: 0x0A) else { continue }
            let chunk = data[data.startIndex...lastNL]
            offsets[url.path] = off + UInt64(chunk.count)
            for line in chunk.split(separator: 0x0A) where line.range(of: usageMarker) != nil {
                guard let o = try? JSONSerialization.jsonObject(with: Data(line)) as? [String: Any],
                      (o["type"] as? String) == "assistant",
                      let msg = o["message"] as? [String: Any],
                      let usage = msg["usage"] as? [String: Any],
                      let date = parseDate(o["timestamp"]), date >= cutoff else { continue }
                let key = "\(msg["id"] as? String ?? "")|\(o["requestId"] as? String ?? "")"
                if seen.contains(key) { continue }
                seen.insert(key)
                let tokens = num(usage["input_tokens"]) + num(usage["cache_creation_input_tokens"]) + num(usage["output_tokens"])
                events.append((date, tokens, o["sessionId"] as? String ?? ""))
            }
        }
        events.removeAll { $0.date < cutoff }
    }

    func total(since: Date, session: String? = nil) -> Int {
        events.reduce(0) { acc, e in
            e.date >= since && (session == nil || e.session == session) ? acc + e.tokens : acc
        }
    }
}

final class SessionScanner {
    private var transcriptCache: [String: URL] = [:]
    private var titleCache: [String: String] = [:]
    private var gitCache: [String: (date: Date, info: GitInfo?)] = [:]
    let prs = PRWatcher()
    let limits = ContextLimits()
    private let limitsQueue = DispatchQueue(label: "work-overlay.limits")
    private var nextLimits = Date.distantPast

    private func git(_ cwd: String, now: Date) -> GitInfo? {
        if cwd.isEmpty { return nil }
        if let c = gitCache[cwd], now.timeIntervalSince(c.date) < 30 { return c.info }
        let base = ["--no-optional-locks", "-C", cwd]
        let status = run("/usr/bin/git", base + ["status", "--porcelain=v2", "--branch"])
        var info: GitInfo?
        if status.ok {
            let diff = run("/usr/bin/git", base + ["diff", "HEAD", "--shortstat"])
            info = parseGitInfo(status: status.out, shortstat: diff.ok ? diff.out : "")
        }
        gitCache[cwd] = (now, info)
        return info
    }

    private func transcript(for sid: String) -> URL? {
        if let u = transcriptCache[sid], FileManager.default.fileExists(atPath: u.path) { return u }
        let dirs = (try? FileManager.default.contentsOfDirectory(at: projectsDir, includingPropertiesForKeys: nil)) ?? []
        for d in dirs {
            let u = d.appendingPathComponent("\(sid).jsonl")
            if FileManager.default.fileExists(atPath: u.path) {
                transcriptCache[sid] = u
                return u
            }
        }
        return nil
    }

    private func title(sid: String, url: URL, tail: [[String: Any]]) -> String {
        if let t = tail.reversed().first(where: { ($0["type"] as? String) == "ai-title" })?["aiTitle"] as? String {
            titleCache[sid] = t
            return t
        }
        if let t = titleCache[sid] { return t }
        let all = readTail(url, bytes: 8_000_000)
        let t = all.reversed().first(where: { ($0["type"] as? String) == "ai-title" })?["aiTitle"] as? String ?? ""
        titleCache[sid] = t
        return t
    }

    private func agents(transcript: URL, now: Date) -> [AgentRow] {
        let dir = transcript.deletingPathExtension().appendingPathComponent("subagents")
        let files = (try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: [.contentModificationDateKey])) ?? []
        var rows: [AgentRow] = []
        for meta in files where meta.lastPathComponent.hasSuffix(".meta.json") {
            let base = meta.lastPathComponent.replacingOccurrences(of: ".meta.json", with: "")
            let log = dir.appendingPathComponent(base + ".jsonl")
            let updated = mtime(log)
            let age = now.timeIntervalSince(updated)
            guard age < 600,
                  let data = try? Data(contentsOf: meta),
                  let m = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { continue }
            let finished = m["finished"] as? Bool
            let running = finished == false || (finished == nil && age < 60)
            guard running || age < 20 else { continue }
            let (act, _) = lastActivity(readTail(log, bytes: 96_000))
            rows.append(AgentRow(id: base,
                                 label: m["description"] as? String ?? base,
                                 kind: m["agentType"] as? String ?? "agent",
                                 activity: running ? act : "✅ " + t("terminé", "done"),
                                 running: running,
                                 updated: updated))
        }
        return rows.sorted { $0.updated > $1.updated }
    }

    func scan(ledger: Ledger, now: Date) -> [SessionRow] {
        if now >= nextLimits {
            nextLimits = now.addingTimeInterval(60)
            limitsQueue.async { self.limits.scan() }
        }
        let files = (try? FileManager.default.contentsOfDirectory(at: sessionsDir, includingPropertiesForKeys: nil)) ?? []
        var rows: [SessionRow] = []
        for f in files where f.pathExtension == "json" {
            guard let data = try? Data(contentsOf: f),
                  let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let sid = o["sessionId"] as? String else { continue }
            let pid = num(o["pid"])
            guard pid > 0, kill(pid_t(pid), 0) == 0 || errno == EPERM else { continue }
            let cwd = o["cwd"] as? String ?? ""
            var activity = ""
            var updated = Date(timeIntervalSince1970: Double(num(o["updatedAt"])) / 1000)
            var title = ""
            var agentRows: [AgentRow] = []
            var context: (tokens: Int, model: String)?
            if let t = transcript(for: sid) {
                let tail = readTail(t, bytes: 160_000)
                context = contextUsage(tail)
                let (act, date) = lastActivity(tail)
                activity = act
                if let date { updated = max(updated, date) }
                title = self.title(sid: sid, url: t, tail: tail)
                agentRows = agents(transcript: t, now: now)
            }
            let status = sessionStatus(o["status"] as? String ?? "?", agents: agentRows)
            if let last = agentRows.filter(\.running).map(\.updated).max() { updated = max(updated, last) }
            if status != "busy" && title.isEmpty && activity.isEmpty && agentRows.isEmpty { continue }
            let gitInfo = git(cwd, now: now)
            rows.append(SessionRow(id: "\(pid)-\(sid)",
                                   name: o["name"] as? String ?? (cwd as NSString).lastPathComponent,
                                   project: (cwd as NSString).lastPathComponent,
                                   status: status,
                                   title: title,
                                   activity: activity,
                                   updated: updated,
                                   tokens5h: ledger.total(since: now.addingTimeInterval(-5 * 3600), session: sid),
                                   pid: Int32(pid),
                                   agents: agentRows,
                                   cwd: cwd,
                                   sessionId: sid,
                                   inExtension: o["entrypoint"] as? String == "claude-vscode",
                                   git: gitInfo,
                                   pr: gitInfo.flatMap { prs.get(cwd: cwd, branch: $0.branch, now: now) },
                                   context: limits.ready ? context?.tokens ?? 0 : 0,
                                   contextLimit: context.flatMap { limits.limit($0.model) }))
        }
        return rows.sorted {
            if ($0.status == "busy") != ($1.status == "busy") { return $0.status == "busy" }
            return $0.updated > $1.updated
        }
    }
}

func keychain(_ service: String) -> Data {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/usr/bin/security")
    p.arguments = ["find-generic-password", "-s", service, "-w"]
    let pipe = Pipe()
    p.standardOutput = pipe
    p.standardError = Pipe()
    guard (try? p.run()) != nil else { return Data() }
    let data = pipe.fileHandleForReading.readDataToEndOfFile()
    p.waitUntilExit()
    return data
}

struct LinearIssue {
    let id: String
    let title: String
    let branch: String
}

func issueBranch(linearBranch: String, title: String, labels: [String]) -> String {
    let isFix = ([title] + labels).contains { $0.range(of: "\\b(bug|fix|hotfix)", options: [.regularExpression, .caseInsensitive]) != nil }
    return (isFix ? "fix/" : "feat/") + (linearBranch.split(separator: "/").last.map(String.init) ?? linearBranch)
}

let linearService = "work-overlay-linear"

func fetchLinearIssues(done: @escaping ([LinearIssue]?) -> Void) {
    var stored = keychain(linearService)
    if stored.isEmpty { stored = keychain("claude-overlay-linear") }
    let key = String(decoding: stored, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
    guard !key.isEmpty else { return done(nil) }
    var req = URLRequest(url: URL(string: "https://api.linear.app/graphql")!)
    req.httpMethod = "POST"
    req.setValue(key, forHTTPHeaderField: "Authorization")
    req.setValue("application/json", forHTTPHeaderField: "Content-Type")
    req.timeoutInterval = 15
    let query = "{ viewer { assignedIssues(first: 40, orderBy: updatedAt, filter: { state: { type: { in: [\"started\", \"unstarted\"] } } }) { nodes { identifier title branchName labels { nodes { name } } } } } }"
    req.httpBody = try? JSONSerialization.data(withJSONObject: ["query": query])
    URLSession.shared.dataTask(with: req) { data, _, _ in
        guard let data,
              let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let nodes = ((o["data"] as? [String: Any])?["viewer"] as? [String: Any])?["assignedIssues"] as? [String: Any],
              let list = nodes["nodes"] as? [[String: Any]] else { return done(nil) }
        done(list.compactMap {
            guard let id = $0["identifier"] as? String else { return nil }
            let title = $0["title"] as? String ?? ""
            let labels = (($0["labels"] as? [String: Any])?["nodes"] as? [[String: Any]] ?? []).compactMap { $0["name"] as? String }
            return LinearIssue(id: id, title: title, branch: issueBranch(linearBranch: $0["branchName"] as? String ?? id.lowercased(), title: title, labels: labels))
        })
    }.resume()
}

final class QuotaFetcher {
    private var token: String?

    private func readToken() -> String? {
        guard let o = try? JSONSerialization.jsonObject(with: keychain("Claude Code-credentials")) as? [String: Any],
              let oauth = o["claudeAiOauth"] as? [String: Any] else { return nil }
        return oauth["accessToken"] as? String
    }

    func fetch(retry: Bool = true, done: @escaping ([QuotaRow]?, String?, TimeInterval?) -> Void) {
        if token == nil { token = readToken() }
        guard let token else {
            done(nil, t("Token Claude introuvable dans le trousseau", "Claude token not found in the keychain"), nil)
            return
        }
        var req = URLRequest(url: URL(string: "https://api.anthropic.com/api/oauth/usage")!)
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue("oauth-2025-04-20", forHTTPHeaderField: "anthropic-beta")
        req.setValue("work-overlay", forHTTPHeaderField: "User-Agent")
        req.timeoutInterval = 15
        URLSession.shared.dataTask(with: req) { data, resp, err in
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if code == 401 && retry {
                self.token = nil
                self.fetch(retry: false, done: done)
                return
            }
            guard code == 200, let data,
                  let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                let retryAfter = ((resp as? HTTPURLResponse)?.value(forHTTPHeaderField: "Retry-After")).flatMap(TimeInterval.init)
                done(nil, code == 429 ? t("limite d'appels atteinte", "rate limit reached") : err?.localizedDescription ?? "HTTP \(code)", retryAfter)
                return
            }
            let order = ["five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet", "seven_day_fable"]
            var rows: [QuotaRow] = []
            for (k, v) in o {
                guard let d = v as? [String: Any], let u = d["utilization"] as? NSNumber else { continue }
                rows.append(QuotaRow(id: k, label: k.replacingOccurrences(of: "_", with: " "),
                                     pct: u.doubleValue, resetsAt: parseDate(d["resets_at"])))
            }
            for l in o["limits"] as? [[String: Any]] ?? [] {
                guard l["kind"] as? String == "weekly_scoped",
                      let name = ((l["scope"] as? [String: Any])?["model"] as? [String: Any])?["display_name"] as? String,
                      let p = (l["percent_precise"] ?? l["percent"]) as? NSNumber else { continue }
                let id = "seven_day_" + name.lowercased()
                if rows.contains(where: { $0.id == id }) { continue }
                rows.append(QuotaRow(id: id, label: name, pct: p.doubleValue, resetsAt: parseDate(l["resets_at"])))
            }
            rows.sort { (order.firstIndex(of: $0.id) ?? 99, $0.id) < (order.firstIndex(of: $1.id) ?? 99, $1.id) }
            done(rows, nil, nil)
        }.resume()
    }
}

func quotaLabel(_ q: QuotaRow) -> String {
    switch q.id {
    case "five_hour": return t("Session 5 h", "5 h session")
    case "seven_day": return t("Semaine", "Week")
    case "seven_day_oauth_apps": return t("Semaine apps", "Apps week")
    default:
        guard q.id.hasPrefix("seven_day_") else { return q.label }
        let model = q.id.dropFirst("seven_day_".count).replacingOccurrences(of: "_", with: " ").capitalized
        return t("Semaine \(model)", "\(model) week")
    }
}

// One letter per quota for the mascot's rings: Session, Week, then the model's initial.
func quotaLetter(_ q: QuotaRow) -> String {
    switch q.id {
    case "five_hour": return "S"
    case "seven_day": return "W"
    case "seven_day_oauth_apps": return "A"
    default:
        let name = q.id.hasPrefix("seven_day_") ? String(q.id.dropFirst("seven_day_".count)) : q.label
        return name.first.map { String($0).uppercased() } ?? "?"
    }
}

struct Artifact {
    let url: String
    let title: String
    let date: Date
}

final class ArtifactScanner {
    private var offsets: [String: UInt64] = [:]
    private var byURL: [String: Artifact] = [:]
    private let marker = Data("\"url\":\"https://claude.ai/".utf8)

    func scan() -> [Artifact] {
        let cutoff = Date().addingTimeInterval(-30 * 86400)
        guard let en = FileManager.default.enumerator(at: projectsDir, includingPropertiesForKeys: [.contentModificationDateKey, .fileSizeKey]) else { return [] }
        for case let url as URL in en where url.pathExtension == "jsonl" {
            let vals = try? url.resourceValues(forKeys: [.contentModificationDateKey, .fileSizeKey])
            guard let m = vals?.contentModificationDate, m >= cutoff else { continue }
            let size = UInt64(vals?.fileSize ?? 0)
            var off = offsets[url.path] ?? 0
            if size < off { off = 0 }
            if size == off { continue }
            guard let h = try? FileHandle(forReadingFrom: url) else { continue }
            try? h.seek(toOffset: off)
            let data = (try? h.readToEnd()) ?? Data()
            try? h.close()
            guard let lastNL = data.lastIndex(of: 0x0A) else { continue }
            let chunk = data[data.startIndex...lastNL]
            offsets[url.path] = off + UInt64(chunk.count)
            for line in chunk.split(separator: 0x0A) where line.range(of: marker) != nil {
                guard let o = try? JSONSerialization.jsonObject(with: Data(line)) as? [String: Any],
                      let r = o["toolUseResult"] as? [String: Any],
                      let link = r["url"] as? String, link.hasPrefix("https://claude.ai/"), link.contains("/artifact/") else { continue }
                let date = parseDate(o["timestamp"]) ?? m
                if let old = byURL[link], old.date > date { continue }
                let file = ((r["path"] as? String ?? link) as NSString).lastPathComponent
                byURL[link] = Artifact(url: link, title: r["title"] as? String ?? byURL[link]?.title ?? file, date: date)
            }
        }
        return Array(byURL.values.sorted { $0.date > $1.date }.prefix(15))
    }
}

func listSkills() -> [(plugin: String, skills: [String])] {
    var roots: [(String, URL)] = [("anthropic-skills", claudeDir.appendingPathComponent("skills"))]
    if let data = try? Data(contentsOf: claudeDir.appendingPathComponent("plugins/installed_plugins.json")),
       let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
       let plugins = o["plugins"] as? [String: [[String: Any]]] {
        for (key, installs) in plugins {
            guard let path = installs.first?["installPath"] as? String else { continue }
            roots.append((String(key.split(separator: "@").first ?? ""), URL(fileURLWithPath: path).appendingPathComponent("skills")))
        }
    }
    var out: [(plugin: String, skills: [String])] = []
    for (plugin, root) in roots {
        var names = Set<String>()
        guard let en = FileManager.default.enumerator(at: root, includingPropertiesForKeys: nil) else { continue }
        for case let f as URL in en where f.lastPathComponent == "SKILL.md" {
            if f.path.contains("/deprecated/") || f.path.contains("/in-progress/") { continue }
            names.insert(f.deletingLastPathComponent().lastPathComponent)
        }
        if !names.isEmpty { out.append((plugin, names.sorted())) }
    }
    return out.sorted { $0.plugin < $1.plugin }
}

// User-scope plugins only, with their version: a project or local install is updated from inside its own project.
func userPlugins() -> [String: String] {
    guard let data = try? Data(contentsOf: claudeDir.appendingPathComponent("plugins/installed_plugins.json")),
          let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let plugins = o["plugins"] as? [String: [[String: Any]]] else { return [:] }
    var out: [String: String] = [:]
    for (key, installs) in plugins {
        if let user = installs.first(where: { $0["scope"] as? String == "user" }) { out[key] = user["version"] as? String ?? "?" }
    }
    return out
}

func lastLine(_ out: String) -> String {
    shorten(out.split(separator: "\n").last { !$0.trimmingCharacters(in: .whitespaces).isEmpty }.map(String.init) ?? "", 200)
}

func pluginsRecap(market: (ok: Bool, out: String), before: [String: String], after: [String: String], failed: [String: String]) -> String {
    let name = { (key: String) in String(key.split(separator: "@").first ?? "") }
    var lines = [market.ok ? t("Marketplaces : mises à jour", "Marketplaces: updated")
                           : t("Marketplaces : échec — ", "Marketplaces: failed — ") + lastLine(market.out)]
    let keys = before.keys.sorted()
    let changed = keys.filter { failed[$0] == nil && after[$0] != nil && after[$0] != before[$0] }
    let same = keys.filter { failed[$0] == nil && !changed.contains($0) }
    if !changed.isEmpty {
        lines += ["", t("Mis à jour :", "Updated:")] + changed.map { "  • \(name($0))  \(before[$0]!) → \(after[$0]!)" }
    }
    if !same.isEmpty { lines += ["", t("Déjà à jour :", "Already up to date:")] + same.map { "  • \(name($0))  \(before[$0]!)" } }
    if !failed.isEmpty { lines += ["", t("Échec :", "Failed:")] + failed.keys.sorted().map { "  • \(name($0)) — \(failed[$0]!)" } }
    if !changed.isEmpty { lines += ["", t("Redémarrez les sessions Claude pour prendre en compte les mises à jour.", "Restart Claude sessions to pick up the updates.")] }
    return lines.joined(separator: "\n")
}

func refreshPlugins() -> (ok: Bool, recap: String) {
    let market = run("/bin/zsh", ["-lc", "claude plugin marketplace update"])
    let before = userPlugins()
    var failed: [String: String] = [:]
    for plugin in before.keys.sorted() {
        let r = run("/bin/zsh", ["-lc", "claude plugin update \(shq(plugin)) --scope user"])
        if !r.ok { failed[plugin] = lastLine(r.out) }
    }
    return (market.ok && failed.isEmpty, pluginsRecap(market: market, before: before, after: userPlugins(), failed: failed))
}

func recentProjects() -> [String] {
    var seen = Set<String>()
    return readTail(claudeDir.appendingPathComponent("history.jsonl"), bytes: 400_000).reversed()
        .compactMap { $0["project"] as? String }
        .filter { !$0.contains("-worktrees/") && seen.insert($0).inserted && FileManager.default.fileExists(atPath: $0 + "/.git") }
}

func shq(_ s: String) -> String { "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'" }

func validBranch(_ b: String) -> Bool {
    !b.hasPrefix("-") && b.range(of: "^[A-Za-z0-9._/-]+$", options: .regularExpression) != nil
}

let routinesFile = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".config/work-overlay/routines.json")

var exampleRoutines: String {
    """
    [
      {
        "name": "\(t("Point du matin", "Morning recap"))",
        "at": "09:00",
        "days": ["mon", "tue", "wed", "thu", "fri"],
        "cwd": "~",
        "prompt": "\(t("Résume ce que j'ai fait hier dans mes dépôts git (commits, branches, changements non commités) et dis-moi ce qui reste en cours.", "Summarize what I did yesterday in my git repositories (commits, branches, uncommitted changes) and tell me what is still in progress."))"
      },
      {
        "name": "\(t("Branches à nettoyer", "Branches to clean up"))",
        "cwd": "~",
        "ui": "choices",
        "model": "haiku",
        "effort": "low",
        "prompt": "\(t("Dans mes dépôts git, trouve les branches locales déjà fusionnées. Pour chacune, propose la commande git qui la supprime.", "In my git repositories, find the local branches that are already merged. For each one, suggest the git command that deletes it."))"
      }
    ]

    """
}

let choicesInstruction = """


Run without asking anything and change nothing. Return what you would propose as `choices`: \
`section` is a short heading that groups choices, `label` one line naming the item, `detail` an \
optional short note, and `launch` the Claude sessions to open if the user picks it, each with the \
folder (`cwd`) and the prompt to run there (a skill such as `/name args`, or plain text). An item \
with nothing to run has an empty `launch`.
"""

let choicesSchema = #"{"type":"object","properties":{"choices":{"type":"array","items":{"type":"object","properties":{"section":{"type":"string"},"label":{"type":"string"},"detail":{"type":"string"},"launch":{"type":"array","items":{"type":"object","properties":{"cwd":{"type":"string"},"prompt":{"type":"string"}},"required":["cwd","prompt"]}}},"required":["section","label","launch"]}}},"required":["choices"]}"#

struct Choice {
    let section: String
    let label: String
    let detail: String
    let launch: [(cwd: String, prompt: String)]
}

func parseChoices(_ data: Data) -> (choices: [Choice]?, error: String) {
    guard let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
        return (nil, shorten(String(decoding: data, as: UTF8.self), 200))
    }
    guard (o["is_error"] as? Bool) != true,
          let list = (o["structured_output"] as? [String: Any])?["choices"] as? [[String: Any]] else {
        return (nil, shorten(o["result"] as? String ?? t("réponse sans choix", "answer without choices"), 200))
    }
    return (list.map { c in
        Choice(section: c["section"] as? String ?? "", label: c["label"] as? String ?? "", detail: c["detail"] as? String ?? "",
               launch: (c["launch"] as? [[String: Any]] ?? []).compactMap { l in
                   guard let cwd = l["cwd"] as? String, let prompt = l["prompt"] as? String else { return nil }
                   return (cwd, prompt)
               })
    }, "")
}

struct Routine {
    let name: String
    let at: String
    let days: [String]
    let cwd: String
    let prompt: String
    var ui = ""
    var allowedTools: [String] = []
    var model = ""
    var effort = ""
    var permissionMode = ""
    var open = ""
}

func parseRoutines(_ data: Data) -> [Routine] {
    guard let list = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]] else { return [] }
    return list.compactMap { r in
        guard let name = r["name"] as? String, let prompt = r["prompt"] as? String else { return nil }
        return Routine(name: name, at: r["at"] as? String ?? "", days: (r["days"] as? [String] ?? []).map { $0.lowercased() },
                       cwd: r["cwd"] as? String ?? "~", prompt: prompt,
                       ui: r["ui"] as? String ?? "", allowedTools: r["allowedTools"] as? [String] ?? [],
                       model: r["model"] as? String ?? "", effort: r["effort"] as? String ?? "",
                       permissionMode: r["permissionMode"] as? String ?? "", open: r["open"] as? String ?? "")
    }
}

func loadRoutines() -> [Routine] {
    (try? Data(contentsOf: routinesFile)).map(parseRoutines) ?? []
}

func dayKey(_ d: Date) -> String {
    ISO8601DateFormatter.string(from: d, timeZone: .current, formatOptions: [.withFullDate])
}

// Due once a day, from its time on: a Mac opened after the time still gets it that day.
func routineDue(_ r: Routine, now: Date, lastRun: String?) -> Bool {
    let parts = r.at.split(separator: ":").compactMap { Int($0) }
    guard parts.count == 2, lastRun != dayKey(now) else { return false }
    let c = Calendar(identifier: .gregorian).dateComponents(in: .current, from: now)
    let day = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"][(c.weekday ?? 1) - 1]
    guard r.days.isEmpty || r.days.contains(day) else { return false }
    return (c.hour ?? 0) * 60 + (c.minute ?? 0) >= parts[0] * 60 + parts[1]
}

func expandHome(_ path: String) -> String {
    path.hasPrefix("~") ? NSHomeDirectory() + path.dropFirst() : path
}

// Where a Claude session opens: a terminal runs the whole script; VS Code and the desktop app only
// get the folder and the prompt, prefilled, so the model flags and the final push are not applied.
let launchTargets = ["terminal", "iterm", "vscode", "desktop", "herdr"]

func launchTargetLabel(_ target: String) -> String {
    switch target {
    case "iterm": return "iTerm2"
    case "vscode": return "VS Code"
    case "desktop": return t("Claude (app de bureau)", "Claude (desktop app)")
    case "herdr": return "herdr"
    default: return "Terminal"
    }
}

// herdr installs into one of these; the app's own PATH lacks the shell's, so look there too.
func herdrInstalled() -> Bool {
    let home = NSHomeDirectory()
    let dirs = (ProcessInfo.processInfo.environment["PATH"] ?? "").split(separator: ":").map(String.init)
        + ["/opt/homebrew/bin", "/usr/local/bin", home + "/.local/bin", home + "/.cargo/bin", home + "/bin"]
    return dirs.contains { FileManager.default.isExecutableFile(atPath: $0 + "/herdr") }
}

// The targets this Mac can open: the terminal always, the others when their app is installed.
func availableLaunchTargets() -> [String] {
    launchTargets.filter { target in
        switch target {
        case "iterm": return NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.googlecode.iterm2") != nil
        case "vscode": return ["com.microsoft.VSCode", "com.microsoft.VSCodeInsiders"].contains { NSWorkspace.shared.urlForApplication(withBundleIdentifier: $0) != nil }
        case "desktop": return desktopOpenURL(dir: "/", prompt: "").flatMap { NSWorkspace.shared.urlForApplication(toOpen: $0) } != nil
        case "herdr": return herdrInstalled()
        default: return true
        }
    }
}

func defaultLaunchTarget(_ available: [String] = availableLaunchTargets()) -> String {
    // Before there was a choice, iTerm was used whenever it was installed.
    let saved = UserDefaults.standard.string(forKey: "launchTarget") ?? "iterm"
    return available.contains(saved) ? saved : "terminal"
}

struct LaunchRequest {
    var dir: String
    var prompt: String
    var branch = ""
    var worktree = false
    var push = false
    var flags = ""
}

func claudeRequest(cwd: String, prompt: String, model: String = "", effort: String = "", permissionMode: String = "") -> LaunchRequest {
    LaunchRequest(dir: expandHome(cwd), prompt: prompt,
                  flags: (model.isEmpty ? "" : " --model \(shq(model))") + (effort.isEmpty ? "" : " --effort \(shq(effort))")
                      + (permissionMode.isEmpty ? "" : " --permission-mode \(shq(permissionMode))"))
}

// prepOnly: switch the branch or create the worktree, then print the folder Claude should open in.
func launchScript(_ r: LaunchRequest, prepOnly: Bool = false) -> String {
    var lines = ["#!/bin/zsh", "cd \(shq(r.dir)) || exit 1"]
    if !r.branch.isEmpty && r.worktree {
        let wt = shq(r.dir + "-worktrees/" + r.branch.replacingOccurrences(of: "/", with: "-"))
        lines.append("[ -d \(wt) ] || git worktree add \(wt) \(shq(r.branch)) 2>/dev/null || git worktree add -b \(shq(r.branch)) \(wt) || exit 1")
        lines.append("cd \(wt) || exit 1")
    } else if !r.branch.isEmpty {
        lines.append("git switch \(shq(r.branch)) 2>/dev/null || git switch -c \(shq(r.branch)) || exit 1")
    }
    if prepOnly { return (lines + ["pwd"]).joined(separator: "\n") + "\n" }
    lines.append("claude" + (r.prompt.isEmpty ? "" : " " + shq(r.prompt)) + r.flags)
    if r.push && !r.branch.isEmpty { lines.append("git push -u origin \(shq(r.branch))") }
    return lines.joined(separator: "\n") + "\n"
}

func queryValue(_ s: String) -> String {
    s.addingPercentEncoding(withAllowedCharacters: CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")) ?? ""
}

func vscodeOpenURL(prompt: String, insiders: Bool = false) -> URL? {
    URL(string: "\(insiders ? "vscode-insiders" : "vscode")://anthropic.claude-code/open" + (prompt.isEmpty ? "" : "?prompt=" + queryValue(prompt)))
}

func desktopOpenURL(dir: String, prompt: String) -> URL? {
    URL(string: "claude://code/new?folder=" + queryValue(dir) + (prompt.isEmpty ? "" : "&q=" + queryValue(prompt)))
}

// The folder the dialogs preselect: the default folder when set, else the last one used.
func orderFolders(_ repos: [String], defaultFolder: String?, last: String?, exists: (String) -> Bool) -> [String] {
    var list = repos
    if let d = defaultFolder, exists(d) {
        list.removeAll { $0 == d }
        list.insert(d, at: 0)
    } else if let last, let i = list.firstIndex(of: last) {
        list.insert(list.remove(at: i), at: 0)
    }
    return list
}

func herdrPaneId(_ out: String) -> String? {
    let o = try? JSONSerialization.jsonObject(with: Data(out.utf8)) as? [String: Any]
    return ((o?["result"] as? [String: Any])?["root_pane"] as? [String: Any])?["pane_id"] as? String
}

func appleScriptString(_ s: String) -> String {
    "\"" + s.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"") + "\""
}

// One iTerm window, one tab per script.
func itermTabsScript(_ files: [String]) -> String {
    var lines = ["tell application \"iTerm\"", "activate"]
    for (i, f) in files.enumerated() {
        lines.append(i == 0 ? "set w to (create window with default profile)" : "tell w to create tab with default profile")
        lines.append("tell current session of w to write text \(appleScriptString(shq(f)))")
    }
    return (lines + ["end tell"]).joined(separator: "\n")
}

// Run in a login shell so `claude` is on the PATH, as in a terminal.
func choicesCommand(_ r: Routine) -> String {
    "cd \(shq(expandHome(r.cwd))) && claude -p \(shq(r.prompt + choicesInstruction)) --output-format json --json-schema \(shq(choicesSchema))"
        + (r.allowedTools.isEmpty ? "" : " --allowedTools " + r.allowedTools.map(shq).joined(separator: " "))
        + (r.model.isEmpty ? "" : " --model \(shq(r.model))") + (r.effort.isEmpty ? "" : " --effort \(shq(r.effort))")
}

struct Worktree {
    let repo: String
    let dir: String
    let branch: String
    let state: String
}

func parseWorktrees(_ text: String) -> [Worktree] {
    text.split(separator: "\n").compactMap { line in
        let f = line.split(separator: "\t", omittingEmptySubsequences: false).map(String.init)
        return f.count == 4 ? Worktree(repo: f[0], dir: f[1], branch: f[2], state: f[3]) : nil
    }
}

func worktreeStateLabel(_ state: String) -> String {
    if state.hasPrefix("merged") { return t("fusionnée", "merged") }
    if state == "kept: local changes" { return t("changements non commités", "uncommitted changes") }
    if state == "kept: detached HEAD" { return t("HEAD détachée", "detached HEAD") }
    return t("non fusionnée", "not merged")
}

func run(_ tool: String, _ args: [String]) -> (ok: Bool, out: String) {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: tool)
    p.arguments = args
    let pipe = Pipe()
    p.standardOutput = pipe
    p.standardError = pipe
    guard (try? p.run()) != nil else { return (false, "") }
    let data = pipe.fileHandleForReading.readDataToEndOfFile()
    p.waitUntilExit()
    return (p.terminationStatus == 0, String(decoding: data, as: UTF8.self))
}

func ownerApp(_ pid: pid_t) -> NSRunningApplication? {
    var p = pid
    while p > 1 {
        if let a = NSRunningApplication(processIdentifier: p), a.activationPolicy == .regular { return a }
        var info = proc_bsdinfo()
        guard proc_pidinfo(p, PROC_PIDTBSDINFO, 0, &info, Int32(MemoryLayout<proc_bsdinfo>.size)) > 0 else { return nil }
        p = pid_t(info.pbi_ppid)
    }
    return nil
}

// ponytail: VS Code gets the window of the session's folder, plus the session's own tab when it runs
// in the Claude extension; other apps are only brought to front (not the exact tab), per-terminal
// AppleScript by tty if that matters.
@discardableResult
func focusSession(_ s: SessionRow) -> Bool {
    guard let app = ownerApp(s.pid) else { return false }
    if let bundle = app.bundleURL, let id = app.bundleIdentifier, id.hasPrefix("com.microsoft.VSCode") {
        let config = NSWorkspace.OpenConfiguration()
        NSWorkspace.shared.open([URL(fileURLWithPath: s.cwd)], withApplicationAt: bundle, configuration: config) { _, _ in
            let scheme = id.hasSuffix("Insiders") ? "vscode-insiders" : "vscode"
            guard s.inExtension, let link = URL(string: "\(scheme)://anthropic.claude-code/open?session=\(s.sessionId)") else { return }
            // The link goes to whichever VS Code window is frontmost, so let the folder's window get there first.
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) {
                NSWorkspace.shared.open([link], withApplicationAt: bundle, configuration: config)
            }
        }
    } else {
        app.activate(options: [.activateAllWindows])
    }
    return true
}

func quotaLevel(_ pct: Double) -> Int { pct >= 95 ? 95 : pct >= 80 ? 80 : 0 }

// ponytail: osascript notification (shown under Script Editor, no permission setup);
// UNUserNotificationCenter if it needs its own icon or actions.
func notify(_ title: String, _ text: String) {
    func q(_ s: String) -> String { "\"" + s.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"") + "\"" }
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
    p.arguments = ["-e", "display notification \(q(text)) with title \(q(title)) sound name \"Glass\""]
    try? p.run()
}

func fmtTokens(_ n: Int) -> String {
    if n >= 1_000_000 { return String(format: "%.1fM", Double(n) / 1_000_000) }
    if n >= 1_000 { return String(format: "%.0fk", Double(n) / 1_000) }
    return "\(n)"
}

func fmtAge(_ d: Date, _ now: Date) -> String {
    let s = Int(max(0, now.timeIntervalSince(d)))
    if s < 60 { return "\(s)s" }
    if s < 3600 { return "\(s / 60) min" }
    if s < 48 * 3600 { return "\(s / 3600) h" }
    return "\(s / 86400) \(t("j", "d"))"
}

func fmtReset(_ d: Date?, _ now: Date) -> String {
    guard let d else { return "" }
    let s = Int(max(0, d.timeIntervalSince(now)))
    let h = s / 3600, m = (s % 3600) / 60
    if h >= 24 { return "↻ \(h / 24)\(t("j", "d")) \(h % 24)h" }
    return h > 0 ? "↻ \(h)h\(String(format: "%02d", m))" : "↻ \(m) min"
}

func quotaColor(_ p: Double) -> Color {
    p >= 90 ? .red : p >= 70 ? .orange : .green
}

func statusColor(_ s: String) -> Color {
    switch s {
    case "busy": return .green
    case "idle": return .gray
    default: return .orange
    }
}

let idleAfter: TimeInterval = 3600

// Claude Code marks a session idle as soon as its main thread hands back, even while a background subagent works.
func sessionStatus(_ raw: String, agents: [AgentRow]) -> String {
    ["idle", "?"].contains(raw) && agents.contains(where: \.running) ? "busy" : raw
}

// Sessions waiting for nothing: not working, and no activity for an hour.
func idleSessions(_ sessions: [SessionRow], now: Date) -> [SessionRow] {
    sessions.filter { $0.status != "busy" && now.timeIntervalSince($0.updated) > idleAfter }
}

func statusLabel(_ s: String) -> String {
    switch s {
    case "busy": return t("travaille", "working")
    case "idle": return t("en attente", "waiting")
    default: return s
    }
}

final class DraggableEffectView: NSVisualEffectView {
    override var mouseDownCanMoveWindow: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func mouseDown(with event: NSEvent) {
        window?.performDrag(with: event)
    }
}

struct VisualEffect: NSViewRepresentable {
    func makeNSView(context: Context) -> NSVisualEffectView {
        let v = DraggableEffectView()
        v.material = .hudWindow
        v.blendingMode = .behindWindow
        v.state = .active
        return v
    }
    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {}
}

struct PulseDot: View {
    let color: Color
    let pulsing: Bool
    @State private var on = false
    var body: some View {
        Circle()
            .fill(color)
            .frame(width: 8, height: 8)
            .opacity(pulsing && on ? 0.35 : 1)
            .animation(pulsing ? .easeInOut(duration: 0.8).repeatForever(autoreverses: true) : .default, value: on)
            .onAppear { on = true }
    }
}

let placeholderQuotas = [QuotaRow(id: "five_hour", label: "", pct: -1, resetsAt: nil),
                         QuotaRow(id: "seven_day", label: "", pct: -1, resetsAt: nil)]

struct LoadingRow: View {
    let text: String
    var body: some View {
        HStack(spacing: 6) {
            ProgressView().controlSize(.small).scaleEffect(0.7).frame(width: 12, height: 12)
            Text(text).font(.system(size: 11)).foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity)
    }
}

// The weekly gauges are split in fifths (20 % each) by thin dark marks.
let quotaSplits = 5
let splitOpacity = 0.35
let splitWidth: CGFloat = 2
func splitsQuota(_ q: QuotaRow) -> Bool { q.id.hasPrefix("seven_day") }

// Each fifth of a weekly gauge is one weekday (Monday to Friday) of the quota's week, the reset day being the first.
// A weekend keeps the section of the weekday before it, or Monday's when the week starts on a weekend.
func workdaySection(_ resetsAt: Date?, now: Date, calendar cal: Calendar = .current) -> Int? {
    guard let reset = resetsAt, now < reset, let start = cal.date(byAdding: .day, value: -7, to: reset), now >= start else { return nil }
    let today = cal.startOfDay(for: now)
    var day = cal.startOfDay(for: start), workdays = 0
    while day <= today {
        if ![1, 7].contains(cal.component(.weekday, from: day)) { workdays += 1 }
        guard let next = cal.date(byAdding: .day, value: 1, to: day) else { break }
        day = next
    }
    return min(max(workdays, 1), quotaSplits) - 1
}

// The weekly pace: 0 while the quota stays under today's share (20 % a weekday), 1 in the last quarter of today's
// 20 %, 2 once past it.
func paceLevel(_ pct: Double, section k: Int) -> Int {
    let budget = Double(k + 1) * 100 / Double(quotaSplits)
    return pct > budget ? 2 : pct > budget - 25 / Double(quotaSplits) ? 1 : 0
}

func dayMarkerColor(_ pct: Double, section k: Int) -> Color {
    pct < 0 ? Color.white.opacity(0.85) : [Color.green, .orange, .red][paceLevel(pct, section: k)]
}

// A small triangle whose tip is at `tip`, pointing towards `angle` (radians, y down).
func dayMarker(tip: CGPoint, angle: Double) -> Path {
    let back = CGPoint(x: tip.x - 4 * cos(angle), y: tip.y - 4 * sin(angle))
    let side = CGPoint(x: -3.5 * sin(angle), y: 3.5 * cos(angle))
    return Path { p in
        p.addLines([tip, CGPoint(x: back.x + side.x, y: back.y + side.y), CGPoint(x: back.x - side.x, y: back.y - side.y)])
        p.closeSubpath()
    }
}

// Today's marker above a weekly gauge of this width, pointing down to it.
func barDayMarker(section k: Int, width: CGFloat) -> Path {
    let x: CGFloat = width * (CGFloat(k) + 0.5) / CGFloat(quotaSplits)
    return dayMarker(tip: CGPoint(x: x, y: -0.5), angle: Double.pi / 2)
}

func caffeinateHelp(_ on: Bool) -> String {
    on ? t("Écran maintenu allumé : cliquez pour arrêter caffeinate -d", "Screen kept on: click to stop caffeinate -d")
        : t("Lancer caffeinate -d (s'arrête avec l'overlay)", "Start caffeinate -d (stops with the overlay)")
}

struct QuotaBar: View {
    let q: QuotaRow
    let now: Date
    var loading = false
    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack {
                Text(quotaLabel(q)).font(.system(size: 11, weight: .medium))
                Spacer()
                Text(q.pct < 0 ? "– %" : "\(Int(q.pct.rounded())) %").font(.system(size: 11, weight: .semibold)).monospacedDigit()
                if loading, q.pct < 0 {
                    ProgressView().controlSize(.small).scaleEffect(0.6).frame(width: 12, height: 12)
                } else {
                    Text(fmtReset(q.resetsAt, now)).font(.system(size: 10)).foregroundStyle(.secondary).monospacedDigit()
                }
            }
            GeometryReader { g in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.white.opacity(0.12))
                    if q.pct >= 0 {
                        Capsule().fill(quotaColor(q.pct)).frame(width: g.size.width * min(1, q.pct / 100))
                    }
                    if splitsQuota(q) {
                        ForEach(1..<quotaSplits, id: \.self) { k in
                            Rectangle().fill(Color.black.opacity(splitOpacity))
                                .frame(width: splitWidth)
                                .offset(x: g.size.width * CGFloat(k) / CGFloat(quotaSplits) - splitWidth / 2)
                        }
                        if let k = workdaySection(q.resetsAt, now: now) {
                            barDayMarker(section: k, width: g.size.width)
                                .fill(dayMarkerColor(q.pct, section: k))
                        }
                    }
                }
            }
            .frame(height: 5)
        }
    }
}

struct CaffeinateRow: View {
    let on: Bool
    let toggle: () -> Void
    let newSession: () -> Void
    var body: some View {
        HStack(spacing: 8) {
            Button(action: newSession) {
                HStack(spacing: 5) {
                    Image(systemName: "plus").font(.system(size: 12))
                    Text(t("Nouvelle session", "New session")).font(.system(size: 12, weight: .medium))
                        .lineLimit(1).truncationMode(.tail)
                }
                .padding(.horizontal, 10).padding(.vertical, 6)
                .frame(maxWidth: .infinity)
                .background(Capsule().fill(Color.white.opacity(0.08)))
                .contentShape(Capsule())
            }
            .buttonStyle(.plain)
            .foregroundStyle(Color.primary)
            .help(t("Ouvrir Claude Code dans un dossier", "Open Claude Code in a folder"))
            Button(action: toggle) {
                HStack(spacing: 5) {
                    Image(systemName: on ? "cup.and.saucer.fill" : "cup.and.saucer").font(.system(size: 12))
                    Text(on ? t("Écran maintenu allumé", "Screen kept on") : t("Garder l'écran allumé", "Keep the screen on")).font(.system(size: 12, weight: .medium))
                        .lineLimit(1).truncationMode(.tail)
                }
                .padding(.horizontal, 10).padding(.vertical, 6)
                .frame(maxWidth: .infinity)
                .background(Capsule().fill(on ? Color.orange.opacity(0.3) : Color.white.opacity(0.08)))
                .contentShape(Capsule())
            }
            .buttonStyle(.plain)
            .foregroundStyle(on ? Color.orange : Color.primary)
            .help(caffeinateHelp(on))
        }
    }
}

struct SessionHeader: View {
    let s: SessionRow
    let now: Date
    let onStop: (SessionRow) -> Void
    var body: some View {
        HStack(spacing: 6) {
            PulseDot(color: statusColor(s.status), pulsing: s.status == "busy")
            Text(s.project).font(.system(size: 12, weight: .semibold)).lineLimit(1)
            Text(statusLabel(s.status)).font(.system(size: 10)).foregroundStyle(statusColor(s.status))
            Spacer()
            if s.context > 0 { ContextRing(tokens: s.context, limit: s.contextLimit) }
            Text(fmtTokens(s.tokens5h)).font(.system(size: 10)).foregroundStyle(.secondary).monospacedDigit()
            Text(fmtAge(s.updated, now)).font(.system(size: 10)).foregroundStyle(.secondary).monospacedDigit()
            Button { onStop(s) } label: {
                Image(systemName: "stop.circle").font(.system(size: 12))
            }
            .buttonStyle(.plain)
            .foregroundStyle(.secondary)
            .help(t("Arrêter cette session", "Stop this session"))
        }
    }
}

struct GitLine: View {
    let g: GitInfo
    var pr: PRInfo? = nil
    var body: some View {
        HStack(spacing: 5) {
            Image(systemName: "arrow.triangle.branch").font(.system(size: 9))
            Text(g.branch).lineLimit(1).truncationMode(.middle)
            if g.files > 0 { Text("· " + fmtFiles(g.files)).fixedSize() }
            if g.added > 0 { Text("+\(g.added)").foregroundStyle(Color.green).fixedSize() }
            if g.removed > 0 { Text("−\(g.removed)").foregroundStyle(Color.red).fixedSize() }
            if let pr { PRBadge(pr: pr) }
        }
        .font(.system(size: 10)).foregroundStyle(.secondary).monospacedDigit()
    }
}

// How full the context is, as a ring that fills clockwise from the top; the token count when the
// compaction threshold of the model is not known.
struct ContextRing: View {
    let tokens: Int
    let limit: Int?
    var body: some View {
        Group {
            if let limit, limit > 0 {
                let level = contextLevel(tokens, limit)
                ZStack {
                    Circle().stroke(Color.white.opacity(0.18), lineWidth: 1.8)
                    Circle().trim(from: 0, to: min(1, Double(tokens) / Double(limit)))
                        .stroke(level == 2 ? Color.red : level == 1 ? Color.orange : Color.white.opacity(0.7),
                                style: StrokeStyle(lineWidth: 1.8, lineCap: .round))
                        .rotationEffect(.degrees(-90))
                }
                .frame(width: 9, height: 9)
                .padding(.horizontal, 1)
                .contentShape(Rectangle())
            } else {
                Text("ctx " + fmtTokens(tokens)).font(.system(size: 10)).foregroundStyle(.secondary).monospacedDigit()
            }
        }
        .help((limit == nil ? "" : contextLabel(tokens, limit) + " — ") + contextHelp(tokens, limit))
    }
}

struct PRBadge: View {
    let pr: PRInfo
    var body: some View {
        Button {
            if let url = URL(string: pr.url) { NSWorkspace.shared.open(url) }
        } label: {
            HStack(spacing: 4) {
                Image(systemName: "arrow.triangle.pull").font(.system(size: 9))
                Text("#\(pr.number)")
                if pr.state == "MERGED" {
                    Text(t("fusionnée", "merged")).foregroundStyle(Color.purple)
                } else if pr.state == "CLOSED" {
                    Text(t("fermée", "closed"))
                } else {
                    if pr.draft { Text(t("brouillon", "draft")) }
                    if !pr.checks.isEmpty {
                        Text(prChecksLabel(pr.checks))
                            .foregroundStyle(pr.checks == "pass" ? Color.green : pr.checks == "fail" ? Color.red : Color.orange)
                    }
                    if !prReviewLabel(pr.review).isEmpty {
                        Text(prReviewLabel(pr.review))
                            .foregroundStyle(pr.review == "APPROVED" ? Color.green : pr.review == "CHANGES_REQUESTED" ? Color.orange : Color.secondary)
                    }
                }
            }
            .fixedSize()
            .padding(.horizontal, 5).padding(.vertical, 1)
            .background(Capsule().fill(Color.white.opacity(0.08)))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .help(prHelp(pr))
    }
}

struct SessionView: View {
    let s: SessionRow
    let now: Date
    let onStop: (SessionRow) -> Void
    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            SessionHeader(s: s, now: now, onStop: onStop)
            if let g = s.git { GitLine(g: g, pr: s.pr) }
            if !s.title.isEmpty {
                Text(s.title).font(.system(size: 12, weight: .medium)).lineLimit(1)
            }
            if !s.activity.isEmpty {
                Text(s.activity).font(.system(size: 11)).foregroundStyle(.secondary).lineLimit(2)
            }
            ForEach(s.agents) { a in
                HStack(alignment: .top, spacing: 6) {
                    Text("↳").font(.system(size: 11)).foregroundStyle(.secondary)
                    VStack(alignment: .leading, spacing: 1) {
                        HStack(spacing: 5) {
                            PulseDot(color: a.running ? .blue : .gray, pulsing: a.running)
                            Text(a.label).font(.system(size: 11, weight: .medium)).lineLimit(1)
                            Spacer()
                            Text(a.kind).font(.system(size: 9)).foregroundStyle(.secondary).lineLimit(1)
                        }
                        if !a.activity.isEmpty {
                            Text(a.activity).font(.system(size: 10)).foregroundStyle(.secondary).lineLimit(1)
                        }
                    }
                }
                .padding(.leading, 6)
            }
        }
        .padding(8)
        .background(RoundedRectangle(cornerRadius: 8).fill(Color.white.opacity(0.06)))
        .contentShape(Rectangle())
        .onTapGesture { focusSession(s) }
        .help(t("Cliquer pour afficher la fenêtre de cette session", "Click to show this session's window"))
    }
}

let compactSessions = 3
let detailedSessions = 5

// The detailed cards: past detailedSessions, a scroll view as tall as the first ones, with a thin
// scroller of its own (the system one is too wide on the cards). Sizes are read with onGeometryChange:
// preferences set inside a ScrollView do not reach outside it.
struct SessionCards: View {
    let sessions: [SessionRow]
    let now: Date
    let spacing: CGFloat
    let onStop: (SessionRow) -> Void
    @State private var heights: [String: CGFloat] = [:]
    @State private var content: CGRect = .zero
    var body: some View {
        if sessions.count <= detailedSessions {
            cards
        } else {
            let first = sessions.prefix(detailedSessions).map { heights[$0.id] ?? 80 }
            let visible = first.reduce(0, +) + spacing * CGFloat(first.count - 1)
            ScrollView(.vertical) {
                cards.onGeometryChange(for: CGRect.self, of: { $0.frame(in: .named("cards")) }) { content = $0 }
            }
            .scrollIndicators(.never)
            .coordinateSpace(name: "cards")
            .frame(height: visible)
            .overlay(alignment: .topTrailing) {
                if content.height > visible {
                    let thumb = max(24, visible * visible / content.height)
                    let progress = min(1, max(0, -content.minY / (content.height - visible)))
                    Capsule().fill(Color.white.opacity(0.35))
                        .frame(width: 3, height: thumb)
                        .offset(x: 3, y: progress * (visible - thumb))
                        .allowsHitTesting(false)
                }
            }
        }
    }

    var cards: some View {
        VStack(spacing: spacing) {
            ForEach(sessions) { s in
                SessionView(s: s, now: now, onStop: onStop)
                    .onGeometryChange(for: CGFloat.self, of: { $0.size.height }) { h in
                        guard heights[s.id] != h else { return }
                        heights[s.id] = h
                        (NSApp.delegate as? AppDelegate)?.relayout()
                    }
            }
        }
    }
}

struct SessionLine: View {
    let s: SessionRow
    let now: Date
    let onStop: (SessionRow) -> Void
    var body: some View {
        SessionHeader(s: s, now: now, onStop: onStop)
            .padding(.horizontal, 8).padding(.vertical, 5)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color.white.opacity(0.06)))
            .contentShape(Rectangle())
            .onTapGesture { focusSession(s) }
            .help(s.title.isEmpty ? t("Cliquer pour afficher la fenêtre de cette session", "Click to show this session's window") : s.title)
    }
}

struct OverlayView: View {
    @ObservedObject var store: Store
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                PulseDot(color: store.sessions.contains { $0.status == "busy" } ? .green : .gray,
                         pulsing: store.sessions.contains { $0.status == "busy" })
                Text("Claude").font(.system(size: 13, weight: .bold))
                if store.collapsed {
                    Button { store.toggleCaffeinate?() } label: {
                        Image(systemName: store.caffeinated ? "cup.and.saucer.fill" : "cup.and.saucer").font(.system(size: 10))
                            .foregroundStyle(store.caffeinated ? Color.orange : Color.secondary)
                            .frame(width: 18, height: 18).contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help(caffeinateHelp(store.caffeinated))
                }
                if store.collapsed, let q = store.quotas.first {
                    Text("\(Int(q.pct.rounded())) %").font(.system(size: 11, weight: .semibold)).foregroundStyle(quotaColor(q.pct))
                    Text("· \(store.sessions.filter { $0.status == "busy" }.count) \(t("actives", "active"))").font(.system(size: 11)).foregroundStyle(.secondary)
                }
                Spacer()
                Text("5h \(fmtTokens(store.tokens5h)) · \(t("jour", "day")) \(fmtTokens(store.tokensToday))")
                    .font(.system(size: 10)).foregroundStyle(.secondary).monospacedDigit()
                Button { (NSApp.delegate as? AppDelegate)?.showMenu() } label: {
                    Image(systemName: "ellipsis.circle").font(.system(size: 12, weight: .bold))
                        .frame(width: 24, height: 24).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("Menu")
                Button { store.collapsed.toggle() } label: {
                    Image(systemName: store.collapsed ? "chevron.down" : "chevron.up").font(.system(size: 12, weight: .bold))
                        .frame(width: 28, height: 24).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(store.collapsed ? t("Déplier", "Expand") : t("Réduire", "Collapse"))
            }
            .padding(.vertical, -4)
            .padding(.trailing, -6)
            if store.collapsed, store.sessionsLoading {
                LoadingRow(text: t("Chargement des sessions…", "Loading sessions…"))
            }
            if store.collapsed, !store.sessions.isEmpty {
                VStack(spacing: 4) {
                    ForEach(store.sessions.prefix(compactSessions)) {
                        SessionLine(s: $0, now: store.now, onStop: { store.stopSession?($0) })
                    }
                }
                if store.sessions.count > compactSessions {
                    let more = store.sessions.count - compactSessions
                    Button { store.collapsed = false } label: {
                        Text("+ \(more) session\(more > 1 ? "s" : "")")
                            .font(.system(size: 11, weight: .medium)).foregroundStyle(.secondary)
                            .padding(.horizontal, 8).padding(.vertical, 4)
                            .background(Capsule().fill(Color.white.opacity(0.06)))
                            .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .help(t("Déplier pour voir toutes les sessions", "Expand to see all sessions"))
                    .frame(maxWidth: .infinity)
                }
            }
            if !store.collapsed {
                if let err = store.quotaError {
                    Text(store.quotaUpdated.map { t("Quota d'il y a \(fmtAge($0, store.now))", "Quota from \(fmtAge($0, store.now)) ago") + " · \(err)" }
                         ?? t("Quota indisponible", "Quota unavailable") + " · \(err)")
                        .font(.system(size: 10)).foregroundStyle(.orange)
                }
                ForEach(store.quotas.isEmpty ? placeholderQuotas : store.quotas) { QuotaBar(q: $0, now: store.now, loading: store.quotasLoading) }
                CaffeinateRow(on: store.caffeinated, toggle: { store.toggleCaffeinate?() },
                              newSession: { (NSApp.delegate as? AppDelegate)?.newSession() })
                if store.sessionsLoading {
                    LoadingRow(text: t("Chargement des sessions…", "Loading sessions…"))
                } else if store.sessions.isEmpty {
                    Text(t("Aucune session Claude ouverte", "No Claude session open")).font(.system(size: 11)).foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity)
                }
                SessionCards(sessions: store.sessions, now: store.now, spacing: 8, onStop: { store.stopSession?($0) })
                let idle = idleSessions(store.sessions, now: store.now)
                if !idle.isEmpty {
                    Button { store.stopIdle?(idle) } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "xmark.circle").font(.system(size: 12))
                            Text(t("Fermer les sessions inactives depuis 1 h (\(idle.count))", "Close the sessions idle for 1 h (\(idle.count))"))
                                .font(.system(size: 12, weight: .medium)).lineLimit(1).truncationMode(.tail)
                        }
                        .padding(.horizontal, 10).padding(.vertical, 6)
                        .frame(maxWidth: .infinity)
                        .background(Capsule().fill(Color.white.opacity(0.08)))
                        .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .help(idle.map { "\($0.project) — \(fmtAge($0.updated, store.now))" }.joined(separator: "\n"))
                }
            }
        }
        .id(store.language)
        .padding(12)
        .frame(width: 360, alignment: .leading)
        .background(VisualEffect())
        .clipShape(RoundedRectangle(cornerRadius: 14))
        .overlay(RoundedRectangle(cornerRadius: 14).stroke(Color.white.opacity(0.12)))
    }
}

enum Mood: String, Equatable, CaseIterable { case working, alert, idle, sleeping }

// Alert when a session waits on us (shown in orange), even if another one works; then working, then asleep after 3 min of calm.
// A session without a status ("?") counts as resting: nothing says that it waits on us.
func mascotMood(_ sessions: [SessionRow], now: Date) -> Mood {
    if sessions.contains(where: { !["idle", "busy", "?"].contains($0.status) }) { return .alert }
    if sessions.contains(where: { $0.status == "busy" }) { return .working }
    if sessions.contains(where: { now.timeIntervalSince($0.updated) < 180 }) { return .idle }
    return .sleeping
}

// The session a click on the animal brings forward, in the order of mascotMood: the first one waiting
// on us, else the first one working; nil when all rest, and the click shows the menu.
func mascotClickTarget(_ sessions: [SessionRow]) -> SessionRow? {
    sessions.first(where: { !["idle", "busy", "?"].contains($0.status) }) ?? sessions.first(where: { $0.status == "busy" })
}

func moodLabel(_ m: Mood) -> String {
    switch m {
    case .working: return t("travaille", "working")
    case .alert: return t("t'attend", "waiting for you")
    case .idle: return t("au repos", "resting")
    case .sleeping: return t("dort", "asleep")
    }
}

func rgb(_ hex: UInt32) -> Color {
    Color(red: Double(hex >> 16 & 0xff) / 255, green: Double(hex >> 8 & 0xff) / 255, blue: Double(hex & 0xff) / 255)
}

let furOrange = rgb(0xD9823B), furDark = rgb(0x7B3F1E), furCream = rgb(0xF6DFB8), inkBlue = rgb(0x1B2230)
let earPink = rgb(0xEFA77A), screenCyan = rgb(0x45D4FF)

func oval(_ cx: CGFloat, _ cy: CGFloat, _ rx: CGFloat, _ ry: CGFloat) -> Path {
    Path(ellipseIn: CGRect(x: cx - rx, y: cy - ry, width: 2 * rx, height: 2 * ry))
}

func inked(_ ctx: GraphicsContext, _ p: Path, _ fill: Color, _ line: CGFloat = 2, ink: Color = inkBlue) {
    ctx.fill(p, with: .color(fill))
    ctx.stroke(p, with: .color(ink), style: StrokeStyle(lineWidth: line, lineCap: .round, lineJoin: .round))
}

func streak(_ ctx: GraphicsContext, _ p: Path, _ color: Color, _ width: CGFloat) {
    ctx.stroke(p, with: .color(color), style: StrokeStyle(lineWidth: width, lineCap: .round))
}

func rotated(_ ctx: GraphicsContext, _ deg: Double, around p: CGPoint) -> GraphicsContext {
    var c = ctx
    c.translateBy(x: p.x, y: p.y)
    c.rotate(by: .degrees(deg))
    c.translateBy(x: -p.x, y: -p.y)
    return c
}

func frac(_ x: Double) -> Double { x - floor(x) }
func clamp01(_ x: Double) -> Double { min(1, max(0, x)) }

func blink(_ t: Double, every: Double = 3.7) -> Double {
    let p = t.truncatingRemainder(dividingBy: every)
    return p < 0.16 ? abs(p - 0.08) / 0.08 : 1
}

// Everything that moves, as numbers, so that two moods can blend into each other.
// headX / headY turn the face (-1 … 1), lookX / lookY move the pupils.
struct Pose {
    var bob = 0.0, squash = 0.0, tailBase = 0.0, tailTip = 0.0, tilt = 0.0, headX = 0.0, headY = 0.0
    var eyeOpen = 1.0, lookX = 0.0, lookY = 0.0, happy = 0.0, mouth = 0.0, ear = 0.0
    var tablet = 1.0, glow = 0.25, tap = 0.0, code = 0.0, night = 0.0, alert = 0.0, zzz = 0.0, wave = 0.0

    static let keys: [WritableKeyPath<Pose, Double>] = [\.bob, \.squash, \.tailBase, \.tailTip, \.tilt, \.headX, \.headY, \.eyeOpen, \.lookX, \.lookY,
                                                        \.happy, \.mouth, \.ear, \.tablet, \.glow, \.tap, \.code, \.night, \.alert, \.zzz, \.wave]
    static func mix(_ a: Pose, _ b: Pose, _ k: Double) -> Pose {
        var r = a
        for key in keys { r[keyPath: key] = a[keyPath: key] + (b[keyPath: key] - a[keyPath: key]) * k }
        return r
    }
}

let chartCycle = 2.4

func mascotPose(_ m: Mood, _ t: Double) -> Pose {
    var p = Pose()
    switch m {
    case .working:
        let beat = abs(sin(t * 5))
        let c = frac(t / chartCycle)
        p.bob = -beat * 1.6
        p.squash = (1 - beat) * 0.03
        p.tailBase = 4 * sin(t * 1.3)
        p.tailTip = 8 * sin(t * 1.3 - 0.8)
        p.tilt = 2 * sin(t * 2.5)
        p.headY = 0.7
        p.eyeOpen = blink(t, every: 4.3)
        p.lookY = 1.2
        p.happy = clamp01((c - 0.7) / 0.04) * clamp01((1 - c) / 0.04)
        p.tap = 1.4
        p.glow = 0.65 + 0.35 * sin(t * 4)
        p.code = 1
    case .alert:
        let hop = frac(t / 1.3)
        let air = hop < 0.35 ? sin(hop / 0.35 * .pi) : 0
        p.bob = -air * 6
        p.squash = hop >= 0.35 && hop < 0.47 ? 0.07 * sin((hop - 0.35) / 0.12 * .pi) : -air * 0.04
        p.tailBase = 9 * sin(t * 5.5)
        p.tailTip = 17 * sin(t * 5.5 - 1)
        p.tilt = 5 * sin(t * 4)
        p.headY = -0.5
        p.eyeOpen = blink(t)
        p.lookY = -1
        p.ear = 8 * sin(t * 14)
        p.mouth = 0.6
        p.tablet = 0
        p.glow = 0
        p.alert = 1
        p.wave = 1
    case .idle:
        let breathe = sin(t * 2.4)
        p.bob = breathe * 0.7
        p.squash = breathe * 0.012
        p.tailBase = 5 * sin(t * 1.1)
        p.tailTip = 10 * sin(t * 1.1 - 0.8)
        p.headX = 0.7 * sin(t * 0.45)
        p.lookX = 1.1 * sin(t * 0.45)
        p.tilt = 3 * sin(t * 0.45 + 0.3)
        p.eyeOpen = blink(t)
        let twitch = frac(t / 5.3)
        if twitch < 0.12 { p.ear = 14 * sin(twitch / 0.12 * .pi * 2) }
        let yawn = frac(t / 13)
        if yawn < 0.16 {
            let k = sin(yawn / 0.16 * .pi)
            p.mouth = k
            p.eyeOpen = min(p.eyeOpen, 1 - 0.85 * k)
            p.headY -= 0.5 * k
        }
    case .sleeping:
        let breathe = sin(t * 1.3)
        p.bob = 1 + breathe * 0.8
        p.squash = -breathe * 0.025
        p.tailBase = -4 + 2 * sin(t * 0.9)
        p.tailTip = -8 + 4 * sin(t * 0.9 - 0.6)
        p.tilt = 10 + 1.5 * breathe
        p.headY = 0.6
        p.eyeOpen = 0
        p.tablet = 0
        p.glow = 0
        p.night = 1
        p.zzz = 1
    }
    return p
}

// Keeps the pose of the previous mood for a short cross-fade when the mood changes.
final class MoodBlend {
    private var mood: Mood?
    private var start = Pose()
    private var last = Pose()
    private var since = -100.0
    func pose(_ m: Mood, _ t: Double) -> Pose {
        if mood != m {
            if mood != nil { start = last; since = t }
            mood = m
        }
        let k = clamp01((t - since) / 0.8)
        last = k >= 1 ? mascotPose(m, t) : Pose.mix(start, mascotPose(m, t), k * k * (3 - 2 * k))
        return last
    }

    private var mouse = CGPoint.zero
    private var movedAt = -100.0
    private var lastT = 0.0
    private var attention = 0.0, gazeX = 0.0, gazeY = 0.0

    // While the mouse moves (and for 4 s after), the chipmunk turns its head and its eyes to it; with always, as long
    // as it is awake (the cat).
    func follow(_ m: CGPoint, from c: CGPoint, t: Double, pose p: inout Pose, always: Bool = false) {
        if hypot(m.x - mouse.x, m.y - mouse.y) > 1 {
            mouse = m
            movedAt = t
        }
        let dt = min(0.1, max(0, t - lastT))
        lastT = t
        func ease(_ v: inout Double, _ target: Double, _ rate: Double) { v += (target - v) * min(1, dt * rate) }
        let dx = Double(m.x - c.x), dy = Double(c.y - m.y)
        let d = max(1, hypot(dx, dy))
        let reach = min(1, d / 90)
        ease(&attention, (always || t - movedAt < 4) && p.night < 0.5 ? 1 : 0, 3)
        ease(&gazeX, dx / d * reach, 8)
        ease(&gazeY, dy / d * reach, 8)
        p.headX += (gazeX - p.headX) * attention
        p.headY += (gazeY - p.headY) * attention
        p.lookX += (1.3 * gazeX - p.lookX) * attention
        p.lookY += (1.3 * gazeY - p.lookY) * attention
        p.tilt += (5 * gazeX - p.tilt) * attention
    }
}

func bezier(_ a: CGPoint, _ b: CGPoint, _ c: CGPoint, _ d: CGPoint, _ u: Double) -> CGPoint {
    let v = 1 - u
    return CGPoint(x: v * v * v * a.x + 3 * v * v * u * b.x + 3 * v * u * u * c.x + u * u * u * d.x,
                   y: v * v * v * a.y + 3 * v * v * u * b.y + 3 * v * u * u * c.y + u * u * u * d.y)
}

// The tail's centre line, from its root behind the body to the curled tip, bent more toward the tip.
func tailSpine(_ p: Pose) -> [CGPoint] {
    let root = CGPoint(x: 44, y: 92)
    let n = 56
    return (0...n).map { i in
        let s = Double(i) / Double(n)
        let q = s < 0.5
            ? bezier(root, CGPoint(x: 31, y: 92), CGPoint(x: 23, y: 81), CGPoint(x: 23, y: 67), s * 2)
            : bezier(CGPoint(x: 23, y: 67), CGPoint(x: 23, y: 57), CGPoint(x: 19, y: 50), CGPoint(x: 13, y: 47), s * 2 - 1)
        let a = (p.tailBase + (p.tailTip - p.tailBase) * s) * .pi / 180
        let dx = q.x - root.x, dy = q.y - root.y
        return CGPoint(x: root.x + dx * cos(a) - dy * sin(a), y: root.y + dx * sin(a) + dy * cos(a))
    }
}

// A band of the tail around its centre line: k = 1 is the whole tail, smaller k the stripes inside.
func tailBand(_ spine: [CGPoint], _ k: Double) -> Path {
    var left: [CGPoint] = [], right: [CGPoint] = []
    var tangent = 0.0
    for i in spine.indices {
        let s = Double(i) / Double(spine.count - 1)
        let a = spine[max(0, i - 1)], b = spine[min(spine.count - 1, i + 1)]
        let tx = b.x - a.x, ty = b.y - a.y, l = max(0.001, hypot(tx, ty))
        tangent = atan2(ty, tx)
        let w = k * (3 + 5 * sin(.pi * pow(s, 0.6)))
        left.append(CGPoint(x: spine[i].x - ty / l * w, y: spine[i].y + tx / l * w))
        right.append(CGPoint(x: spine[i].x + ty / l * w, y: spine[i].y - tx / l * w))
    }
    let tip = spine[spine.count - 1], r = k * 3
    var path = Path()
    path.addLines(left)
    for j in 1..<12 {
        let phi = tangent + .pi / 2 - .pi * Double(j) / 12
        path.addLine(to: CGPoint(x: tip.x + r * cos(phi), y: tip.y + r * sin(phi)))
    }
    for point in right.reversed() { path.addLine(to: point) }
    path.closeSubpath()
    return path
}

// Telula, a black tricolour miniature American shepherd: black coat with a dark outline on the sky, white blaze, muzzle and chest, tan eyebrows and cheeks, brown eyes, pink tongue.
let dogBlack = rgb(0x23242A), dogRim = rgb(0x666C80), dogSheen = rgb(0x454955), dogWhite = rgb(0xF4F1EA)
let dogEdge = rgb(0x0C0D10)
let dogTan = rgb(0xC47A3A), dogEye = rgb(0xA45A2A), dogInk = rgb(0x111216), tonguePink = rgb(0xEC7F93), boneCream = rgb(0xF3E6CC)

func pt(_ x: CGFloat, _ y: CGFloat) -> CGPoint { CGPoint(x: x, y: y) }

func quad(_ a: CGPoint, _ control: CGPoint, _ b: CGPoint) -> Path {
    Path { $0.move(to: a); $0.addQuadCurve(to: b, control: control) }
}

func polygon(_ points: [CGPoint]) -> Path {
    var path = Path()
    path.addLines(points)
    path.closeSubpath()
    return path
}

// Fills a black part of the dog and outlines it in near black: a soft line between two black parts, a clear one on the sky.
func rimmed(_ ctx: GraphicsContext, _ p: Path, _ fill: Color, _ line: CGFloat = 1.4) {
    ctx.fill(p, with: .color(fill))
    ctx.stroke(p, with: .color(dogEdge), style: StrokeStyle(lineWidth: line, lineCap: .round, lineJoin: .round))
}

// An oval whose edge is cut in small tufts of fur.
func furOval(_ cx: CGFloat, _ cy: CGFloat, _ rx: CGFloat, _ ry: CGFloat, tufts: Int, depth: CGFloat) -> Path {
    let n = tufts * 2
    return polygon((0..<n).map { i in
        let a = 2 * CGFloat.pi * CGFloat(i) / CGFloat(n)
        let r = 1 - depth * CGFloat(i % 2)
        return pt(cx + rx * r * cos(a), cy + ry * r * sin(a))
    })
}

// An almond eye, open by o (0 … 1).
func almond(_ cx: CGFloat, _ cy: CGFloat, _ o: CGFloat) -> Path {
    Path { e in
        e.move(to: pt(cx - 3.8, cy + 0.3))
        e.addCurve(to: pt(cx + 3.8, cy - 0.3), control1: pt(cx - 2.4, cy - 5.6 * o), control2: pt(cx + 2.4, cy - 5.6 * o))
        e.addCurve(to: pt(cx - 3.8, cy + 0.3), control1: pt(cx + 2.4, cy + 4.6 * o), control2: pt(cx - 2.4, cy + 4.6 * o))
        e.closeSubpath()
    }
}

// The weather behind Telula, from Open-Meteo (free, no key), for the city set in the Display menu.
struct WeatherNow: Equatable {
    var city = ""
    var kind: String
    var day: Bool
    var wind: Double
}

// The WMO weather code that Open-Meteo returns, as clear, partly, cloudy, fog, rain, snow or storm.
func weatherKind(_ code: Int) -> String {
    switch code {
    case 0: return "clear"
    case 1, 2: return "partly"
    case 45, 48: return "fog"
    case 71...77, 85, 86: return "snow"
    case 95...99: return "storm"
    case 51...67, 80...82: return "rain"
    default: return "cloudy"
    }
}

func weatherLabel(_ kind: String) -> String {
    switch kind {
    case "clear": return t("ensoleillé", "sunny")
    case "partly": return t("éclaircies", "partly cloudy")
    case "fog": return t("brouillard", "fog")
    case "rain": return t("pluie", "rain")
    case "snow": return t("neige", "snow")
    case "storm": return t("orage", "storm")
    default: return t("nuageux", "cloudy")
    }
}

// The weather now in that city: nil when it is not found (or the answer is refused or does not make sense), and
// answered false when Open-Meteo does not answer (network, rate limit, server error: worth trying again soon).
func fetchWeather(_ city: String, done: @escaping (_ weather: WeatherNow?, _ answered: Bool) -> Void) {
    func get(_ base: String, _ query: [String: String], _ next: @escaping (_ json: [String: Any]?, _ retry: Bool) -> Void) {
        var c = URLComponents(string: base)!
        c.queryItems = query.map { URLQueryItem(name: $0.key, value: $0.value) }
        var req = URLRequest(url: c.url!)
        req.timeoutInterval = 15
        URLSession.shared.dataTask(with: req) { data, resp, err in
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if err != nil || code == 0 || code == 429 || code >= 500 { return next(nil, true) }
            next((200..<300).contains(code) ? data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } : nil, false)
        }.resume()
    }
    get("https://geocoding-api.open-meteo.com/v1/search", ["name": city, "count": "1"]) { found, retry in
        if retry { return done(nil, false) }
        guard let place = (found?["results"] as? [[String: Any]])?.first,
              let lat = place["latitude"] as? Double, let lon = place["longitude"] as? Double else { return done(nil, true) }
        get("https://api.open-meteo.com/v1/forecast", ["latitude": "\(lat)", "longitude": "\(lon)", "current": "weather_code,is_day,wind_speed_10m"]) { o, retry in
            if retry { return done(nil, false) }
            guard let now = o?["current"] as? [String: Any], let code = now["weather_code"] as? Int else { return done(nil, true) }
            done(WeatherNow(city: city, kind: weatherKind(code), day: (now["is_day"] as? Int ?? 1) == 1, wind: now["wind_speed_10m"] as? Double ?? 0), true)
        }
    }
}

let skies: [String: (UInt32, UInt32)] = ["clear": (0x1F6FD0, 0x86C8F6), "partly": (0x2D78CF, 0x98CDF2), "cloudy": (0x6C7E92, 0xAEBBC8),
                                         "fog": (0x96A2AD, 0xC8CFD5), "rain": (0x4C5B6C, 0x8492A2), "snow": (0x8A9AAD, 0xD3DCE4), "storm": (0x2B3240, 0x586273)]
let seas: [String: (UInt32, UInt32)] = ["clear": (0x3F8AD2, 0x163F78), "partly": (0x3F8AD2, 0x163F78), "storm": (0x34495E, 0x141F2C)]
let clouds: [String: (Int, UInt32)] = ["clear": (1, 0xFFFFFF), "partly": (3, 0xFFFFFF), "cloudy": (5, 0xDCE2E8), "fog": (2, 0xDCE2E8),
                                       "rain": (5, 0x8C97A5), "snow": (4, 0xDCE2E8), "storm": (5, 0x5C6676)]

func mixHex(_ a: UInt32, _ b: UInt32, _ k: Double) -> Color {
    func c(_ h: UInt32, _ s: UInt32) -> Double { Double(h >> s & 0xff) / 255 }
    return Color(red: c(a, 16) + (c(b, 16) - c(a, 16)) * k, green: c(a, 8) + (c(b, 8) - c(a, 8)) * k, blue: c(a, 0) + (c(b, 0) - c(a, 0)) * k)
}

func segment(_ a: CGPoint, _ b: CGPoint) -> Path { Path { $0.move(to: a); $0.addLine(to: b) } }

// Telula's background, from the photos: the sky and the sea, with the weather of the chosen city (sunny without one).
// It gets dark at night there, and while Telula sleeps.
func drawSeaside(_ ctx: GraphicsContext, _ p: Pose, _ t: Double, _ weather: WeatherNow?) {
    let kind = weather?.kind ?? "clear"
    let wind = weather?.wind ?? 10
    let dark = max(p.night, weather.map { $0.day ? 0.0 : 1.0 } ?? 0)
    let calm = kind == "clear" || kind == "partly"

    let sky = skies[kind] ?? skies["clear"]!
    ctx.fill(Path(CGRect(x: 0, y: 0, width: 100, height: 64)),
             with: .linearGradient(Gradient(colors: [rgb(sky.0), rgb(sky.1)]), startPoint: pt(0, 0), endPoint: pt(0, 64)))
    let sea = seas[kind] ?? (0x4D6F8F, 0x1E3A58)
    ctx.fill(Path(CGRect(x: 0, y: 62, width: 100, height: 38)),
             with: .linearGradient(Gradient(colors: [rgb(sea.0), rgb(sea.1)]), startPoint: pt(0, 62), endPoint: pt(0, 100)))
    streak(ctx, segment(pt(0, 62.3), pt(100, 62.3)), rgb(0xCFE8FA).opacity(0.6), 0.8)
    let rough = 1 + min(2, wind / 25)
    for i in 0..<Int(9 * rough) {
        let y = 65 + Double((i * 7) % 30)
        let x = frac(t * 0.02 * rough + Double(i) * 0.37) * 120 - 10
        let w = 3 + Double(i % 3) * 2
        let a = (0.25 + 0.35 * (0.5 + 0.5 * sin(t * 2 + Double(i)))) * (1 - 0.6 * dark)
        streak(ctx, segment(pt(x, y), pt(x + w, y)), Color.white.opacity(a), 0.8)
    }

    let sunny = (1 - dark) * (calm ? 1 : 0)
    if sunny > 0.01 {
        var sun = ctx
        sun.opacity = sunny
        var halo = sun
        halo.addFilter(.blur(radius: 4))
        halo.fill(oval(24, 24, 12, 12), with: .color(rgb(0xFFF6CF).opacity(0.5)))
        for i in 0..<10 {
            let a = t * 0.25 + Double(i) / 10 * 2 * .pi
            streak(sun, segment(pt(24 + 9.5 * cos(a), 24 + 9.5 * sin(a)), pt(24 + 12.5 * cos(a), 24 + 12.5 * sin(a))), rgb(0xFFE9A0).opacity(0.8), 1.2)
        }
        sun.fill(oval(24, 24, 7, 7), with: .color(rgb(0xFFF1B8)))
        for i in 0..<5 {
            let y = 64 + Double(i) * 2.6
            let w = 5 - Double(i) * 0.6 + 1.2 * sin(t * 3 + Double(i) * 1.7)
            streak(sun, segment(pt(24 - w, y), pt(24 + w, y)), rgb(0xFFF1B8).opacity(0.55), 1)
        }
    }

    ctx.fill(Path(CGRect(x: 0, y: 0, width: 100, height: 100)), with: .color(rgb(0x070A18).opacity(0.8 * dark)))
    let nightSky = dark * (kind == "clear" ? 1 : kind == "partly" ? 0.7 : 0)
    if nightSky > 0.01 {
        for (i, s) in [(18.0, 30.0), (30, 12), (88, 40), (12, 48), (64, 8), (90, 60), (76, 14)].enumerated() {
            let r = 0.6 + 0.4 * Double(i % 3)
            ctx.fill(oval(s.0, s.1, r, r), with: .color(.white.opacity(nightSky * (0.35 + 0.65 * (0.5 + 0.5 * sin(t * 1.7 + Double(i) * 2.3))))))
        }
        var moon = Path(CGRect(x: 0, y: 0, width: 100, height: 100))
        moon.addPath(oval(26.5, 16.2, 4.4, 4.4))
        var crescent = ctx
        crescent.clip(to: moon, style: FillStyle(eoFill: true))
        crescent.fill(oval(24, 18, 5, 5), with: .color(rgb(0xFBE7B5).opacity(nightSky)))
    }

    drawWeather(ctx, kind, wind, dark, t)
}

// The glass of Shuby's window, and how dark it is there: night in the chosen city, or Shuby asleep.
let windowGlass = CGRect(x: 14, y: 6, width: 72, height: 60)
func windowDark(_ p: Pose, _ weather: WeatherNow?) -> Double { max(p.night, weather.map { $0.day ? 0.0 : 1.0 } ?? 0) }

// Shuby's background: a window over the hills with the weather of the chosen city (sunny without one), a wooden sill with
// a plant, and a butterfly fluttering outside by fair days. The room gets dark at night there, and while Shuby sleeps.
func drawWindowView(_ ctx: GraphicsContext, _ p: Pose, _ t: Double, _ weather: WeatherNow?) {
    let kind = weather?.kind ?? "clear"
    let wind = weather?.wind ?? 10
    let dark = windowDark(p, weather)
    ctx.fill(Path(CGRect(x: 0, y: 0, width: 100, height: 100)),
             with: .linearGradient(Gradient(colors: [rgb(0x463C48), rgb(0x2B2631)]), startPoint: pt(0, 0), endPoint: pt(0, 100)))

    var glass = ctx
    glass.clip(to: Path(windowGlass))
    let sky = skies[kind] ?? skies["clear"]!
    glass.fill(Path(windowGlass), with: .linearGradient(Gradient(colors: [rgb(sky.0), rgb(sky.1)]), startPoint: pt(0, 6), endPoint: pt(0, 66)))
    let sunny = (1 - dark) * (kind == "clear" || kind == "partly" ? 1 : 0)
    if sunny > 0.01 {
        var sun = glass
        sun.opacity = sunny
        var halo = sun
        halo.addFilter(.blur(radius: 4))
        halo.fill(oval(28, 20, 11, 11), with: .color(rgb(0xFFF6CF).opacity(0.5)))
        for i in 0..<10 {
            let a = t * 0.25 + Double(i) / 10 * 2 * .pi
            streak(sun, segment(pt(28 + 8.5 * cos(a), 20 + 8.5 * sin(a)), pt(28 + 11 * cos(a), 20 + 11 * sin(a))), rgb(0xFFE9A0).opacity(0.8), 1.1)
        }
        sun.fill(oval(28, 20, 6, 6), with: .color(rgb(0xFFF1B8)))
    }
    glass.fill(oval(30, 70, 34, 14), with: .color(rgb(0x6E9F62)))
    glass.fill(oval(76, 72, 30, 15), with: .color(rgb(0x5B8C54)))
    glass.fill(Path(windowGlass), with: .color(rgb(0x070A18).opacity(0.75 * dark)))
    let stars = dark * (kind == "clear" ? 1 : kind == "partly" ? 0.7 : 0)
    if stars > 0.01 {
        for (i, s) in [(20.0, 30.0), (34, 12), (80, 40), (18, 48), (64, 10), (82, 22), (52, 26)].enumerated() {
            let r = 0.6 + 0.4 * Double(i % 3)
            glass.fill(oval(s.0, s.1, r, r), with: .color(.white.opacity(stars * (0.35 + 0.65 * (0.5 + 0.5 * sin(t * 1.7 + Double(i) * 2.3))))))
        }
        var moon = Path(CGRect(x: 0, y: 0, width: 100, height: 100))
        moon.addPath(oval(30.5, 16.2, 4.4, 4.4))
        var crescent = glass
        crescent.clip(to: moon, style: FillStyle(eoFill: true))
        crescent.fill(oval(28, 18, 5, 5), with: .color(rgb(0xFBE7B5).opacity(stars)))
    }
    drawWeather(glass, kind, wind, dark, t)
    let fly = butterflySpot(t)
    let shown = butterflyShown(p, weather)
    if shown > 0.01 {
        var wings = glass
        wings.opacity = shown
        drawButterfly(wings, fly, t)
    }
    glass.fill(Path(windowGlass), with: .linearGradient(Gradient(colors: [.white.opacity(0.12), .clear]), startPoint: pt(14, 6), endPoint: pt(44, 40)))

    let wood = rgb(0xEDE4D6), woodShade = rgb(0xA99C8A)
    let frame = Path(windowGlass.insetBy(dx: -1.6, dy: -1.6))
    ctx.stroke(frame, with: .color(wood), lineWidth: 3.2)
    ctx.stroke(Path(windowGlass.insetBy(dx: -3.3, dy: -3.3)), with: .color(woodShade), lineWidth: 0.6)
    streak(ctx, segment(pt(50, 6), pt(50, 66)), wood, 2.2)
    streak(ctx, segment(pt(14, 34), pt(86, 34)), wood, 2.2)

    ctx.fill(Path(roundedRect: CGRect(x: 6, y: 65, width: 88, height: 6), cornerRadius: 1.5), with: .color(rgb(0x9C6B45)))
    ctx.fill(Path(CGRect(x: 6, y: 65, width: 88, height: 1.6)), with: .color(rgb(0xC08A5E)))
    ctx.fill(Path(CGRect(x: 8, y: 71, width: 84, height: 1.4)), with: .color(rgb(0x5E3E28)))

    var plant = ctx
    plant.translateBy(x: 80, y: 58)
    plant.rotate(by: .degrees(3 * sin(t * 0.8)))
    for (angle, len): (Double, CGFloat) in [(-50, 9), (-20, 11), (10, 10.5), (40, 8.5), (-75, 7)] {
        var leaf = plant
        leaf.rotate(by: .degrees(angle))
        leaf.fill(oval(0, -len / 2, 2.2, len / 2), with: .color(rgb(0x4F9A55)))
        streak(leaf, segment(pt(0, -1), pt(0, -len + 1.5)), rgb(0x2F6B38), 0.5)
    }
    ctx.fill(polygon([pt(75.5, 58), pt(84.5, 58), pt(83, 65.2), pt(77, 65.2)]), with: .color(rgb(0xC0663F)))
    ctx.fill(Path(CGRect(x: 75, y: 57.2, width: 10, height: 2)), with: .color(rgb(0xD47A50)))

    ctx.fill(Path(CGRect(x: 0, y: 0, width: 100, height: 100)), with: .color(rgb(0x070A18).opacity(0.55 * dark)))
}

// The butterfly outside the window: it flutters around the panes, flapping its wings.
func butterflySpot(_ t: Double) -> CGPoint {
    pt(50 + 26 * sin(t * 0.29) + 4 * sin(t * 1.3), 26 + 11 * sin(t * 0.47 + 1) + 2 * sin(t * 2.1))
}

// It shows only by fair days, and fades at night and in rain, snow, fog or storms.
func butterflyShown(_ p: Pose, _ weather: WeatherNow?) -> Double {
    let kind = weather?.kind ?? "clear"
    return (1 - windowDark(p, weather)) * (["clear", "partly", "cloudy"].contains(kind) ? 1 : 0)
}

func drawButterfly(_ ctx: GraphicsContext, _ c: CGPoint, _ t: Double) {
    let flap = CGFloat(0.25 + 0.75 * abs(sin(t * 12)))
    var fly = ctx
    fly.translateBy(x: c.x, y: c.y)
    fly.rotate(by: .degrees(12 * sin(t * 1.3)))
    fly.scaleBy(x: 1.4, y: 1.4)
    for side: CGFloat in [-1, 1] {
        var wing = fly
        wing.scaleBy(x: side * flap, y: 1)
        let upper = oval(2.2, -1.6, 2.4, 2), lower = oval(1.7, 1.4, 1.6, 1.5)
        wing.fill(upper, with: .color(rgb(0xF6A13A)))
        wing.fill(lower, with: .color(rgb(0xF7C948)))
        wing.stroke(upper, with: .color(rgb(0x5A3A1E)), lineWidth: 0.4)
        wing.stroke(lower, with: .color(rgb(0x5A3A1E)), lineWidth: 0.4)
        wing.fill(oval(2.8, -2, 0.6, 0.6), with: .color(.white.opacity(0.8)))
    }
    fly.fill(oval(0, 0, 0.55, 2.2), with: .color(rgb(0x3A2615)))
    streak(fly, quad(pt(0, -2), pt(-0.6, -3.6), pt(-1.4, -4)), rgb(0x3A2615), 0.35)
    streak(fly, quad(pt(0, -2), pt(0.6, -3.6), pt(1.4, -4)), rgb(0x3A2615), 0.35)
}

// What the weather puts in the sky: clouds (scaled by cloudiness), rain, snow, fog, lightning. Telula's sea view and
// Tamia's dark room both show it.
func drawWeather(_ ctx: GraphicsContext, _ kind: String, _ wind: Double, _ dark: Double, _ t: Double, cloudiness: Double = 1) {
    let (count, color) = clouds[kind] ?? (5, 0xDCE2E8)
    let shade = mixHex(color, 0x1A2130, 0.8 * dark)
    if count > 0 && cloudiness > 0.01 {
        var sky = ctx
        sky.opacity = 0.85 * cloudiness
        sky.drawLayer { layer in
            for i in 0..<count {
                let k = 0.7 + 0.35 * Double((i * 5) % 3) / 2
                let y = [12.0, 30, 20, 6, 38][i]
                let x = -15 + 130 * frac(t * (0.006 + wind / 4000) + Double(i) * 0.29)
                for (ox, oy, r): (Double, Double, Double) in [(0, 0, 4), (4.5, -1.5, 5), (9, 0, 3.8), (4.5, 1.6, 4.2)] {
                    layer.fill(oval(x + ox * k, y + oy * k, r * k * 1.3, r * k), with: .color(shade))
                }
            }
        }
    }

    if kind == "rain" || kind == "storm" {
        let slant = min(0.7, wind / 50)
        for i in 0..<(kind == "storm" ? 45 : 30) {
            let x = Double((i * 37) % 104) - 2
            let y = frac(t * 1.3 + Double(i) * 0.137) * 112 - 6
            streak(ctx, segment(pt(x, y), pt(x - 4 * slant, y + 4)), rgb(0xCFE3F5).opacity(0.65), 0.7)
        }
    } else if kind == "snow" {
        for i in 0..<28 {
            let y = frac(t * 0.12 + Double(i) * 0.173) * 110 - 5
            let x = Double((i * 41) % 100) + 3 * sin(t * 0.8 + Double(i))
            let r = 0.6 + 0.4 * Double(i % 3)
            ctx.fill(oval(x, y, r, r), with: .color(.white.opacity(0.9)))
        }
    } else if kind == "fog" {
        for (i, y) in [40.0, 56, 72].enumerated() {
            let x = 50 + 20 * sin(t * 0.07 + Double(i) * 2)
            ctx.fill(oval(x, y, 70, 5), with: .color(rgb(0xE4E8EC).opacity(0.35 * (1 - 0.5 * dark))))
        }
    }
    if kind == "storm" {
        let flash = frac(t / 7)
        if flash < 0.05 {
            let k = 1 - flash / 0.05
            ctx.fill(Path(CGRect(x: 0, y: 0, width: 100, height: 100)), with: .color(.white.opacity(0.35 * k)))
            ctx.fill(polygon([pt(72, 4), pt(66, 18), pt(71, 18), pt(64, 34), pt(76, 15), pt(70, 15), pt(75, 4)]), with: .color(rgb(0xFFF6C0).opacity(k)))
        }
    }
}

// Where the paws hold the tablet (or the dog's ball): it slides down out of view as p.tablet goes to 0.
func heldFrame(_ p: Pose) -> CGAffineTransform {
    CGAffineTransform(translationX: 50, y: 79 + (1 - p.tablet) * 30).rotated(by: -4 * .pi / 180)
}

let ballPass = 0.7

// The dog's tennis ball: while it works, it flies in an arc from one paw to the other and back, a pass every
// ballPass s; otherwise it rests between the paws.
func ballSpot(_ p: Pose, _ t: Double) -> CGPoint {
    let hold = heldFrame(p)
    let left = pt(-14, -4.5).applying(hold), right = pt(14, -4.5).applying(hold)
    let n = floor(t / ballPass), s = t / ballPass - n
    let (a, b) = Int(n) % 2 == 0 ? (left, right) : (right, left)
    let fly = pt(a.x + (b.x - a.x) * s, a.y + (b.y - a.y) * s - 9 * sin(.pi * s))
    let rest = pt(-1, 1).applying(hold)
    let k = CGFloat(clamp01(p.code))
    return pt(rest.x + (fly.x - rest.x) * k, rest.y + (fly.y - rest.y) * k)
}

func drawBall(_ ctx: GraphicsContext, _ c: CGPoint, spin: Double) {
    let ball = oval(c.x, c.y, 5.6, 5.6)
    ctx.fill(ball, with: .color(rgb(0xD4E84A)))
    ctx.stroke(ball, with: .color(rgb(0x6F7F1E)), lineWidth: 0.8)
    var seams = ctx
    seams.clip(to: ball)
    seams.translateBy(x: c.x, y: c.y)
    seams.rotate(by: .radians(spin))
    for side: CGFloat in [-1, 1] {
        streak(seams, quad(pt(side * 5.8, -4.8), pt(side * 1, 0), pt(side * 5.8, 4.8)), Color.white.opacity(0.9), 1.2)
    }
    ctx.fill(oval(c.x - 1.8, c.y - 2, 1.5, 1.1), with: .color(.white.opacity(0.45)))
}

// Telula, the dog of the "Telula" display: same frame and poses as the chipmunk, a wagging tail in place of the bushy one.
func drawDog(_ body: GraphicsContext, _ p: Pose, _ t: Double) {
    var tail = body
    tail.translateBy(x: 68, y: 92)
    tail.rotate(by: .degrees(40 + 2.2 * p.tailTip + 1.2 * p.tailBase))
    rimmed(tail, Path { m in
        m.move(to: pt(-3, 2))
        m.addCurve(to: pt(1, -25), control1: pt(-9, -8), control2: pt(-6, -20))
        m.addCurve(to: pt(4, 2), control1: pt(5, -19), control2: pt(8, -8))
        m.closeSubpath()
    }, dogBlack)
    tail.fill(oval(1, -23, 2.6, 2.8), with: .color(dogWhite))

    rimmed(body, oval(50, 88, 24, 23), dogBlack, 1.8)
    for side: CGFloat in [-1, 1] { body.fill(oval(50 + side * 17, 101, 6, 7), with: .color(dogTan)) }
    body.fill(furOval(50, 87, 16.5, 21.5, tufts: 16, depth: 0.07), with: .color(dogWhite))
    for side: CGFloat in [-1, 1] {
        streak(body, quad(pt(50 + side * 19, 74), pt(50 + side * 23, 85), pt(50 + side * 21, 98)), dogSheen, 2.4)
    }

    // While it plays, its head and its eyes follow the ball.
    let ball = ballSpot(p, t)
    let play = clamp01(p.code) * clamp01(p.tablet)
    let gx = max(-1, min(1, Double(ball.x - 50) / 12)), gy = max(-1, min(1, Double(ball.y - 62) / 12))
    func toward(_ v: Double, _ target: Double) -> Double { v + (target - v) * play }
    let hx = CGFloat(toward(p.headX, gx)), hy = CGFloat(toward(p.headY, gy))
    let lookX = toward(p.lookX, 1.3 * gx), lookY = toward(p.lookY, 1.3 * gy)
    var head = rotated(body, toward(p.tilt, 7 * gx), around: pt(50, 66))
    head.translateBy(x: 1.5 * hx, y: 1.2 * hy)
    // Like on the photo, the left ear stands with its tip folded forward and the right one folds out to the side.
    for (side, lean) in [(CGFloat(-1), 10.0), (CGFloat(1), 42 + p.ear)] {
        var ear = head
        ear.translateBy(x: 50 + side * 13 - 1.2 * hx, y: 33 - 0.8 * hy)
        ear.rotate(by: .degrees(Double(side) * lean))
        ear.scaleBy(x: side, y: 1)
        rimmed(ear, Path { m in
            m.move(to: pt(-7.5, 4))
            m.addCurve(to: pt(-3.5, -10), control1: pt(-7.5, -3), control2: pt(-5.5, -8))
            m.addLine(to: pt(5, -10))
            m.addCurve(to: pt(8, 4), control1: pt(7.5, -5), control2: pt(8.5, 0))
            m.closeSubpath()
        }, dogBlack, 1.4)
        rimmed(ear, Path { m in
            m.move(to: pt(-4, -9.5))
            m.addCurve(to: pt(5.5, -9.5), control1: pt(-0.5, -12), control2: pt(3.5, -12))
            m.addCurve(to: pt(11, -0.5), control1: pt(8, -7), control2: pt(10.5, -3))
            m.addCurve(to: pt(-4, -9.5), control1: pt(6, -1.5), control2: pt(0, -4))
            m.closeSubpath()
        }, dogBlack, 1.2)
        streak(ear, quad(pt(-1, -9), pt(4, -8.5), pt(9, -2.5)), dogSheen, 1)
    }

    // The long black fur of the cheeks, in tufts, from the ears down to the chest.
    for side: CGFloat in [-1, 1] {
        func q(_ x: CGFloat, _ y: CGFloat) -> CGPoint { pt(50 + side * x, y) }
        rimmed(head, Path { m in
            m.move(to: q(15, 40))
            m.addCurve(to: q(21.5, 46), control1: q(19, 40), control2: q(22, 43))
            m.addCurve(to: q(21.5, 55), control1: q(24, 48), control2: q(24, 54))
            m.addCurve(to: q(17, 63), control1: q(24, 58), control2: q(21, 63))
            m.addCurve(to: q(9, 61), control1: q(15, 67), control2: q(10, 65))
            m.closeSubpath()
        }, dogBlack, 1.2)
        streak(head, Path { $0.move(to: q(20.5, 47)); $0.addLine(to: q(23, 51.5)) }, dogSheen, 1)
        streak(head, Path { $0.move(to: q(20.5, 56)); $0.addLine(to: q(22, 60)) }, dogSheen, 1)
    }
    for (x, h): (CGFloat, CGFloat) in [(46.5, 26.8), (50.5, 26)] {
        rimmed(head, polygon([pt(x - 2.4, 30.5), pt(x + 0.8, h), pt(x + 2.8, 30.5)]), dogBlack, 1.2)
    }
    rimmed(head, oval(50, 47, 20, 18.5), dogBlack, 1.6)
    head.fill(oval(50, 47, 19.2, 17.7), with: .color(dogBlack))

    var face = head
    face.clip(to: oval(50, 47, 19.2, 17.7))
    face.translateBy(x: 3.2 * hx, y: 2.2 * hy)
    for side: CGFloat in [-1, 1] {
        streak(face, quad(pt(50 + side * 6, 33), pt(50 + side * 12, 31), pt(50 + side * 17, 36)), dogSheen.opacity(0.8), 1.8)
        streak(face, quad(pt(50 + side * 10, 53), pt(50 + side * 12.5, 54), pt(50 + side * 12.5, 57.5)), dogTan, 2.2)
        face.fill(oval(50 + side * 8.8, 38.6, 2.3, 1.5), with: .color(dogTan))
    }
    face.fill(polygon([pt(49.5, 27), pt(50.5, 27), pt(51.3, 41), pt(53, 46), pt(47, 46), pt(48.7, 41)]), with: .color(dogWhite))

    var front = head
    front.translateBy(x: 3.2 * hx, y: 2.2 * hy)
    let pant = CGFloat(abs(sin(t * (p.code > 0.5 ? 9 : 6))))
    let awake = CGFloat(clamp01(1 - p.night)), mouth = CGFloat(p.mouth)
    let gape = awake * (0.6 + 0.4 * mouth)
    if gape > 0.05 {
        let drop = 3 * gape + 1.5 * mouth
        front.fill(Path { m in
            m.move(to: pt(41.5, 54))
            m.addCurve(to: pt(50, 56.5), control1: pt(44, 56), control2: pt(46, 56.5))
            m.addCurve(to: pt(58.5, 54), control1: pt(54, 56.5), control2: pt(56, 56))
            m.addCurve(to: pt(50, 60 + drop), control1: pt(57.5, 58 + drop), control2: pt(54, 60 + drop))
            m.addCurve(to: pt(41.5, 54), control1: pt(46, 60 + drop), control2: pt(42.5, 58 + drop))
            m.closeSubpath()
        }, with: .color(rgb(0x3A1820)))
        for side: CGFloat in [-1, 1] {
            front.fill(oval(50 + side * 5.2, 57.5 + 0.4 * drop, 1.1, 1.3), with: .color(dogWhite.opacity(0.9)))
        }
    }
    front.fill(Path { m in
        m.move(to: pt(44, 51))
        m.addCurve(to: pt(50, 44.5), control1: pt(44, 46.5), control2: pt(46.5, 44.5))
        m.addCurve(to: pt(56, 51), control1: pt(53.5, 44.5), control2: pt(56, 46.5))
        m.addCurve(to: pt(50, 57), control1: pt(56.5, 55), control2: pt(53.5, 57))
        m.addCurve(to: pt(44, 51), control1: pt(46.5, 57), control2: pt(43.5, 55))
        m.closeSubpath()
    }, with: .color(dogWhite))
    for (fx, fy): (CGFloat, CGFloat) in [(45.6, 52.5), (46.6, 54.6), (54.4, 52), (55, 54.2), (53.4, 55.2), (47.3, 47.6)] {
        front.fill(oval(fx, fy, 0.45, 0.45), with: .color(rgb(0x8C7468).opacity(0.9)))
    }
    if gape > 0.05 {
        let tongue = awake * (8 + 1.5 * pant * (1 - mouth))
        let top: CGFloat = 56.5
        let lick = Path { m in
            m.move(to: pt(46.6, top))
            m.addCurve(to: pt(50.6, top + tongue), control1: pt(46, top + 0.5 * tongue), control2: pt(45.8, top + tongue))
            m.addCurve(to: pt(54, top), control1: pt(55.4, top + tongue), control2: pt(54.8, top + 0.5 * tongue))
            m.closeSubpath()
        }
        front.fill(lick, with: .color(tonguePink))
        front.stroke(lick, with: .color(rgb(0xB24E66)), lineWidth: 0.7)
        streak(front, quad(pt(50.3, top + 1), pt(50.8, top + 0.5 * tongue), pt(50.6, top + 0.85 * tongue)), rgb(0xB24E66), 0.7)
        front.fill(oval(48.4, top + 0.45 * tongue, 0.8, 1.6), with: .color(.white.opacity(0.3)))
    } else {
        streak(front, quad(pt(46.5, 55), pt(48.2, 56.8), pt(50, 54.6)), dogInk, 1)
        streak(front, quad(pt(50, 54.6), pt(51.8, 56.8), pt(53.5, 55)), dogInk, 1)
    }
    front.fill(Path { m in
        m.move(to: pt(46.2, 49.2))
        m.addCurve(to: pt(53.8, 49.2), control1: pt(46.2, 46.6), control2: pt(53.8, 46.6))
        m.addCurve(to: pt(50, 53.4), control1: pt(53.8, 51.6), control2: pt(51.2, 53.4))
        m.addCurve(to: pt(46.2, 49.2), control1: pt(48.8, 53.4), control2: pt(46.2, 51.6))
        m.closeSubpath()
    }, with: .color(dogInk))
    front.fill(oval(48.2, 48.3, 1.3, 0.7), with: .color(.white.opacity(0.55)))
    for side: CGFloat in [-1, 1] { front.fill(oval(50 + side * 1.6, 50.6, 0.9, 0.6), with: .color(.black.opacity(0.8))) }

    for side: CGFloat in [-1, 1] {
        let cx = 50 + side * 8.8, cy: CGFloat = 43.4
        if p.happy > 0.5 {
            streak(front, quad(pt(cx - 3, cy + 1.5), pt(cx, cy - 4), pt(cx + 3, cy + 1.5)), dogRim, 1.6)
        } else if p.eyeOpen > 0.2 {
            let o = CGFloat(p.eyeOpen)
            let eye = almond(cx, cy, o)
            front.fill(eye, with: .color(dogEye))
            var iris = front
            iris.clip(to: eye)
            let ex = cx + 0.9 * CGFloat(lookX), ey = cy + 0.8 * CGFloat(lookY)
            iris.fill(oval(ex, ey - 0.2, 2.2, 2.6), with: .color(dogInk))
            if o > 0.6 { iris.fill(oval(ex + 1, ey - 1.3, 0.9, 0.9), with: .color(.white)) }
            streak(front, quad(pt(cx - 4, cy + 0.4), pt(cx, cy - 6 * o), pt(cx + 4, cy - 0.4)), dogInk, 1.1)
        } else {
            streak(front, quad(pt(cx - 3.2, cy), pt(cx, cy + 3), pt(cx + 3.2, cy)), dogRim, 1.4)
        }
    }
}

// Shuby, a long-haired tortoiseshell tabby: brown coat with ginger and dark patches, tabby stripes, white chin and bib, green eyes, pink nose, red bow.
let catFur = rgb(0xBFA07F), catGinger = rgb(0xD39A5C), catDark = rgb(0x5C4C40), catWhite = rgb(0xF3EEE6), catMuzzle = rgb(0xDDD3C6)
let catEye = rgb(0xC2C483), catNose = rgb(0xD9958C), catInk = rgb(0x2A211C), bowRed = rgb(0xE3261F), bowShade = rgb(0x8E1410)
let yarnTeal = rgb(0x4FA89A)

// Shuby, the cat of the "Shuby" display, in front of its window: sitting up while sessions run, curled up in a ball when it sleeps.
func drawCat(_ body: GraphicsContext, _ p: Pose, _ t: Double) {
    let curl = clamp01(p.zzz)
    if curl < 0.99 {
        var sitting = body
        sitting.opacity = 1 - curl
        sitting.drawLayer { drawSittingCat($0, p, t) }
    }
    if curl > 0.01 {
        var curled = body
        curled.opacity = curl
        curled.drawLayer { drawCurledCat($0, p, t) }
    }
}

// Shuby sitting up, with a fluffy ringed tail: it plays with a yarn ball in place of the tablet while a session works, and
// scratches at your screen when one waits on you.
func drawSittingCat(_ body: GraphicsContext, _ p: Pose, _ t: Double) {
    let play = clamp01(p.code) * clamp01(p.tablet)
    var swish = p
    swish.tailTip += 12 * play * sin(t * 7)
    swish.tailBase += 4 * play * sin(t * 7 - 0.6)
    let spine = tailSpine(swish)
    let tail = tailBand(spine, 1.15)
    inked(body, tail, catFur, 1.6, ink: catInk)
    var rings = body
    rings.clip(to: tail)
    for s in [0.2, 0.38, 0.56, 0.74, 0.9] {
        let i = Int(s * Double(spine.count - 1))
        let a = spine[max(0, i - 1)], b = spine[min(spine.count - 1, i + 1)]
        let l = max(0.001, hypot(b.x - a.x, b.y - a.y))
        let nx = -(b.y - a.y) / l * 10, ny = (b.x - a.x) / l * 10
        streak(rings, Path { $0.move(to: pt(spine[i].x - nx, spine[i].y - ny)); $0.addLine(to: pt(spine[i].x + nx, spine[i].y + ny)) }, catDark, 2.2)
    }

    let coatShape = furOval(50, 88, 24.5, 23.5, tufts: 18, depth: 0.05)
    inked(body, coatShape, catFur, 1.8, ink: catInk)
    var coat = body
    coat.clip(to: coatShape)
    coat.fill(oval(35, 97, 10, 12), with: .color(catGinger))
    coat.fill(oval(66, 84, 8, 9), with: .color(catDark.opacity(0.75)))
    coat.fill(oval(63, 101, 7, 6), with: .color(catGinger.opacity(0.8)))
    for side: CGFloat in [-1, 1] {
        streak(coat, quad(pt(50 + side * 18, 75), pt(50 + side * 23, 85), pt(50 + side * 21, 97)), catDark, 2.2)
        streak(coat, quad(pt(50 + side * 13, 86), pt(50 + side * 17, 93), pt(50 + side * 15, 103)), catDark.opacity(0.7), 1.6)
    }
    coat.fill(furOval(50, 77, 11.5, 8.5, tufts: 10, depth: 0.1), with: .color(catWhite))

    // Its head and its eyes always follow the mouse (see MoodBlend.follow).
    let hx = p.headX, hy = p.headY, lookX = p.lookX, lookY = p.lookY
    var head = rotated(body, p.tilt, around: pt(50, 66))
    head.translateBy(x: 1.5 * hx, y: 1.2 * hy)
    for side: CGFloat in [-1, 1] {
        var ear = head
        ear.translateBy(x: 50 + side * 13.5 - 1.2 * hx, y: 33 - 0.8 * hy)
        ear.rotate(by: .degrees(Double(side) * (16 + (side > 0 ? p.ear : 0))))
        ear.scaleBy(x: side, y: 1)
        inked(ear, Path { m in
            m.move(to: pt(-7.5, 5))
            m.addQuadCurve(to: pt(0.5, -13), control: pt(-5.5, -5))
            m.addQuadCurve(to: pt(7.5, 4), control: pt(5.5, -5))
            m.closeSubpath()
        }, catFur, 1.6, ink: catInk)
        ear.fill(Path { m in
            m.move(to: pt(-4.5, 4))
            m.addQuadCurve(to: pt(0.3, -8.5), control: pt(-3, -3))
            m.addQuadCurve(to: pt(4.5, 3.5), control: pt(3.2, -3))
            m.closeSubpath()
        }, with: .color(rgb(0xE2A99E)))
        for dx: CGFloat in [-1.6, 0.4, 2.2] {
            streak(ear, quad(pt(dx, 4), pt(dx - 0.6, 0), pt(dx * 0.4, -4.5)), catWhite.opacity(0.85), 0.6)
        }
    }

    let skull = furOval(50, 49, 22.5, 18.5, tufts: 22, depth: 0.045)
    inked(head, skull, catFur, 1.8, ink: catInk)
    var face = head
    face.clip(to: oval(50, 49, 21.5, 17.5))
    face.translateBy(x: 3.2 * hx, y: 2.2 * hy)
    face.fill(oval(43, 38, 8, 9), with: .color(catGinger.opacity(0.9)))
    face.fill(oval(58.5, 35.5, 7, 6), with: .color(catDark.opacity(0.65)))
    face.fill(oval(58, 52, 7, 5), with: .color(catGinger.opacity(0.55)))
    for (x0, x1): (CGFloat, CGFloat) in [(46.5, 47.5), (50, 50), (53.5, 52.5)] {
        streak(face, Path { $0.move(to: pt(x0, 30.5)); $0.addLine(to: pt(x1, 37)) }, catDark, 1.4)
    }
    for side: CGFloat in [-1, 1] {
        streak(face, quad(pt(50 + side * 14, 47), pt(50 + side * 18, 46.5), pt(50 + side * 21.5, 43.5)), catDark, 1.6)
        streak(face, quad(pt(50 + side * 15, 51.5), pt(50 + side * 18.5, 51), pt(50 + side * 21.5, 48.5)), catDark, 1.4)
    }

    var front = head
    front.translateBy(x: 3.2 * hx, y: 2.2 * hy)
    front.fill(oval(50, 59, 6.8, 4.2), with: .color(catWhite))
    for side: CGFloat in [-1, 1] { front.fill(oval(50 + side * 4.2, 55.6, 4.6, 3.6), with: .color(catMuzzle)) }
    for side: CGFloat in [-1, 1] {
        for (dy, rise): (CGFloat, CGFloat) in [(-1, -4), (0.6, -1), (2.2, 2)] {
            streak(front, quad(pt(50 + side * 6, 55 + dy), pt(50 + side * 16, 54 + dy), pt(50 + side * 27, 54 + dy + rise)), .white.opacity(0.8), 0.45)
        }
    }
    let nose = Path { m in
        m.move(to: pt(47.4, 51))
        m.addLine(to: pt(52.6, 51))
        m.addQuadCurve(to: pt(50, 54), control: pt(52.2, 53))
        m.addQuadCurve(to: pt(47.4, 51), control: pt(47.8, 53))
        m.closeSubpath()
    }
    front.fill(nose, with: .color(catNose))
    front.stroke(nose, with: .color(catInk), lineWidth: 0.6)
    streak(front, Path { $0.move(to: pt(50, 54)); $0.addLine(to: pt(50, 55.6)) }, catInk, 0.8)
    if p.mouth > 0.1 {
        front.fill(oval(50, 57.6, 1.4 + 0.6 * p.mouth, 0.6 + 1.8 * p.mouth), with: .color(rgb(0x4A1E1E)))
    } else {
        streak(front, quad(pt(50, 55.6), pt(48.6, 57.4), pt(47, 56.4)), catInk, 0.8)
        streak(front, quad(pt(50, 55.6), pt(51.4, 57.4), pt(53, 56.4)), catInk, 0.8)
    }
    for side in [-1.0, 1.0] {
        let cx = 50 + side * 8.5, cy = 45.0
        if p.happy > 0.5 {
            streak(front, quad(pt(cx - 3, cy + 1.5), pt(cx, cy - 4), pt(cx + 3, cy + 1.5)), catInk, 1.6)
            front.fill(oval(cx + side * 3, cy + 7, 2.6, 1.4), with: .color(earPink.opacity(0.7)))
        } else if p.eyeOpen > 0.2 {
            let o = p.eyeOpen
            let eye = oval(cx, cy, 4.2, 4 * o)
            front.fill(eye, with: .color(catEye))
            var iris = front
            iris.clip(to: eye)
            // When a session waits on you, its pupils grow big and round, with bright highlights.
            let cute = clamp01(p.wave)
            let ex = cx + 0.9 * lookX, ey = cy + 0.8 * lookY
            iris.fill(oval(ex, ey, 1.3 + 1.4 * play + 1.9 * cute, 3.4 * o), with: .color(catInk))
            if o > 0.6 {
                iris.fill(oval(ex + 1.4, ey - 1.5, 0.9 + 0.4 * cute, 0.9 + 0.4 * cute), with: .color(.white))
                iris.fill(oval(ex - 1.2, ey + 1.5, 0.55 * cute, 0.55 * cute), with: .color(.white.opacity(0.85)))
            }
            front.stroke(eye, with: .color(catInk), lineWidth: 1)
        } else {
            streak(front, quad(pt(cx - 3.2, cy), pt(cx, cy + 3), pt(cx + 3.2, cy)), catInk, 1.4)
        }
    }

    for side: CGFloat in [-1, 1] {
        let loop = Path { m in
            m.move(to: pt(50, 69))
            m.addCurve(to: pt(50 + side * 7.5, 72.5), control1: pt(50 + side * 4, 63), control2: pt(50 + side * 8.5, 64.5))
            m.addQuadCurve(to: pt(50, 69), control: pt(50 + side * 4, 71.5))
            m.closeSubpath()
        }
        body.fill(loop, with: .color(bowRed))
        body.stroke(loop, with: .color(bowShade), lineWidth: 0.6)
        let ribbon = polygon([pt(50 + side * 0.6, 69.5), pt(50 + side * 4.5, 76.5), pt(50 + side * 2.6, 76), pt(50 + side * 1.6, 77.2)])
        body.fill(ribbon, with: .color(bowRed))
        body.stroke(ribbon, with: .color(bowShade), lineWidth: 0.5)
    }
    body.fill(oval(50, 69, 1.8, 2), with: .color(bowRed))
    body.stroke(oval(50, 69, 1.8, 2), with: .color(bowShade), lineWidth: 0.5)

    // While it plays, the yarn ball rolls under its paws, its loose end trailing to the floor.
    let k = CGFloat(clamp01(p.tablet))
    if p.tablet > 0.02 {
        var yarn = body
        yarn.opacity = p.tablet
        let c = yarnSpot(p, t)
        streak(yarn, quad(pt(c.x + 3, c.y + 3), pt((c.x + 40) / 2, c.y + 12), pt(40, 106)), yarnTeal, 1)
        drawYarn(yarn, c, spin: Double(c.x - 50) / 5.4)
    }
    // When a session waits on you, both paws scratch at the glass in turn, leaving faint marks.
    let w = CGFloat(clamp01(p.wave))
    if w > 0.02 {
        for side: CGFloat in [-1, 1] {
            for j: CGFloat in [-1.7, 0, 1.7] {
                let x = 50 + side * 12 + j
                streak(body, Path { $0.move(to: pt(x - 0.8, 60)); $0.addLine(to: pt(x + 0.8, 76)) }, .white.opacity(0.22 * w), 0.6)
            }
        }
    }
    let hold = heldFrame(p)
    let rest = [pt(44.5, 78), pt(55.5, 78)], held = [pt(-14, 1).applying(hold), pt(14, 1).applying(hold)]
    let batting = yarnPlay(t).paws, bat = CGFloat(clamp01(p.code)) * k
    for (i, side) in [CGFloat(-1), 1].enumerated() {
        var x = rest[i].x + (held[i].x - rest[i].x) * k, y = rest[i].y + (held[i].y - rest[i].y) * k
        x += (batting[i].x - x) * bat
        y += (batting[i].y - y) * bat
        let s = frac(t * 2.4 + (side > 0 ? 0.5 : 0))
        if w > 0.02 {
            let down = s < 0.65
            let sy: CGFloat = down ? 61 + 14 * CGFloat(s / 0.65) : 75 - 14 * CGFloat((s - 0.65) / 0.35)
            x += (50 + side * 12 - x) * w
            y += (sy - y) * w
            let arm = quad(pt(50 + side * 13, 86), pt(50 + side * 16, 78), pt(x, y))
            streak(body, arm, catInk, 7.4)
            streak(body, arm, catFur, 4.6)
        }
        let paw = oval(x, y, 3.2 + 0.3 * (1 - k) + 0.6 * w, 4 - (1 - k) + 0.4 * w)
        inked(body, paw, catFur, 1.4, ink: catInk)
        if w > 0.02 && s < 0.65 {
            for j: CGFloat in [-1.4, 0, 1.4] {
                streak(body, Path { $0.move(to: pt(x + j, y - 3.6)); $0.addLine(to: pt(x + j * 1.2, y - 5.6)) }, .white.opacity(Double(w)), 0.7)
            }
        }
    }
}

// Shuby asleep, curled up in a ball on the floor: the ringed tail wrapped around the front, the head resting on it, eyes shut.
func drawCurledCat(_ base: GraphicsContext, _ p: Pose, _ t: Double) {
    var body = base
    body.translateBy(x: 0, y: -7)
    let back = furOval(52, 82, 27, 15, tufts: 20, depth: 0.04)
    inked(body, back, catFur, 1.8, ink: catInk)
    var coat = body
    coat.clip(to: back)
    coat.fill(oval(62, 75, 11, 6), with: .color(catGinger))
    coat.fill(oval(72, 85, 7, 6), with: .color(catDark.opacity(0.75)))
    for x: CGFloat in [48, 56, 64, 72] {
        streak(coat, quad(pt(x, 66), pt(x + 4, 73), pt(x + 2, 81)), catDark, 2)
    }

    let tail = Path { m in
        m.move(to: pt(76, 86))
        m.addCurve(to: pt(27, 91), control1: pt(75, 99), control2: pt(36, 100))
        m.addQuadCurve(to: pt(27, 83), control: pt(22, 88))
    }
    let sway = CGFloat(sin(t * 0.9))
    var tip = body
    tip.translateBy(x: 0, y: 0.6 * sway)
    tip.stroke(tail, with: .color(catInk), style: StrokeStyle(lineWidth: 8.4, lineCap: .round))
    tip.stroke(tail, with: .color(catFur), style: StrokeStyle(lineWidth: 5.6, lineCap: .round))
    tip.stroke(tail, with: .color(catDark), style: StrokeStyle(lineWidth: 5.6, lineCap: .butt, dash: [2.2, 5], dashPhase: 3))
    for x: CGFloat in [47, 52.5] {
        inked(body, oval(x, 90, 3.2, 2.4), catFur, 1.3, ink: catInk)
    }

    var head = rotated(body, -12, around: pt(38, 80))
    for side: CGFloat in [-1, 1] {
        var ear = head
        ear.translateBy(x: 38 + side * 8.5, y: 72)
        ear.rotate(by: .degrees(Double(side) * 18))
        ear.scaleBy(x: side * 0.75, y: 0.75)
        inked(ear, Path { m in
            m.move(to: pt(-7.5, 5))
            m.addQuadCurve(to: pt(0.5, -13), control: pt(-5.5, -5))
            m.addQuadCurve(to: pt(7.5, 4), control: pt(5.5, -5))
            m.closeSubpath()
        }, catFur, 1.8, ink: catInk)
        ear.fill(Path { m in
            m.move(to: pt(-4.5, 4))
            m.addQuadCurve(to: pt(0.3, -8.5), control: pt(-3, -3))
            m.addQuadCurve(to: pt(4.5, 3.5), control: pt(3.2, -3))
            m.closeSubpath()
        }, with: .color(rgb(0xE2A99E)))
    }
    let skull = furOval(38, 81, 14, 11.5, tufts: 16, depth: 0.05)
    inked(head, skull, catFur, 1.6, ink: catInk)
    var face = head
    face.clip(to: skull)
    face.fill(oval(33, 74, 6, 6), with: .color(catGinger.opacity(0.9)))
    face.fill(oval(45, 73.5, 5, 4), with: .color(catDark.opacity(0.6)))
    for x: CGFloat in [36, 38, 40] {
        streak(face, Path { $0.move(to: pt(x, 70.5)); $0.addLine(to: pt(x, 74.5)) }, catDark, 1.1)
    }
    head.fill(oval(38, 87.5, 4.8, 2.8), with: .color(catWhite))
    for side: CGFloat in [-1, 1] {
        head.fill(oval(38 + side * 2.8, 85.4, 3, 2.3), with: .color(catMuzzle))
        let eye = 38 + side * 5
        streak(head, quad(pt(eye - 2.4, 79.4), pt(eye, 81.6), pt(eye + 2.4, 79.4)), catInk, 1.2)
        for dy: CGFloat in [-0.6, 0.8] {
            streak(head, quad(pt(38 + side * 4, 85.5 + dy), pt(38 + side * 10, 85 + dy), pt(38 + side * 16, 86 + 2 * dy)), .white.opacity(0.75), 0.4)
        }
    }
    head.fill(Path { m in
        m.move(to: pt(36.4, 83.4))
        m.addLine(to: pt(39.6, 83.4))
        m.addQuadCurve(to: pt(38, 85.2), control: pt(39.3, 84.8))
        m.addQuadCurve(to: pt(36.4, 83.4), control: pt(36.7, 84.8))
        m.closeSubpath()
    }, with: .color(catNose))
    for side: CGFloat in [-1, 1] {
        let loop = Path { m in
            m.move(to: pt(50, 88))
            m.addCurve(to: pt(50 + side * 5, 90.5), control1: pt(50 + side * 2.6, 84), control2: pt(50 + side * 5.6, 85))
            m.addQuadCurve(to: pt(50, 88), control: pt(50 + side * 2.6, 90))
            m.closeSubpath()
        }
        body.fill(loop, with: .color(bowRed))
        body.stroke(loop, with: .color(bowShade), lineWidth: 0.5)
    }
    body.fill(oval(50, 88, 1.3, 1.4), with: .color(bowRed))
}

let yarnHalf = 0.9

func smooth(_ a: Double, _ b: Double, _ x: Double) -> Double {
    let k = clamp01((x - a) / (b - a))
    return k * k * (3 - 2 * k)
}

// The cat's game while it works: one paw swipes the yarn ball across the floor, it hops, rolls and slows down, and the
// other paw rises to meet it and swipes it back, a swipe every yarnHalf s.
func yarnPlay(_ t: Double) -> (ball: CGPoint, paws: [CGPoint]) {
    let n = floor(t / yarnHalf), s = t / yarnHalf - n
    let from: CGFloat = Int(n) % 2 == 0 ? -1 : 1
    let x = 50 + from * 14 - from * 28 * CGFloat(1 - pow(1 - s, 2.2))
    let hop = s < 0.6 ? 6 * sin(.pi * s / 0.6) : 2 * sin(.pi * (s - 0.6) / 0.4)
    let paws = [CGFloat(-1), 1].map { side -> CGPoint in
        let ext = CGFloat(side == from ? 1 - smooth(0, 0.3, s) : smooth(0.62, 1, s))
        return pt(50 + side * (9 + 5 * ext), 78 + 3 * ext - 4 * sin(.pi * ext))
    }
    return (pt(x, 88 - CGFloat(hop)), paws)
}

// Where the yarn ball is: in play while a session works, resting between the paws otherwise.
func yarnSpot(_ p: Pose, _ t: Double) -> CGPoint {
    let rest = pt(-1, 1).applying(heldFrame(p)), ball = yarnPlay(t).ball
    let k = CGFloat(clamp01(p.code))
    return pt(rest.x + (ball.x - rest.x) * k, rest.y + (ball.y - rest.y) * k)
}

// The cat's yarn ball, batted from paw to paw while it works.
func drawYarn(_ base: GraphicsContext, _ c: CGPoint, spin: Double = 0) {
    var ctx = base
    ctx.translateBy(x: c.x, y: c.y)
    ctx.rotate(by: .radians(spin))
    ctx.translateBy(x: -50, y: -79)
    let ball = oval(50, 79, 5.4, 5.4)
    inked(ctx, ball, yarnTeal, 1.4, ink: catInk)
    var strands = ctx
    strands.clip(to: ball)
    for (a, b): (CGPoint, CGPoint) in [(pt(45, 76), pt(54, 84)), (pt(44, 80), pt(53, 74)), (pt(47, 85), pt(55, 77))] {
        streak(strands, quad(a, pt((a.x + b.x) / 2 + 2, (a.y + b.y) / 2 - 2), b), rgb(0x2E6E64), 0.8)
    }
    streak(ctx, Path { $0.move(to: pt(54.5, 81)); $0.addCurve(to: pt(60, 86), control1: pt(58, 81), control2: pt(56, 86)) }, yarnTeal, 1)
    ctx.fill(oval(48, 77, 1.2, 1.6), with: .color(.white.opacity(0.3)))
}

// The chipmunk of the logo (or Telula, the dog, or Shuby, the cat), seen from the front, drawn in a 100 × 100 box and moved by the clock.
func drawMascot(_ base: GraphicsContext, size: CGSize, pose: Pose, t: Double, dog: Bool = false, cat: Bool = false, weather: WeatherNow? = nil) {
    // The dog's ball and the cat's yarn only show while a session works: at rest, their paws are empty.
    var p = pose
    if dog || cat { p.tablet *= p.code }
    var ctx = base
    ctx.scaleBy(x: size.width / 100, y: size.height / 100)
    let disk = Path(ellipseIn: CGRect(x: 0, y: 0, width: 100, height: 100))
    ctx.fill(disk, with: .radialGradient(Gradient(colors: [rgb(0x252C3B), rgb(0x12151B)]),
                                         center: CGPoint(x: 50, y: 38), startRadius: 0, endRadius: 62))
    if dog {
        var seaside = ctx
        seaside.clip(to: disk)
        drawSeaside(seaside, p, t, weather)
    } else if cat {
        var room = ctx
        room.clip(to: disk)
        drawWindowView(room, p, t, weather)
    }
    let tamiaRoom = !dog && !cat
    ctx.fill(disk, with: .color(rgb(0x070A18).opacity(tamiaRoom ? 0.55 * p.night : 0)))
    if p.alert > 0.02 {
        let pulse = 0.5 + 0.5 * sin(t * 5)
        var ring = ctx
        ring.addFilter(.blur(radius: 2 + 2 * pulse))
        ring.stroke(Path(ellipseIn: CGRect(x: 2, y: 2, width: 96, height: 96)), with: .color(.orange.opacity(p.alert * (0.35 + 0.5 * pulse))), lineWidth: 4)
    }
    var scene = ctx
    scene.clip(to: disk)

    if p.night > 0.01 && tamiaRoom {
        for (i, s) in [(18.0, 30.0), (30, 12), (88, 40), (12, 48), (64, 8), (90, 60), (76, 14)].enumerated() {
            let a = p.night * (0.35 + 0.65 * (0.5 + 0.5 * sin(t * 1.7 + Double(i) * 2.3)))
            let r = 0.6 + 0.4 * Double(i % 3)
            scene.fill(oval(s.0, s.1, r, r), with: .color(.white.opacity(a)))
        }
        var moon = scene
        moon.opacity = p.night
        moon.fill(oval(22, 18, 5, 5), with: .color(rgb(0xFBE7B5)))
        moon.fill(oval(24.5, 16.2, 4.4, 4.4), with: .color(rgb(0x0E1220)))
    }

    let win = CGRect(x: 22, y: 10, width: 56, height: 34)
    let winAlpha = (0.22 + 0.2 * p.code) * (1 - 0.6 * p.night) * (tamiaRoom ? 1 : 0)
    scene.stroke(Path(roundedRect: win, cornerRadius: 4), with: .color(screenCyan.opacity(winAlpha)), lineWidth: 1.5)
    for i in 0..<3 { scene.fill(oval(66 + CGFloat(i) * 4, 15, 1.1, 1.1), with: .color(screenCyan.opacity(winAlpha * 1.6))) }
    var lines = scene
    lines.clip(to: Path(CGRect(x: win.minX, y: 19, width: win.width, height: win.maxY - 21)))
    let scroll = frac(t * 0.8) * p.code
    let row = Int(floor(t * 0.8))
    for i in 0..<6 {
        let y = 22 + (Double(i) - scroll) * 5
        let n = p.code > 0.5 ? row + i : i
        let indent = Double((n * 7) % 3) * 4
        let w = 8 + Double((n * 13) % 5) * 3.5
        let fade = clamp01((y - 19) / 4)
        streak(lines, Path { $0.move(to: CGPoint(x: 27 + indent, y: y)); $0.addLine(to: CGPoint(x: 27 + indent + w, y: y)) },
               screenCyan.opacity((0.14 + 0.22 * p.code) * fade * (1 - 0.6 * p.night) * (tamiaRoom ? 1 : 0)), 1.6)
    }

    if let weather, tamiaRoom {
        drawWeather(scene, weather.kind, weather.wind, p.night, t, cloudiness: weather.kind == "clear" ? 0 : 0.55)
    }

    var body = scene
    let still = cat ? 1 - CGFloat(p.wave) : 1
    body.translateBy(x: 50, y: 100 + p.bob * still)
    body.scaleBy(x: 1 + p.squash * still, y: 1 - p.squash * still)
    body.translateBy(x: -50, y: -100)

    if dog {
        drawDog(body, p, t)
    } else if cat {
        drawCat(body, p, t)
    } else {
        let spine = tailSpine(p)
        inked(body, tailBand(spine, 1), furOrange, 2)
        body.fill(tailBand(spine, 0.66), with: .color(furDark))
        body.fill(tailBand(spine, 0.34), with: .color(furOrange))

        inked(body, oval(50, 88, 24, 23), furOrange)
        body.fill(oval(50, 90, 13.5, 17), with: .color(furCream))
        for side in [-1.0, 1.0] {
            streak(body, Path { $0.move(to: CGPoint(x: 50 + side * 18, y: 74)); $0.addQuadCurve(to: CGPoint(x: 50 + side * 21, y: 98), control: CGPoint(x: 50 + side * 23, y: 85)) }, furDark, 3)
        }

        let hx = p.headX, hy = p.headY
        var head = rotated(body, p.tilt, around: CGPoint(x: 50, y: 66))
        head.translateBy(x: 1.5 * hx, y: 1.2 * hy)
        for side in [-1.0, 1.0] {
            let ex = 50 + side * 15 - 1.2 * hx, ey = 30.5 - 0.8 * hy
            let ear = rotated(head, side * (20 + (side > 0 ? p.ear : 0)), around: CGPoint(x: ex, y: ey + 6))
            inked(ear, oval(ex, ey, 5.5, 7.5), furOrange, 1.8)
            ear.fill(oval(ex, ey + 1, 2.8, 4.6), with: .color(earPink))
        }
        inked(head, oval(50, 48, 21, 18.5), furOrange)

        var face = head
        face.clip(to: oval(50, 48, 20, 17.5))
        face.translateBy(x: 3.2 * hx, y: 2.2 * hy)
        streak(face, Path { $0.move(to: CGPoint(x: 50, y: 29)); $0.addLine(to: CGPoint(x: 50, y: 38)) }, furDark, 3.2)
        for side in [-1.0, 1.0] {
            streak(face, Path {
                $0.move(to: CGPoint(x: 50 + side * 5, y: 38.5))
                $0.addQuadCurve(to: CGPoint(x: 50 + side * 17, y: 37), control: CGPoint(x: 50 + side * 10, y: 35.5))
            }, furCream, 2.4)
            streak(face, Path {
                $0.move(to: CGPoint(x: 50 + side * 11.5, y: 45))
                $0.addQuadCurve(to: CGPoint(x: 50 + side * 21, y: 40), control: CGPoint(x: 50 + side * 17, y: 44))
            }, furDark, 3)
            streak(face, Path {
                $0.move(to: CGPoint(x: 50 + side * 5, y: 50))
                $0.addQuadCurve(to: CGPoint(x: 50 + side * 18, y: 48), control: CGPoint(x: 50 + side * 12, y: 51))
            }, furCream, 2.6)
        }
        var front = head
        front.translateBy(x: 3.2 * hx, y: 2.2 * hy)
        let puff = 0.4 * p.code * sin(t * 9)
        for side in [-1.0, 1.0] {
            inked(front, oval(50 + side * 9, 57, 9.5, 7 + puff), furCream, 1.4)
        }
        inked(front, oval(50, 54.5, 6.5, 5), furCream, 1.4)
        front.fill(oval(50, 51.8, 2.8, 2), with: .color(inkBlue))
        if p.mouth > 0.1 {
            front.fill(oval(50, 58, 1.6 + 0.6 * p.mouth, 0.8 + 2 * p.mouth), with: .color(rgb(0x4A1E1E)))
        } else {
            streak(front, Path {
                $0.move(to: CGPoint(x: 46.5, y: 56))
                $0.addQuadCurve(to: CGPoint(x: 50, y: 55.5), control: CGPoint(x: 48, y: 58))
                $0.addQuadCurve(to: CGPoint(x: 53.5, y: 56), control: CGPoint(x: 52, y: 58))
            }, inkBlue, 1.1)
        }
        for side in [-1.0, 1.0] {
            let cx = 50 + side * 8.5, cy = 45.0
            if p.happy > 0.5 {
                streak(front, Path { $0.move(to: CGPoint(x: cx - 3, y: cy + 1.5)); $0.addQuadCurve(to: CGPoint(x: cx + 3, y: cy + 1.5), control: CGPoint(x: cx, y: cy - 4)) }, inkBlue, 1.6)
                front.fill(oval(cx + side * 3, cy + 7, 2.6, 1.4), with: .color(earPink.opacity(0.8)))
            } else if p.eyeOpen > 0.2 {
                let ex = cx + 0.9 * p.lookX, ey = cy + 0.8 * p.lookY
                front.fill(oval(ex, ey, 3.1, 3.7 * p.eyeOpen), with: .color(inkBlue))
                if p.eyeOpen > 0.6 {
                    front.fill(oval(ex + 1.1, ey - 1.3, 1.05, 1.05), with: .color(.white))
                    front.fill(oval(ex - 1, ey + 1.4, 0.5, 0.5), with: .color(.white.opacity(0.7)))
                }
            } else {
                streak(front, Path { $0.move(to: CGPoint(x: cx - 3.2, y: cy)); $0.addQuadCurve(to: CGPoint(x: cx + 3.2, y: cy), control: CGPoint(x: cx, y: cy + 3)) }, inkBlue, 1.4)
            }
        }
    }

    let hold = heldFrame(p)
    let tap = dog ? 0 : p.tap * sin(t * 14)
    if p.tablet > 0.02 && !dog && !cat {
        var tablet = body
        tablet.opacity = p.tablet
        tablet.concatenate(hold)
        let frame = Path(roundedRect: CGRect(x: -14, y: -9, width: 28, height: 18), cornerRadius: 3)
        var halo = tablet
        halo.addFilter(.blur(radius: 4))
        halo.fill(Path(roundedRect: CGRect(x: -16, y: -11, width: 32, height: 22), cornerRadius: 4), with: .color(screenCyan.opacity(0.55 * p.glow)))
        tablet.fill(frame, with: .linearGradient(Gradient(colors: [rgb(0x2B5A86), rgb(0x16304A)]), startPoint: CGPoint(x: 0, y: -9), endPoint: CGPoint(x: 0, y: 9)))
        tablet.stroke(frame, with: .color(screenCyan.opacity(0.5 + 0.5 * p.glow)), lineWidth: 1.4)
        streak(tablet, Path { $0.move(to: CGPoint(x: -10, y: -5)); $0.addLine(to: CGPoint(x: -5, y: -5)) }, screenCyan.opacity(0.6), 1.2)
        var chart = Path()
        chart.addLines([CGPoint(x: -9, y: 5), CGPoint(x: -4, y: 0), CGPoint(x: -1, y: 3), CGPoint(x: 4, y: -3), CGPoint(x: 9, y: -6)])
        let c = frac(t / chartCycle)
        let drawn = p.code > 0.5 ? min(1, c / 0.7) : 1
        var neon = tablet
        neon.addFilter(.blur(radius: 1.5))
        streak(neon, chart.trimmedPath(from: 0, to: drawn), screenCyan.opacity(p.glow), 3)
        streak(tablet, chart.trimmedPath(from: 0, to: drawn), screenCyan, 1.5)
        if p.code > 0.5, c > 0.7 {
            let k = (c - 0.7) / 0.3
            for i in 0..<8 {
                let a = Double(i) / 8 * 2 * .pi
                let r0 = 1.5 + 5 * k, r1 = r0 + 2.5 * (1 - k)
                streak(tablet, Path {
                    $0.move(to: CGPoint(x: 9 + r0 * cos(a), y: -6 + r0 * sin(a)))
                    $0.addLine(to: CGPoint(x: 9 + r1 * cos(a), y: -6 + r1 * sin(a)))
                }, rgb(0xFFE27A).opacity(1 - k), 1.1)
            }
        }
    }
    if dog {
        if p.zzz > 0.02 {
            var bone = body
            bone.opacity = clamp01(p.zzz) * (1 - p.wave)
            bone.translateBy(x: 50, y: 79)
            var shape = Path(roundedRect: CGRect(x: -9.5, y: -1.8, width: 19, height: 3.6), cornerRadius: 1.2)
            for (x, y): (CGFloat, CGFloat) in [(-9, -1.6), (-9, 1.6), (9, -1.6), (9, 1.6)] { shape.addPath(oval(x, y, 2.4, 2.4)) }
            bone.stroke(shape, with: .color(dogInk), lineWidth: 2.4)
            bone.fill(shape, with: .color(boneCream))
        }
    } else if p.tablet < 0.98 && !cat {
        var acorn = body
        acorn.opacity = (1 - p.tablet) * (1 - p.wave)
        inked(acorn, oval(50, 79, 4.6, 5.4), rgb(0xB0672E), 1.4)
        inked(acorn, Path(roundedRect: CGRect(x: 44.6, y: 72, width: 10.8, height: 4.6), cornerRadius: 2.3), rgb(0x6E3C1C), 1.4)
        streak(acorn, Path { $0.move(to: CGPoint(x: 50, y: 72)); $0.addLine(to: CGPoint(x: 51, y: 69.5)) }, inkBlue, 1.4)
        acorn.fill(oval(48.4, 79.5, 1, 1.8), with: .color(.white.opacity(0.35)))
    }
    let rest = [CGPoint(x: 44.5, y: 78), CGPoint(x: 55.5, y: 78)]
    let held = [CGPoint(x: -14, y: 1 + tap).applying(hold), CGPoint(x: 14, y: 1 - tap).applying(hold)]
    let k = CGFloat(clamp01(p.tablet))
    // While waiting on us, the right paw rises beside the head and waves.
    let shoulder = CGPoint(x: 66, y: 80)
    let swing = (25 + 16 * sin(t * 9)) * .pi / 180
    let raised = CGPoint(x: shoulder.x + 23 * sin(swing), y: shoulder.y - 23 * cos(swing))
    let pawFill = dog ? dogTan : furOrange, pawInk = dog ? dogInk : inkBlue
    for (i, (r, h)) in zip(rest, held).enumerated() where !cat {
        var x = r.x + (h.x - r.x) * k, y = r.y + (h.y - r.y) * k
        if i == 1 && p.wave > 0.02 {
            let w = CGFloat(p.wave)
            x += (raised.x - x) * w
            y += (raised.y - y) * w
            let arm = Path { $0.move(to: CGPoint(x: 60, y: 82)); $0.addQuadCurve(to: CGPoint(x: x, y: y), control: CGPoint(x: x + 2, y: 80)) }
            streak(body, arm, pawInk, dog ? 8.6 : 7.4)
            streak(body, arm, pawFill, dog ? 5.8 : 4.6)
        }
        let grow: CGFloat = dog ? 1.3 : 1
        inked(body, oval(x, y, (3.2 + 0.3 * (1 - k)) * grow, (4 - 1 * (1 - k)) * grow), pawFill, 1.4, ink: pawInk)
        if dog {
            for dx: CGFloat in [-1.4, 1.4] {
                streak(body, Path { $0.move(to: pt(x + dx, y + 1.6)); $0.addLine(to: pt(x + dx, y + 4.2)) }, dogInk.opacity(0.7), 0.8)
            }
        }
    }
    if dog && p.tablet > 0.02 {
        var ball = body
        ball.opacity = p.tablet
        drawBall(ball, ballSpot(p, t), spin: t * 9 * p.code)
    }

    if p.code > 0.02 && tamiaRoom {
        let glyphs = ["{ }", "</>", "01", "λ", "( )", ";", "=>"]
        for i in 0..<glyphs.count {
            let q = frac(t * 0.38 + Double(i) / Double(glyphs.count))
            let x = 84 + 5 * q + 3 * sin(Double(i) * 2.1 + q * 5)
            let y = 70 - q * 50
            let a = p.code * sin(q * .pi) * 0.9
            let text = Text(glyphs[i]).font(.system(size: 4.5 + 2.5 * q, weight: .bold, design: .monospaced))
            var glow = scene
            glow.addFilter(.blur(radius: 1.5))
            glow.draw(text.foregroundColor(screenCyan.opacity(a)), at: CGPoint(x: x, y: y))
            scene.draw(text.foregroundColor(Color.white.opacity(a * 0.9)), at: CGPoint(x: x, y: y))
        }
    }

    if p.zzz > 0.02 {
        for i in 0..<3 {
            let q = frac(t * 0.3 + Double(i) / 3)
            let x = 74 + 10 * q + 2 * sin(q * 6)
            scene.draw(Text("z").font(.system(size: 5 + 6 * q, weight: .heavy, design: .rounded))
                .foregroundColor(.white.opacity(0.85 * p.zzz * sin(q * .pi))), at: CGPoint(x: x, y: 40 - 26 * q))
        }
    }

    if p.alert > 0.02 {
        let pop = 0.85 + 0.15 * abs(sin(t * 6))
        var bubble = scene
        bubble.opacity = p.alert
        bubble.translateBy(x: 80, y: 22)
        bubble.rotate(by: .degrees(12 * sin(t * 9)))
        bubble.scaleBy(x: pop, y: pop)
        var halo = bubble
        halo.addFilter(.blur(radius: 3))
        halo.fill(oval(0, 0, 8, 8), with: .color(.orange.opacity(0.7)))
        bubble.fill(oval(0, 0, 7, 7), with: .color(.orange))
        bubble.draw(Text("!").font(.system(size: 10, weight: .black, design: .rounded)).foregroundColor(.white), at: .zero)
    }
}

let mascotDisk: CGFloat = 104
let ringWidth: CGFloat = 5
let ringStep: CGFloat = 10
// The rings leave a gap at the bottom, where each one shows its percentage.
let ringGap: Double = 70
let ringArc = (360 - ringGap) / 360
// Room around the outer ring, for the weekday marker.
let ringMargin: CGFloat = 6

final class MascotHandleView: NSView {
    var onClick: () -> Void = {}
    var onRightClick: () -> Void = {}
    private var start: NSPoint?
    private var origin = NSPoint.zero
    private var moved = false
    override var mouseDownCanMoveWindow: Bool { false }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func mouseDown(with event: NSEvent) {
        start = NSEvent.mouseLocation
        origin = window?.frame.origin ?? .zero
        moved = false
    }
    override func mouseDragged(with event: NSEvent) {
        guard let start, let window else { return }
        let p = NSEvent.mouseLocation
        if !moved, hypot(p.x - start.x, p.y - start.y) < 3 { return }
        moved = true
        window.setFrameOrigin(NSPoint(x: origin.x + p.x - start.x, y: origin.y + p.y - start.y))
    }
    override func mouseUp(with event: NSEvent) {
        if start != nil, !moved { onClick() }
        start = nil
    }
    override func rightMouseDown(with event: NSEvent) { onRightClick() }
}

struct MascotHandle: NSViewRepresentable {
    let tooltip: String
    let onClick: () -> Void
    let onRightClick: () -> Void
    func makeNSView(context: Context) -> MascotHandleView { MascotHandleView() }
    func updateNSView(_ v: MascotHandleView, context: Context) {
        v.toolTip = tooltip
        v.onClick = onClick
        v.onRightClick = onRightClick
    }
}

// A piece of a quota ring of radius r, from and to fractions of the whole circle, starting at the gap.
struct RingStroke: View {
    let r: CGFloat
    let from: Double
    let to: Double
    let color: Color
    var cap: CGLineCap = .round
    var body: some View {
        Circle().trim(from: from, to: to)
            .stroke(color, style: StrokeStyle(lineWidth: ringWidth, lineCap: cap))
            .rotationEffect(.degrees(90 + ringGap / 2))
            .frame(width: 2 * r, height: 2 * r)
    }
}

// The fraction of the circle where the k-th split of a weekly ring of radius r starts and ends.
func ringSplit(_ k: Int, r: CGFloat) -> (from: Double, to: Double) {
    let a: Double = ringArc * Double(k) / Double(quotaSplits)
    let h: Double = Double(splitWidth) / 2 / (2 * Double.pi * Double(r))
    return (a - h, a + h)
}

// Today's marker on a weekly ring of radius r, centred in a square of `side`, pointing to the ring.
func ringDayMarker(section k: Int, r: CGFloat, side: CGFloat) -> Path {
    let degrees: Double = 90 + ringGap / 2 + 360 * ringArc * (Double(k) + 0.5) / Double(quotaSplits)
    let a: Double = degrees * Double.pi / 180
    let d: Double = Double(r + ringWidth / 2 + 1)
    let c: Double = Double(side) / 2
    return dayMarker(tip: CGPoint(x: c + d * cos(a), y: c + d * sin(a)), angle: a + Double.pi)
}

// One quota ring around the chipmunk; a weekly one is split in fifths, with today's marker.
struct QuotaRing: View {
    let q: QuotaRow
    let r: CGFloat
    let side: CGFloat
    let now: Date

    var filled: Double { ringArc * min(1, q.pct / 100) }
    var section: Int? { splitsQuota(q) ? workdaySection(q.resetsAt, now: now) : nil }
    var pctText: String { q.pct < 0 ? "–" : "\(Int(q.pct.rounded())) %" }
    var pctColor: Color { q.pct < 0 ? Color.secondary : quotaColor(q.pct) }

    var body: some View {
        ZStack {
            RingStroke(r: r, from: 0, to: ringArc, color: Color.white.opacity(0.12))
            if q.pct > 0 {
                RingStroke(r: r, from: 0, to: filled, color: quotaColor(q.pct))
                    .animation(.easeInOut(duration: 0.6), value: q.pct)
            }
            if splitsQuota(q) {
                ForEach(1..<quotaSplits, id: \.self) { (k: Int) in
                    let split = ringSplit(k, r: r)
                    RingStroke(r: r, from: split.from, to: split.to, color: Color.black.opacity(splitOpacity), cap: .butt)
                }
            }
            if let k = section {
                ringDayMarker(section: k, r: r, side: side).fill(dayMarkerColor(q.pct, section: k))
            }
            label
        }
        .frame(width: side, height: side)
    }

    var label: some View {
        HStack(spacing: 0) {
            Text(quotaLetter(q)).foregroundStyle(Color.white.opacity(0.55))
                .frame(width: 11, alignment: .leading)
            Text(pctText).foregroundStyle(pctColor)
                .frame(width: 25, alignment: .trailing)
        }
        .font(.system(size: 8.5, weight: .bold, design: .rounded)).monospacedDigit()
        .fixedSize()
        .offset(y: r)
    }
}

// The card under the chipmunk, as wide collapsed as expanded so that toggling does not move it.
struct MascotCard: ViewModifier {
    func body(content: Content) -> some View {
        content
            .padding(6)
            .frame(width: 340)
            .background(VisualEffect())
            .clipShape(RoundedRectangle(cornerRadius: 12))
            .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.white.opacity(0.12)))
    }
}

struct CaffeinateBadge: View {
    let on: Bool
    let toggle: () -> Void
    var body: some View {
        Button(action: toggle) {
            Image(systemName: on ? "cup.and.saucer.fill" : "cup.and.saucer").font(.system(size: 10))
                .foregroundStyle(on ? Color.orange : Color.white.opacity(0.6))
                .frame(width: 20, height: 20)
                .background(Circle().fill(Color.black.opacity(0.7)))
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .help(caffeinateHelp(on))
        .padding(8)
    }
}

struct MascotView: View {
    @ObservedObject var store: Store
    @State private var blend = MoodBlend()
    var body: some View {
        let quotas = (store.quotas.isEmpty ? placeholderQuotas : store.quotas).filter { $0.id == "five_hour" || $0.id == "seven_day" }
        let mood = store.forcedMood ?? mascotMood(store.sessions, now: store.now)
        let side = mascotDisk + 2 * (7 + CGFloat(max(quotas.count, 1) - 1) * ringStep + ringWidth / 2 + ringMargin)
        VStack(spacing: 6) {
            ZStack {
                Circle().fill(Color.black.opacity(0.45))
                ForEach(Array(quotas.enumerated()), id: \.element.id) { i, q in
                    QuotaRing(q: q, r: mascotDisk / 2 + 7 + CGFloat(i) * ringStep, side: side, now: store.now)
                }
                TimelineView(.animation(minimumInterval: 1.0 / 30)) { tl in
                    Canvas { ctx, size in
                        let t = tl.date.timeIntervalSinceReferenceDate
                        var pose = blend.pose(mood, t)
                        if let f = (NSApp.delegate as? AppDelegate)?.panel?.frame {
                            blend.follow(NSEvent.mouseLocation, from: CGPoint(x: f.midX, y: f.maxY - 4 - side / 2), t: t, pose: &pose, always: store.display == "shuby")
                        }
                        drawMascot(ctx, size: size, pose: pose, t: t, dog: store.display == "telula", cat: store.display == "shuby",
                                   weather: UserDefaults.standard.string(forKey: "weatherCity") == nil ? nil : store.weather)
                    }
                }
                .frame(width: mascotDisk, height: mascotDisk)
            }
            .frame(width: side, height: side)
            .allowsHitTesting(false)
            .onGeometryChange(for: CGFloat.self, of: { $0.frame(in: .global).maxY }) { (NSApp.delegate as? AppDelegate)?.avatarBottom = $0 }
            .background(MascotHandle(tooltip: mascotTooltip(mood: mood, quotas: quotas), onClick: mascotClick, onRightClick: { (NSApp.delegate as? AppDelegate)?.showMenu() }))
            .overlay(alignment: .topTrailing) { CaffeinateBadge(on: store.caffeinated, toggle: { store.toggleCaffeinate?() }) }
            if store.sessionsLoading {
                LoadingRow(text: t("Chargement des sessions…", "Loading sessions…")).modifier(MascotCard())
            } else if !store.sessions.isEmpty {
                VStack(spacing: 4) {
                    if store.collapsed {
                        ForEach(store.sessions.prefix(compactSessions)) { SessionLine(s: $0, now: store.now, onStop: { store.stopSession?($0) }) }
                    } else {
                        SessionCards(sessions: store.sessions, now: store.now, spacing: 4, onStop: { store.stopSession?($0) })
                        let idle = idleSessions(store.sessions, now: store.now)
                        if !idle.isEmpty {
                            Button { store.stopIdle?(idle) } label: {
                                HStack(spacing: 5) {
                                    Image(systemName: "xmark.circle").font(.system(size: 11))
                                    Text(t("Fermer les inactives depuis 1 h (\(idle.count))", "Close idle for 1 h (\(idle.count))"))
                                        .font(.system(size: 11, weight: .medium)).lineLimit(1).truncationMode(.tail)
                                }
                                .padding(.horizontal, 10).padding(.vertical, 5)
                                .frame(maxWidth: .infinity)
                                .background(Capsule().fill(Color.white.opacity(0.08)))
                                .contentShape(Capsule())
                            }
                            .buttonStyle(.plain)
                            .help(idle.map { "\($0.project) — \(fmtAge($0.updated, store.now))" }.joined(separator: "\n"))
                        }
                    }
                    Button { (NSApp.delegate as? AppDelegate)?.toggleCollapsed() } label: {
                        HStack(spacing: 4) {
                            if store.collapsed, store.sessions.count > compactSessions {
                                let more = store.sessions.count - compactSessions
                                Text("+ \(more) session\(more > 1 ? "s" : "")").font(.system(size: 11, weight: .medium))
                            }
                            Image(systemName: store.collapsed ? "chevron.down" : "chevron.up").font(.system(size: 10, weight: .bold))
                        }
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 10).padding(.vertical, 2)
                        .frame(maxWidth: .infinity)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help(store.collapsed ? t("Déplier", "Expand") : t("Réduire", "Collapse"))
                }
                .modifier(MascotCard())
            }
        }
        .id(store.language)
        .padding(4)
    }

    func mascotTooltip(mood: Mood, quotas: [QuotaRow]) -> String {
        var lines = [(["telula": "Telula", "shuby": "Shuby"][store.display] ?? t("Tamia", "Chipmunk")) + t(" : ", ": ") + moodLabel(mood)]
        if let missing = store.weatherMissing {
            lines.append(t("Météo : ville introuvable (", "Weather: city not found (") + missing + ")")
        }
        if let w = store.weather {
            lines.append(t("Météo à ", "Weather in ") + w.city + t(" : ", ": ") + weatherLabel(w.kind))
        }
        lines += quotas.filter { $0.pct >= 0 }.map { "\(quotaLabel($0))\(t(" :", ":")) \(Int($0.pct.rounded())) % \(fmtReset($0.resetsAt, store.now))" }
        lines += store.sessions.prefix(6).map { "\($0.project) — \(statusLabel($0.status))" + ($0.title.isEmpty ? "" : " — " + shorten($0.title, 50)) }
        if let s = mascotClickTarget(store.sessions) {
            lines.append(t("Clic : afficher ", "Click: show ") + s.project + t(" · clic droit : menu · glisser pour déplacer", " · right-click: menu · drag to move"))
        } else {
            lines.append(t("Clic : menu · glisser pour déplacer", "Click: menu · drag to move"))
        }
        return lines.joined(separator: "\n")
    }

    // Reads the sessions at click time, not when the view was last drawn.
    func mascotClick() {
        if let s = mascotClickTarget(store.sessions), focusSession(s) { return }
        (NSApp.delegate as? AppDelegate)?.showMenu()
    }
}

struct RootView: View {
    @ObservedObject var store: Store
    var body: some View {
        if store.mascot { MascotView(store: store) } else { OverlayView(store: store) }
    }
}

final class FirstMouseHostingView<C: View>: NSHostingView<C> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    let artifactScanner = ArtifactScanner()
    var artifacts: [Artifact] = []
    let artifactsMenu = NSMenu()
    let skillsMenu = NSMenu()
    let routinesMenu = NSMenu()
    var linearIssues: [LinearIssue]?
    var quotaLevels: [String: Int]?
    var nextExtras = Date.distantPast
    var nextWeather = Date.distantPast

    func notifyQuotas(_ rows: [QuotaRow]) {
        let levels = Dictionary(rows.map { ($0.id, quotaLevel($0.pct)) }, uniquingKeysWith: max)
        if let old = quotaLevels {
            for q in rows where (levels[q.id] ?? 0) > (old[q.id] ?? 0) {
                notify(t("Quota Claude : \(quotaLabel(q))", "Claude quota: \(quotaLabel(q))"), "\(Int(q.pct.rounded())) % \(t("utilisés", "used")) \(fmtReset(q.resetsAt, Date()))")
            }
        }
        quotaLevels = levels
    }
    weak var branchField: NSTextField?

    @objc func linearPicked(_ sender: NSPopUpButton) {
        let i = sender.indexOfSelectedItem - 1
        if let issues = linearIssues, issues.indices.contains(i) { branchField?.stringValue = issues[i].branch }
    }
    let store = Store()
    var panel: NSPanel!
    var hosting: FirstMouseHostingView<RootView>!
    var statusItem: NSStatusItem!
    let queue = DispatchQueue(label: "work-overlay.scan")
    let ledger = Ledger()
    let scanner = SessionScanner()
    let quotas = QuotaFetcher()
    var nextQuota = Date.distantPast
    var quotaBackoff: TimeInterval = 0
    let quotaInterval: TimeInterval = 300
    var caffeinate: Process?
    var clickThroughItem: NSMenuItem!
    var keepListItem: NSMenuItem!
    var avatarBottom: CGFloat = 0
    var caffeinateItem: NSMenuItem!
    var updateItem: NSMenuItem!
    var loginItem: NSMenuItem!
    var pluginsItem: NSMenuItem!
    var updating = false
    var refreshingPlugins = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        hosting = FirstMouseHostingView(rootView: RootView(store: store))
        panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 360, height: 200),
                        styleMask: [.borderless, .nonactivatingPanel],
                        backing: .buffered, defer: false)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.level = .floating
        panel.isMovableByWindowBackground = true
        panel.hidesOnDeactivate = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        panel.appearance = NSAppearance(named: .vibrantDark)
        panel.contentView = hosting
        panel.ignoresMouseEvents = UserDefaults.standard.bool(forKey: "clickThrough")
        Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { [weak self] _ in self?.applyClickThrough() }
        if !panel.setFrameUsingName("WorkOverlay"), let screen = NSScreen.main {
            let v = screen.visibleFrame
            panel.setFrameTopLeftPoint(NSPoint(x: v.maxX - 380, y: v.maxY - 20))
        }
        panel.setFrameAutosaveName("WorkOverlay")
        panel.orderFrontRegardless()

        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.image = NSImage(systemSymbolName: "sparkles", accessibilityDescription: "Work overlay")
        buildMenu()

        store.stopSession = { [weak self] in self?.confirmStop($0) }
        store.stopIdle = { [weak self] in self?.confirmStopIdle($0) }
        store.toggleCaffeinate = { [weak self] in self?.toggleCaffeinate() }
        loadCachedQuotas()
        relayout()
        tick()
        runUpdate(silent: true)
        Timer.scheduledTimer(withTimeInterval: 1.5, repeats: true) { [weak self] _ in self?.tick() }
    }

    func buildMenu() {
        let menu = NSMenu()
        menu.addItem(withTitle: t("Afficher / masquer", "Show / hide"), action: #selector(toggleVisible), keyEquivalent: "")
        clickThroughItem = menu.addItem(withTitle: t("Clics traversants", "Click-through"), action: #selector(toggleClickThrough), keyEquivalent: "")
        clickThroughItem.state = UserDefaults.standard.bool(forKey: "clickThrough") ? .on : .off
        keepListItem = menu.addItem(withTitle: t("Garder la liste cliquable", "Keep the list clickable"), action: nil, keyEquivalent: "")
        keepListItem.indentationLevel = 1
        refreshKeepListItem()
        menu.addItem(withTitle: t("Réduire / déplier", "Collapse / expand"), action: #selector(toggleCollapsed), keyEquivalent: "")
        caffeinateItem = menu.addItem(withTitle: t("Garder l'écran allumé", "Keep the screen on"), action: #selector(caffeinateFromMenu), keyEquivalent: "")
        caffeinateItem.state = store.caffeinated ? .on : .off
        let display = NSMenu()
        for (tag, (title, code)) in [(t("Panneau", "Panel"), "panel"), (t("Tamia", "Chipmunk"), "mascot"), ("Shuby", "shuby"), ("Telula", "telula")].enumerated() {
            let item = display.addItem(withTitle: title, action: #selector(pickDisplay(_:)), keyEquivalent: "")
            item.tag = tag
            item.state = (store.mascot ? store.display : "panel") == code ? .on : .off
        }
        display.addItem(.separator())
        let city = UserDefaults.standard.string(forKey: "weatherCity") ?? ""
        let found = store.weatherMissing == city ? t(" (introuvable)", " (not found)") : ""
        display.addItem(withTitle: city.isEmpty ? t("Météo…", "Weather…") : t("Météo : ", "Weather: ") + city + found + "…",
                        action: #selector(pickWeatherCity), keyEquivalent: "")
        menu.addItem(withTitle: t("Affichage", "Display"), action: nil, keyEquivalent: "").submenu = display
        if store.mascot {
            let animation = NSMenu()
            let auto = animation.addItem(withTitle: "Auto", action: #selector(pickAnimation(_:)), keyEquivalent: "")
            auto.state = store.forcedMood == nil ? .on : .off
            animation.addItem(.separator())
            for m in Mood.allCases {
                let item = animation.addItem(withTitle: moodLabel(m).prefix(1).uppercased() + moodLabel(m).dropFirst(), action: #selector(pickAnimation(_:)), keyEquivalent: "")
                item.representedObject = m.rawValue
                item.state = store.forcedMood == m ? .on : .off
            }
            menu.addItem(withTitle: "Animation", action: nil, keyEquivalent: "").submenu = animation
        }
        menu.addItem(withTitle: t("Rafraîchir les quotas", "Refresh quotas"), action: #selector(refreshQuota), keyEquivalent: "")
        updateItem = menu.addItem(withTitle: "", action: nil, keyEquivalent: "")
        refreshUpdateItem()
        loginItem = menu.addItem(withTitle: t("Lancer au démarrage", "Launch at login"), action: #selector(toggleLaunchAtLogin), keyEquivalent: "")
        loginItem.state = SMAppService.mainApp.status == .enabled ? .on : .off
        let languages = NSMenu()
        let chosen = UserDefaults.standard.string(forKey: "language") ?? ""
        for (title, code) in [(t("Automatique (système)", "Automatic (system)"), ""), ("Français", "fr"), ("English", "en")] {
            let item = languages.addItem(withTitle: title, action: #selector(pickLanguage(_:)), keyEquivalent: "")
            item.representedObject = code
            item.state = chosen == code ? .on : .off
        }
        menu.addItem(withTitle: t("Langue", "Language"), action: nil, keyEquivalent: "").submenu = languages
        let targets = NSMenu()
        let available = availableLaunchTargets()
        for target in available {
            let item = targets.addItem(withTitle: launchTargetLabel(target), action: #selector(pickLaunchTarget(_:)), keyEquivalent: "")
            item.representedObject = target
            item.state = defaultLaunchTarget(available) == target ? .on : .off
        }
        menu.addItem(withTitle: t("Ouvrir les sessions dans", "Open sessions in"), action: nil, keyEquivalent: "").submenu = targets
        let folders = NSMenu()
        let folder = UserDefaults.standard.string(forKey: "defaultFolder")
        folders.addItem(withTitle: t("Le dernier utilisé", "The last one used"), action: #selector(clearDefaultFolder), keyEquivalent: "").state = folder == nil ? .on : .off
        if let folder {
            folders.addItem(withTitle: (folder as NSString).abbreviatingWithTildeInPath, action: nil, keyEquivalent: "").state = .on
        }
        folders.addItem(withTitle: t("Choisir un dossier…", "Choose a folder…"), action: #selector(chooseDefaultFolder), keyEquivalent: "")
        menu.addItem(withTitle: t("Dossier par défaut", "Default folder"), action: nil, keyEquivalent: "").submenu = folders
        menu.addItem(.separator())
        menu.addItem(withTitle: t("Nouvelle session…", "New session…"), action: #selector(newSession), keyEquivalent: "")
        for (title, sub) in [(t("Derniers artifacts", "Latest artifacts"), artifactsMenu), (t("Lancer un skill", "Run a skill"), skillsMenu), ("Routines", routinesMenu)] {
            sub.delegate = self
            sub.supermenu?.items.first(where: { $0.submenu === sub })?.submenu = nil
            menu.addItem(withTitle: title, action: nil, keyEquivalent: "").submenu = sub
        }
        pluginsItem = menu.addItem(withTitle: "", action: nil, keyEquivalent: "")
        refreshPluginsItem()
        menu.addItem(withTitle: "Worktrees…", action: #selector(manageWorktrees), keyEquivalent: "")
        menu.addItem(withTitle: t("Nettoyer les worktrees…", "Clean up worktrees…"), action: #selector(cleanWorktrees), keyEquivalent: "")
        menu.addItem(.separator())
        menu.addItem(withTitle: t("Quitter", "Quit"), action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        statusItem.menu = menu
    }

    func refreshUpdateItem() {
        updateItem.title = updating ? t("Mise à jour…", "Updating…") : t("Vérifier les mises à jour", "Check for updates")
        updateItem.action = updating ? nil : #selector(updateFromGitHub)
    }

    func refreshPluginsItem() {
        pluginsItem.title = refreshingPlugins ? t("Mise à jour des skills…", "Updating skills…") : t("Mettre à jour marketplaces et skills", "Update marketplaces and skills")
        pluginsItem.action = refreshingPlugins ? nil : #selector(updatePlugins)
    }

    @objc func updatePlugins() {
        refreshingPlugins = true
        refreshPluginsItem()
        DispatchQueue.global().async {
            let r = refreshPlugins()
            DispatchQueue.main.async {
                self.refreshingPlugins = false
                self.refreshPluginsItem()
                self.showAlert(r.ok ? t("Marketplaces et skills", "Marketplaces and skills")
                                    : t("Marketplaces et skills : erreurs", "Marketplaces and skills: errors"), r.recap)
            }
        }
    }

    @objc func pickLanguage(_ sender: NSMenuItem) {
        let code = sender.representedObject as? String ?? ""
        if code.isEmpty {
            UserDefaults.standard.removeObject(forKey: "language")
        } else {
            UserDefaults.standard.set(code, forKey: "language")
        }
        english = usesEnglish()
        store.language = english
        buildMenu()
        updateStatusTitle(store.quotas)
        tick()
    }

    @objc func pickAnimation(_ sender: NSMenuItem) {
        store.forcedMood = (sender.representedObject as? String).flatMap(Mood.init(rawValue:))
        buildMenu()
    }

    @objc func pickDisplay(_ sender: NSMenuItem) {
        store.display = ["panel", "mascot", "shuby", "telula"][sender.tag]
        nextWeather = .distantPast
        buildMenu()
        relayout()
    }

    @objc func pickWeatherCity() {
        let field = NSTextField(string: UserDefaults.standard.string(forKey: "weatherCity") ?? "")
        field.placeholderString = "Biarritz"
        field.frame = NSRect(x: 0, y: 0, width: 260, height: 24)
        let alert = NSAlert()
        alert.messageText = t("Météo", "Weather")
        alert.informativeText = t("La ville dont Tamia, Shuby et Telula montrent la météo (via Open-Meteo). Laissez vide pour ne pas l'afficher.",
                                  "The city whose weather Tamia, Shuby and Telula show (from Open-Meteo). Leave it empty not to show it.")
        alert.accessoryView = field
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: t("Annuler", "Cancel"))
        NSApp.activate(ignoringOtherApps: true)
        alert.window.initialFirstResponder = field
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let city = field.stringValue.trimmingCharacters(in: .whitespaces)
        UserDefaults.standard.set(city.isEmpty ? nil : city, forKey: "weatherCity")
        store.weather = nil
        store.weatherMissing = nil
        nextWeather = .distantPast
        buildMenu()
    }

    @objc func clearDefaultFolder() {
        UserDefaults.standard.removeObject(forKey: "defaultFolder")
        buildMenu()
    }

    @objc func chooseDefaultFolder() {
        let open = NSOpenPanel()
        open.canChooseDirectories = true
        open.canChooseFiles = false
        open.message = t("Dossier où s'ouvrent les nouvelles sessions et les skills", "Folder where new sessions and skills open")
        NSApp.activate(ignoringOtherApps: true)
        guard open.runModal() == .OK, let u = open.url else { return }
        UserDefaults.standard.set(u.path, forKey: "defaultFolder")
        buildMenu()
    }

    @objc func pickLaunchTarget(_ sender: NSMenuItem) {
        UserDefaults.standard.set(sender.representedObject as? String ?? "terminal", forKey: "launchTarget")
        buildMenu()
    }

    func showMenu() {
        statusItem.menu?.popUp(positioning: nil, at: NSEvent.mouseLocation, in: nil)
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        if menu === routinesMenu {
            for (i, r) in loadRoutines().enumerated() {
                let when = r.at.isEmpty ? t("à la demande", "on demand") : r.at + (r.days.isEmpty ? "" : " " + r.days.joined(separator: ","))
                let item = menu.addItem(withTitle: "\(r.name)  ·  \(when)", action: #selector(runRoutine(_:)), keyEquivalent: "")
                item.tag = i
            }
            if menu.items.isEmpty { menu.addItem(withTitle: t("Aucune routine", "No routine"), action: nil, keyEquivalent: "") }
            menu.addItem(.separator())
            menu.addItem(withTitle: t("Modifier les routines…", "Edit routines…"), action: #selector(editRoutines), keyEquivalent: "")
            return
        }
        if menu === artifactsMenu {
            let now = Date()
            for a in artifacts {
                let item = menu.addItem(withTitle: "\(shorten(a.title, 60))  ·  \(fmtAge(a.date, now))", action: #selector(openArtifact(_:)), keyEquivalent: "")
                item.representedObject = a.url
            }
            if artifacts.isEmpty { menu.addItem(withTitle: t("Aucun artifact sur 30 jours", "No artifact in the last 30 days"), action: nil, keyEquivalent: "") }
        } else {
            for group in listSkills() {
                let sub = NSMenu()
                for name in group.skills {
                    let item = sub.addItem(withTitle: name, action: #selector(runSkill(_:)), keyEquivalent: "")
                    item.representedObject = "\(group.plugin):\(name)"
                }
                menu.addItem(withTitle: group.plugin, action: nil, keyEquivalent: "").submenu = sub
            }
        }
    }

    @objc func openArtifact(_ sender: NSMenuItem) {
        if let s = sender.representedObject as? String, let url = URL(string: s) { NSWorkspace.shared.open(url) }
    }

    @objc func runSkill(_ sender: NSMenuItem) {
        guard let skill = sender.representedObject as? String else { return }
        sessionDialog(skill: skill)
    }

    @objc func newSession() {
        sessionDialog(skill: nil)
    }

    // A skill, or a new session when skill is nil: then the text field holds an optional prompt.
    func sessionDialog(skill: String?) {
        let repos = orderFolders(recentProjects(), defaultFolder: UserDefaults.standard.string(forKey: "defaultFolder"),
                                 last: UserDefaults.standard.string(forKey: "skillRepo"), exists: { FileManager.default.fileExists(atPath: $0) })
        let popup = NSPopUpButton()
        popup.addItems(withTitles: repos + [t("Autre dossier…", "Other folder…")])
        let args = NSTextField()
        args.placeholderString = skill == nil ? t("Prompt (optionnel)", "Prompt (optional)") : t("Arguments (optionnel)", "Arguments (optional)")
        let branch = NSTextField()
        branch.placeholderString = t("Branche (vide = branche courante)", "Branch (empty = current branch)")
        let push = NSButton(checkboxWithTitle: t("Pousser la branche quand Claude se termine (terminal, herdr)", "Push the branch when Claude finishes (terminal, herdr)"), target: nil, action: nil)
        let issues = linearIssues ?? []
        let linear = NSPopUpButton()
        linear.addItem(withTitle: linearIssues == nil && skill != nil ? t("Linear indisponible (clé « \(linearService) » du trousseau)", "Linear unavailable (keychain key “\(linearService)”)") : t("Aucune tâche Linear", "No Linear issue"))
        linear.addItems(withTitles: issues.map { "\($0.id) — \(shorten($0.title, 50))" })
        linear.target = self
        linear.action = #selector(linearPicked(_:))
        if linearIssues == nil && skill == nil {
            linear.isEnabled = false
            linear.toolTip = t("Linear indisponible (clé « \(linearService) » du trousseau)", "Linear unavailable (keychain key “\(linearService)”)")
        }
        branchField = branch
        let worktree = NSButton(checkboxWithTitle: t("Worktree séparé pour la branche (dossier <repo>-worktrees)", "Separate worktree for the branch (<repo>-worktrees folder)"), target: nil, action: nil)
        worktree.state = .on
        let available = availableLaunchTargets()
        let target = NSPopUpButton()
        target.addItems(withTitles: available.map { t("Ouvrir dans : ", "Open in: ") + launchTargetLabel($0) })
        target.selectItem(at: available.firstIndex(of: defaultLaunchTarget(available)) ?? 0)
        let stack = NSStackView(views: [popup, linear, args, branch, worktree, push, target])
        stack.orientation = .vertical
        stack.alignment = .leading
        for v in [popup, linear, args, branch, target] { v.widthAnchor.constraint(equalToConstant: 380).isActive = true }
        stack.layoutSubtreeIfNeeded()
        stack.frame = NSRect(origin: .zero, size: NSSize(width: 380, height: stack.fittingSize.height))

        let alert = NSAlert()
        alert.messageText = skill.map { "/\($0)" } ?? t("Nouvelle session", "New session")
        alert.informativeText = t("Ouvre Claude Code dans le dossier choisi.", "Opens Claude Code in the chosen folder.")
        alert.accessoryView = stack
        alert.addButton(withTitle: t("Lancer", "Run"))
        alert.addButton(withTitle: t("Annuler", "Cancel"))
        alert.window.initialFirstResponder = args
        NSApp.activate(ignoringOtherApps: true)
        guard alert.runModal() == .alertFirstButtonReturn else { return }

        var repo = popup.titleOfSelectedItem ?? ""
        if popup.indexOfSelectedItem == repos.count {
            let open = NSOpenPanel()
            open.canChooseDirectories = true
            open.canChooseFiles = false
            guard open.runModal() == .OK, let u = open.url else { return }
            repo = u.path
        }
        let b = branch.stringValue.trimmingCharacters(in: .whitespaces)
        guard b.isEmpty || validBranch(b) else {
            let err = NSAlert()
            err.messageText = t("Nom de branche invalide : \(b)", "Invalid branch name: \(b)")
            err.runModal()
            return
        }
        UserDefaults.standard.set(repo, forKey: "skillRepo")
        let text = args.stringValue.trimmingCharacters(in: .whitespaces)
        var prompt = text
        if let skill {
            let picked = linear.indexOfSelectedItem - 1
            let allArgs = ((issues.indices.contains(picked) ? [issues[picked].id] : []) + [text]).filter { !$0.isEmpty }.joined(separator: " ")
            prompt = allArgs.isEmpty ? "/\(skill)" : "/\(skill) \(allArgs)"
        }
        launch([LaunchRequest(dir: repo, prompt: prompt, branch: b, worktree: worktree.state == .on, push: push.state == .on)],
               in: available[max(0, target.indexOfSelectedItem)])
    }

    func launch(_ requests: [LaunchRequest], in target: String) {
        guard !requests.isEmpty else { return }
        switch target {
        case "vscode", "desktop":
            DispatchQueue.global().async {
                for r in requests {
                    var dir = r.dir
                    if !r.branch.isEmpty {
                        let prep = run("/bin/zsh", ["-lc", launchScript(r, prepOnly: true)])
                        let last = prep.out.split(separator: "\n").last.map(String.init) ?? ""
                        guard prep.ok, FileManager.default.fileExists(atPath: last) else {
                            DispatchQueue.main.async { notify(t("Lancement impossible", "Could not launch"), shorten(prep.out, 200)) }
                            continue
                        }
                        dir = last
                    }
                    DispatchQueue.main.sync { target == "vscode" ? self.openInVSCode(dir: dir, prompt: r.prompt) : self.openInDesktop(dir: dir, prompt: r.prompt) }
                    // The next link would land in the window this one is still opening.
                    if requests.count > 1 { Thread.sleep(forTimeInterval: 2.5) }
                }
            }
        case "herdr":
            let files = requests.compactMap { r in writeScript(launchScript(r)).map { (r, $0) } }
            DispatchQueue.global().async {
                for (r, file) in files {
                    let created = run("/bin/zsh", ["-lc", "herdr workspace create --cwd \(shq(r.dir)) --label \(shq((r.dir as NSString).lastPathComponent)) --focus"])
                    guard created.ok, let pane = herdrPaneId(created.out) else {
                        DispatchQueue.main.async { notify("herdr", shorten(created.out.isEmpty ? t("herdr introuvable", "herdr not found") : created.out, 200)) }
                        return
                    }
                    let ran = run("/bin/zsh", ["-lc", "herdr pane run \(shq(pane)) \(shq("zsh " + shq(file.path)))"])
                    if !ran.ok { DispatchQueue.main.async { notify("herdr", shorten(ran.out, 200)) } }
                }
            }
        default:
            runInTerminals(requests.map { launchScript($0) }, iterm: target == "iterm")
        }
    }

    // ponytail: the Claude extension's link goes to the frontmost VS Code window, so the folder's
    // window gets a head start; on a slow first launch the panel may open in another window.
    func openInVSCode(dir: String, prompt: String) {
        let ids = ["com.microsoft.VSCode", "com.microsoft.VSCodeInsiders"]
        guard let id = ids.first(where: { NSWorkspace.shared.urlForApplication(withBundleIdentifier: $0) != nil }),
              let bundle = NSWorkspace.shared.urlForApplication(withBundleIdentifier: id),
              let link = vscodeOpenURL(prompt: prompt, insiders: id.hasSuffix("Insiders")) else {
            notify(t("VS Code introuvable", "VS Code not found"), dir)
            return
        }
        let config = NSWorkspace.OpenConfiguration()
        NSWorkspace.shared.open([URL(fileURLWithPath: dir)], withApplicationAt: bundle, configuration: config) { _, _ in
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                NSWorkspace.shared.open([link], withApplicationAt: bundle, configuration: config)
            }
        }
    }

    func openInDesktop(dir: String, prompt: String) {
        guard let link = desktopOpenURL(dir: dir, prompt: prompt), NSWorkspace.shared.urlForApplication(toOpen: link) != nil else {
            notify(t("App Claude introuvable", "Claude app not found"), t("Installez Claude pour macOS.", "Install Claude for macOS."))
            return
        }
        NSWorkspace.shared.open(link)
    }

    func runInTerminal(_ script: String) {
        runInTerminals([script], iterm: defaultLaunchTarget() == "iterm")
    }

    func writeScript(_ script: String) -> URL? {
        let file = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("work-overlay-\(UUID().uuidString.prefix(8)).command")
        guard (try? script.write(to: file, atomically: true, encoding: .utf8)) != nil else { return nil }
        try? FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: file.path)
        return file
    }

    // ponytail: iTerm gets tabs through AppleScript (asks once for permission); Terminal gets one
    // window per script, as its tabs would need Accessibility access.
    func runInTerminals(_ scripts: [String], iterm: Bool) {
        let files = scripts.compactMap(writeScript)
        guard !files.isEmpty else { return }
        if iterm {
            var error: NSDictionary?
            NSAppleScript(source: itermTabsScript(files.map(\.path)))?.executeAndReturnError(&error)
            if error == nil { return }
        }
        files.forEach { NSWorkspace.shared.open($0) }
    }

    @objc func runRoutine(_ sender: NSMenuItem) {
        let routines = loadRoutines()
        if routines.indices.contains(sender.tag) { startRoutine(routines[sender.tag]) }
    }

    func startRoutine(_ r: Routine) {
        guard r.ui == "choices" else {
            launch([claudeRequest(cwd: r.cwd, prompt: r.prompt, model: r.model, effort: r.effort, permissionMode: r.permissionMode)], in: routineTarget(r))
            return
        }
        notify(t("Routine : \(r.name)", "Routine: \(r.name)"), t("Claude prépare les choix…", "Claude is preparing the choices…"))
        DispatchQueue.global().async {
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/bin/zsh")
            p.arguments = ["-lc", choicesCommand(r)]
            let pipe = Pipe()
            p.standardOutput = pipe
            p.standardError = Pipe()
            p.standardInput = FileHandle.nullDevice
            let result: (choices: [Choice]?, error: String) = (try? p.run()) != nil
                ? parseChoices(pipe.fileHandleForReading.readDataToEndOfFile()) : (nil, t("claude introuvable", "claude not found"))
            p.waitUntilExit()
            DispatchQueue.main.async {
                guard let choices = result.choices else {
                    notify(t("Routine : \(r.name) a échoué", "Routine: \(r.name) failed"), result.error)
                    return
                }
                self.showChoices(r.name, choices, permissionMode: r.permissionMode, target: self.routineTarget(r))
            }
        }
    }

    func routineTarget(_ r: Routine) -> String {
        let available = availableLaunchTargets()
        return available.contains(r.open) ? r.open : defaultLaunchTarget(available)
    }

    func showChoices(_ title: String, _ choices: [Choice], permissionMode: String, target: String) {
        var boxes: [(NSButton, Choice)] = []
        var views: [NSView] = []
        var sections: [String] = []
        for c in choices where !sections.contains(c.section) { sections.append(c.section) }
        for section in sections {
            let header = NSTextField(labelWithString: section)
            header.font = .boldSystemFont(ofSize: 12)
            views.append(header)
            for c in choices where c.section == section {
                let text = shorten(c.label, 80) + (c.detail.isEmpty ? "" : "   (\(shorten(c.detail, 60)))")
                let box = NSButton(checkboxWithTitle: text, target: nil, action: nil)
                box.isEnabled = !c.launch.isEmpty
                box.toolTip = c.launch.isEmpty ? t("Rien à lancer", "Nothing to run") : c.launch.map { "\($0.cwd) : \($0.prompt)" }.joined(separator: "\n")
                if box.isEnabled { boxes.append((box, c)) }
                views.append(box)
            }
        }
        if views.isEmpty { views.append(NSTextField(labelWithString: t("Rien à proposer.", "Nothing to suggest."))) }
        let stack = NSStackView(views: views)
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.layoutSubtreeIfNeeded()
        stack.frame = NSRect(origin: .zero, size: stack.fittingSize)

        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = t("Cochez ce que Claude doit lancer : chaque choix s'ouvre dans \(launchTargetLabel(target)) (survolez-le pour voir la commande).", "Check what Claude should run: each choice opens in \(launchTargetLabel(target)) (hover it to see the command).")
        alert.accessoryView = stack
        alert.addButton(withTitle: boxes.isEmpty ? t("Fermer", "Close") : t("Lancer la sélection", "Run the selection"))
        if !boxes.isEmpty { alert.addButton(withTitle: t("Fermer", "Close")) }
        NSApp.activate(ignoringOtherApps: true)
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        launch(boxes.filter { $0.0.state == .on }.flatMap { $0.1.launch }.map {
            claudeRequest(cwd: $0.cwd, prompt: $0.prompt, permissionMode: permissionMode)
        }, in: target)
    }

    @objc func editRoutines() {
        if !FileManager.default.fileExists(atPath: routinesFile.path) {
            try? FileManager.default.createDirectory(at: routinesFile.deletingLastPathComponent(), withIntermediateDirectories: true)
            try? exampleRoutines.write(to: routinesFile, atomically: true, encoding: .utf8)
        }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        p.arguments = ["-t", routinesFile.path]
        try? p.run()
    }

    func runDueRoutines(_ now: Date) {
        var runs = UserDefaults.standard.dictionary(forKey: "routineRuns") as? [String: String] ?? [:]
        for r in loadRoutines() where routineDue(r, now: now, lastRun: runs[r.name]) {
            runs[r.name] = dayKey(now)
            startRoutine(r)
        }
        UserDefaults.standard.set(runs, forKey: "routineRuns")
    }

    @objc func manageWorktrees() {
        guard let tool = Bundle.main.path(forResource: "clean-worktrees", ofType: "sh") else { return }
        let repos = Set(recentProjects() + [UserDefaults.standard.string(forKey: "skillRepo")].compactMap { $0 }).sorted()
        DispatchQueue.global().async {
            let list = parseWorktrees(run("/bin/bash", [tool, "--list"] + repos).out)
            DispatchQueue.main.async { self.showWorktrees(list) }
        }
    }

    func showWorktrees(_ list: [Worktree]) {
        var boxes: [(NSButton, Worktree)] = []
        for w in list {
            let box = NSButton(checkboxWithTitle: "\((w.repo as NSString).lastPathComponent) · \(w.branch)  —  \(worktreeStateLabel(w.state))",
                               target: nil, action: nil)
            box.toolTip = w.dir
            boxes.append((box, w))
        }
        let views: [NSView] = boxes.isEmpty ? [NSTextField(labelWithString: t("Aucun worktree dans vos dépôts récents.", "No worktree in your recent repositories."))] : boxes.map(\.0)
        let stack = NSStackView(views: views)
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.layoutSubtreeIfNeeded()
        stack.frame = NSRect(origin: .zero, size: stack.fittingSize)

        let alert = NSAlert()
        alert.messageText = "Worktrees"
        alert.informativeText = t("Cochez ceux à supprimer (survolez-en un pour voir son dossier). Les branches sont gardées.", "Check the ones to remove (hover one to see its folder). Branches are kept.")
        alert.accessoryView = stack
        alert.addButton(withTitle: boxes.isEmpty ? t("Fermer", "Close") : t("Supprimer la sélection", "Remove the selection"))
        if !boxes.isEmpty { alert.addButton(withTitle: t("Fermer", "Close")) }
        NSApp.activate(ignoringOtherApps: true)
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let chosen = boxes.filter { $0.0.state == .on }.map(\.1)
        let dirty = chosen.filter { $0.state == "kept: local changes" }
        if !dirty.isEmpty {
            let confirm = NSAlert()
            confirm.alertStyle = .warning
            confirm.messageText = t("Supprimer des changements non commités ?", "Remove uncommitted changes?")
            confirm.informativeText = dirty.map { "• \($0.branch) — \($0.dir)" }.joined(separator: "\n")
                + "\n\n" + t("Leurs changements non commités seront perdus.", "Their uncommitted changes will be lost.")
            confirm.addButton(withTitle: t("Supprimer quand même", "Remove anyway"))
            confirm.addButton(withTitle: t("Annuler", "Cancel"))
            guard confirm.runModal() == .alertFirstButtonReturn else { return }
        }
        DispatchQueue.global().async {
            var failed: [String] = []
            for w in chosen {
                let force = w.state == "kept: local changes" ? ["--force"] : []
                let r = run("/usr/bin/git", ["-C", w.repo, "worktree", "remove"] + force + [w.dir])
                if !r.ok { failed.append("\(w.branch) : \(shorten(r.out, 120))") }
                _ = run("/usr/bin/git", ["-C", w.repo, "worktree", "prune"])
            }
            DispatchQueue.main.async {
                if failed.isEmpty {
                    if !chosen.isEmpty { notify("Worktrees", "\(chosen.count) \(t("supprimé(s)", "removed"))") }
                } else {
                    let a = NSAlert()
                    a.messageText = t("Certains worktrees n'ont pas été supprimés", "Some worktrees were not removed")
                    a.informativeText = failed.joined(separator: "\n")
                    a.runModal()
                }
            }
        }
    }

    @objc func cleanWorktrees() {
        guard let tool = Bundle.main.path(forResource: "clean-worktrees", ofType: "sh") else { return }
        let repos = Set(recentProjects() + [UserDefaults.standard.string(forKey: "skillRepo")].compactMap { $0 })
        runInTerminal("#!/bin/zsh\nbash \(shq(tool)) \(repos.sorted().map(shq).joined(separator: " "))\n")
    }

    @objc func toggleVisible() {
        if panel.isVisible { panel.orderOut(nil) } else { panel.orderFrontRegardless() }
    }

    @objc func toggleClickThrough() {
        let on = !UserDefaults.standard.bool(forKey: "clickThrough")
        UserDefaults.standard.set(on, forKey: "clickThrough")
        clickThroughItem.state = on ? .on : .off
        refreshKeepListItem()
        applyClickThrough()
    }

    @objc func toggleKeepList() {
        UserDefaults.standard.set(!UserDefaults.standard.bool(forKey: "clickThroughKeepList"), forKey: "clickThroughKeepList")
        refreshKeepListItem()
        applyClickThrough()
    }

    // Offered with an animal only, while click-through is on: there is no avatar to click through in the panel.
    func refreshKeepListItem() {
        let available = store.mascot && UserDefaults.standard.bool(forKey: "clickThrough")
        keepListItem.state = UserDefaults.standard.bool(forKey: "clickThroughKeepList") ? .on : .off
        keepListItem.action = available ? #selector(toggleKeepList) : nil
    }

    // With "keep the list clickable", clicks go through the avatar but not through the list under it:
    // the panel takes the mouse only while it is over the list.
    func applyClickThrough() {
        guard let panel else { return }
        var ignore = UserDefaults.standard.bool(forKey: "clickThrough")
        if ignore, store.mascot, UserDefaults.standard.bool(forKey: "clickThroughKeepList") {
            let m = NSEvent.mouseLocation, f = panel.frame
            ignore = !(f.contains(m) && m.y < f.maxY - avatarBottom)
        }
        if panel.ignoresMouseEvents != ignore { panel.ignoresMouseEvents = ignore }
    }

    @objc func toggleLaunchAtLogin() {
        let service = SMAppService.mainApp
        do {
            if service.status == .enabled { try service.unregister() } else { try service.register() }
        } catch {
            let alert = NSAlert()
            alert.messageText = t("Impossible de changer le lancement au démarrage", "Could not change launch at login")
            alert.informativeText = error.localizedDescription
            alert.runModal()
        }
        if service.status == .requiresApproval { SMAppService.openSystemSettingsLoginItems() }
        loginItem.state = service.status == .enabled ? .on : .off
    }

    @objc func toggleCollapsed() {
        store.collapsed.toggle()
        relayout()
    }

    func confirmStop(_ s: SessionRow) {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = t("Arrêter la session \(s.project) ?", "Stop the \(s.project) session?")
        alert.informativeText = [s.title, t("Le processus Claude Code (pid \(s.pid)) et ses agents seront arrêtés.", "The Claude Code process (pid \(s.pid)) and its agents will be stopped.")]
            .filter { !$0.isEmpty }.joined(separator: "\n")
        alert.alertStyle = .warning
        alert.addButton(withTitle: t("Arrêter", "Stop"))
        alert.addButton(withTitle: t("Annuler", "Cancel"))
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        if kill(s.pid, SIGTERM) != 0 {
            showAlert(t("Impossible d'arrêter la session", "Could not stop the session"), String(cString: strerror(errno)))
        }
        tick()
    }

    func confirmStopIdle(_ sessions: [SessionRow]) {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = t("Fermer \(sessions.count) session(s) inactive(s) ?", "Close \(sessions.count) idle session(s)?")
        let now = Date()
        alert.informativeText = sessions.map { "• \($0.project)\($0.title.isEmpty ? "" : " — " + shorten($0.title, 50)) (\(fmtAge($0.updated, now)))" }.joined(separator: "\n")
            + "\n\n" + t("Leurs processus Claude Code et leurs agents seront arrêtés.", "Their Claude Code processes and agents will be stopped.")
        alert.alertStyle = .warning
        alert.addButton(withTitle: t("Fermer", "Close"))
        alert.addButton(withTitle: t("Annuler", "Cancel"))
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let failed = sessions.filter { kill($0.pid, SIGTERM) != 0 }.map(\.project)
        if !failed.isEmpty { showAlert(t("Impossible d'arrêter certaines sessions", "Could not stop some sessions"), failed.joined(separator: ", ")) }
        tick()
    }

    @objc func updateFromGitHub() {
        runUpdate(silent: false)
    }

    func runUpdate(silent: Bool) {
        let current = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "dev"
        if silent && current == "dev" { return }
        updating = true
        refreshUpdateItem()
        let finish = {
            self.updating = false
            self.refreshUpdateItem()
        }
        DispatchQueue.global().async {
            let latest = latestRelease()
            DispatchQueue.main.async {
                guard let release = latest.release else {
                    finish()
                    if !silent { self.showAlert(t("Échec de la mise à jour", "Update failed"), latest.error) }
                    return
                }
                guard isNewer(release.version, than: current) else {
                    finish()
                    if !silent { self.showAlert(t("Déjà à jour", "Already up to date"), "Version \(current).") }
                    return
                }
                guard self.confirmUpdate(release, current: current) else {
                    finish()
                    return
                }
                let bundle = Bundle.main.bundleURL
                DispatchQueue.global().async {
                    let error = installRelease(release, over: bundle)
                    DispatchQueue.main.async {
                        finish()
                        if let error {
                            self.showAlert(t("Échec de la mise à jour", "Update failed"), error)
                            return
                        }
                        let relaunch = Process()
                        relaunch.executableURL = URL(fileURLWithPath: "/bin/sh")
                        relaunch.arguments = ["-c", "sleep 1; open \"$0\"", bundle.path]
                        try? relaunch.run()
                        NSApp.terminate(nil)
                    }
                }
            }
        }
    }

    func confirmUpdate(_ release: Release, current: String) -> Bool {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = t("Version \(release.version) disponible", "Version \(release.version) available")
        alert.informativeText = t("Version actuelle : \(current)", "Current version: \(current)") + "\n\n\(String(release.notes.prefix(1500)))\n\n"
            + t("L'app sera téléchargée, vérifiée puis relancée.", "The app will be downloaded, verified, then relaunched.")
        alert.addButton(withTitle: t("Mettre à jour", "Update"))
        alert.addButton(withTitle: t("Plus tard", "Later"))
        return alert.runModal() == .alertFirstButtonReturn
    }

    func showAlert(_ title: String, _ text: String) {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = text
        alert.runModal()
    }

    @objc func caffeinateFromMenu() {
        toggleCaffeinate()
    }

    func setCaffeinated(_ on: Bool) {
        store.caffeinated = on
        caffeinateItem?.state = on ? .on : .off
    }

    func toggleCaffeinate() {
        if let running = caffeinate {
            caffeinate = nil
            setCaffeinated(false)
            running.terminate()
            return
        }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/caffeinate")
        p.arguments = ["-d", "-w", String(ProcessInfo.processInfo.processIdentifier)]
        p.terminationHandler = { [weak self] ended in
            DispatchQueue.main.async {
                guard let self, self.caffeinate === ended else { return }
                self.caffeinate = nil
                self.setCaffeinated(false)
            }
        }
        guard (try? p.run()) != nil else { return }
        caffeinate = p
        setCaffeinated(true)
    }

    @objc func refreshQuota() {
        nextQuota = .distantPast
        tick()
    }

    func applyQuotas(_ rows: [QuotaRow], updated: Date) {
        store.quotas = rows
        store.quotaUpdated = updated
        updateStatusTitle(rows)
        notifyQuotas(rows)
    }

    func loadCachedQuotas() {
        guard let data = UserDefaults.standard.data(forKey: "quotaRows"),
              let rows = try? JSONDecoder().decode([QuotaRow].self, from: data),
              let updated = UserDefaults.standard.object(forKey: "quotaUpdated") as? Date,
              Date().timeIntervalSince(updated) < 6 * 3600 else { return }
        applyQuotas(rows, updated: updated)
        nextQuota = updated.addingTimeInterval(quotaInterval)
    }

    func updateStatusTitle(_ rows: [QuotaRow]) {
        guard let button = statusItem.button else { return }
        let font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium)
        let title = NSMutableAttributedString()
        for (i, q) in rows.filter({ $0.id == "five_hour" || $0.id == "seven_day" }).enumerated() {
            if i > 0 {
                title.append(NSAttributedString(string: " · ", attributes: [.font: font, .foregroundColor: NSColor.secondaryLabelColor]))
            }
            let color: NSColor = q.pct >= 90 ? .systemRed : q.pct >= 70 ? .systemOrange : .labelColor
            title.append(NSAttributedString(string: "\(Int(q.pct.rounded()))%", attributes: [.font: font, .foregroundColor: color]))
        }
        button.attributedTitle = title
        button.imagePosition = title.length > 0 ? .imageLeading : .imageOnly
        button.toolTip = rows.map { "\(quotaLabel($0))\(t(" :", ":")) \(Int($0.pct.rounded())) % \(fmtReset($0.resetsAt, Date()))" }.joined(separator: "\n")
    }

    func relayout() {
        DispatchQueue.main.async {
            let size = self.hosting.fittingSize
            var f = self.panel.frame
            guard abs(f.height - size.height) > 0.5 || abs(f.width - size.width) > 0.5 else { return }
            let top = f.maxY, right = f.maxX
            f.size = size
            f.origin.y = top - size.height
            f.origin.x = right - size.width
            self.panel.setFrame(f, display: true)
            self.panel.invalidateShadow()
        }
    }

    func tick() {
        let now = Date()
        if now >= nextWeather && store.mascot {
            nextWeather = now.addingTimeInterval(7200)
            if let city = UserDefaults.standard.string(forKey: "weatherCity"), !city.isEmpty {
                fetchWeather(city) { w, answered in
                    DispatchQueue.main.async {
                        guard UserDefaults.standard.string(forKey: "weatherCity") == city else { return }
                        guard answered else { self.nextWeather = Date().addingTimeInterval(300); return }
                        self.store.weather = w
                        let missing = w == nil ? city : nil
                        if missing != self.store.weatherMissing {
                            self.store.weatherMissing = missing
                            self.buildMenu()
                        }
                    }
                }
            } else {
                store.weather = nil
            }
        }
        if now >= nextExtras {
            nextExtras = now.addingTimeInterval(60)
            runDueRoutines(now)
            queue.async {
                let found = self.artifactScanner.scan()
                DispatchQueue.main.async { self.artifacts = found }
                fetchLinearIssues { issues in
                    DispatchQueue.main.async {
                        self.linearIssues = issues
                    }
                }
            }
        }
        if now >= nextQuota {
            nextQuota = now.addingTimeInterval(3600)
            store.quotasLoading = true
            queue.async {
                self.quotas.fetch { rows, err, retryAfter in
                    DispatchQueue.main.async {
                        if let rows {
                            self.quotaBackoff = 0
                            self.nextQuota = Date().addingTimeInterval(self.quotaInterval)
                            self.applyQuotas(rows, updated: Date())
                            UserDefaults.standard.set(try? JSONEncoder().encode(rows), forKey: "quotaRows")
                            UserDefaults.standard.set(Date(), forKey: "quotaUpdated")
                        } else {
                            self.quotaBackoff = min(max(self.quotaBackoff * 2, self.quotaInterval), 900)
                            self.nextQuota = Date().addingTimeInterval(max(retryAfter ?? 0, self.quotaBackoff))
                        }
                        self.store.quotaError = err
                        self.store.quotasLoading = false
                        self.relayout()
                    }
                }
            }
        }
        queue.async {
            self.ledger.scan()
            let sessions = self.scanner.scan(ledger: self.ledger, now: now)
            let t5 = self.ledger.total(since: now.addingTimeInterval(-5 * 3600))
            let today = self.ledger.total(since: Calendar.current.startOfDay(for: now))
            DispatchQueue.main.async {
                self.store.now = now
                if self.store.sessions != sessions { self.store.sessions = sessions }
                if self.store.sessionsLoading { self.store.sessionsLoading = false }
                self.store.tokens5h = t5
                self.store.tokensToday = today
                self.relayout()
            }
        }
    }
}

if CommandLine.arguments.contains("--dump") {
    english = false
    let ledger = Ledger()
    ledger.scan()
    let now = Date()
    print("tokens 5h:", fmtTokens(ledger.total(since: now.addingTimeInterval(-5 * 3600))),
          "today:", fmtTokens(ledger.total(since: Calendar.current.startOfDay(for: now))))
    let scanner = SessionScanner()
    scanner.limits.scan()
    print("gh:", ghPath ?? "not found")
    for s in scanner.scan(ledger: ledger, now: now) {
        print("[\(s.status)] \(ownerApp(s.pid)?.localizedName ?? "?") · \(s.project) — \(s.title) — \(s.activity) (\(fmtAge(s.updated, now)), \(fmtTokens(s.tokens5h)))")
        if let g = s.git { print("   git: \(g.branch) · \(fmtFiles(g.files)) +\(g.added) −\(g.removed)") }
        if s.context > 0 { print("   \(contextHelp(s.context, s.contextLimit))") }
        if let gh = ghPath, let g = s.git, !["main", "master"].contains(g.branch) {
            print("   pr:", readPR(gh: gh, cwd: s.cwd, branch: g.branch).map(prHelp) ?? "none")
        }
        for a in s.agents { print("   ↳ \(a.label) [\(a.kind)] \(a.activity)") }
    }
    for a in ArtifactScanner().scan() { print("artifact: \(a.title) (\(fmtAge(a.date, now))) \(a.url)") }
    for g in listSkills() { print("skills \(g.plugin): \(g.skills.joined(separator: ", "))") }
    print("repos:", recentProjects().joined(separator: ", "))
    let sem = DispatchSemaphore(value: 0)
    fetchLinearIssues { issues in
        print("linear:", issues.map { "\($0.count) issues" } ?? "unavailable")
        for i in issues ?? [] { print("   \(i.id) — \(shorten(i.title, 50)) [\(i.branch)]") }
        sem.signal()
    }
    sem.wait()
    precondition(parseGitInfo(status: "# branch.oid abc1234def\n# branch.head feat/x\n1 .M N... 100644 100644 100644 a b f.txt\n2 R. N... 100644 100644 100644 a b R100 n\to\n? new.txt\n", shortstat: " 2 files changed, 12 insertions(+), 3 deletions(-)\n")
        == GitInfo(branch: "feat/x", files: 3, added: 12, removed: 3))
    precondition(parseGitInfo(status: "# branch.oid abc1234def\n# branch.head (detached)\n", shortstat: " 1 file changed, 1 insertion(+)\n")
        == GitInfo(branch: "abc1234", files: 0, added: 1, removed: 0))
    let pr = parsePR(#"{"number":16,"state":"OPEN","isDraft":false,"reviewDecision":"REVIEW_REQUIRED","url":"u","statusCheckRollup":[{"__typename":"CheckRun","status":"COMPLETED","conclusion":"SUCCESS"},{"__typename":"CheckRun","status":"IN_PROGRESS","conclusion":""}]}"#)
    precondition(pr == PRInfo(number: 16, state: "OPEN", draft: false, checks: "pending", review: "REVIEW_REQUIRED", url: "u"))
    precondition(parsePR("no pull requests found") == nil)
    precondition(checksRollup([]) == "" && checksRollup([["state": "SUCCESS"], ["conclusion": "CANCELLED", "status": "COMPLETED"]]) == "pass"
        && checksRollup([["state": "PENDING"], ["conclusion": "FAILURE", "status": "COMPLETED"]]) == "fail")
    if let pr {
        let green = PRInfo(number: 16, state: "OPEN", draft: false, checks: "pass", review: "APPROVED", url: "u")
        let red = PRInfo(number: 16, state: "OPEN", draft: false, checks: "fail", review: "CHANGES_REQUESTED", url: "u")
        let merged = PRInfo(number: 16, state: "MERGED", draft: false, checks: "pass", review: "APPROVED", url: "u")
        precondition(prEvents(old: nil, new: red).isEmpty && prEvents(old: red, new: red).isEmpty && prEvents(old: pr, new: nil).isEmpty)
        precondition(prEvents(old: pr, new: green) == ["CI verte", "approuvée"])
        precondition(prEvents(old: green, new: red) == ["CI en échec", "modifications demandées"])
        precondition(prEvents(old: green, new: merged) == ["fusionnée"] && prEvents(old: merged, new: merged).isEmpty)
    }
    precondition(contextUsage([
        ["type": "assistant", "message": ["model": "claude-x", "usage": ["input_tokens": 2, "cache_read_input_tokens": 70_000, "cache_creation_input_tokens": 5_000, "output_tokens": 100]]],
        ["type": "assistant", "message": ["model": "<synthetic>", "usage": ["input_tokens": 0]]],
    ]).map { "\($0.tokens) \($0.model)" } == "75102 claude-x")
    precondition(contextUsage([
        ["type": "assistant", "message": ["model": "claude-x", "usage": ["input_tokens": 9]]],
        ["type": "system", "subtype": "compact_boundary"],
    ]) == nil)
    precondition(contextLabel(184_000, 368_000) == "ctx 50 %" && contextLabel(72_000, nil) == "ctx 72k"
        && contextLevel(300_000, 368_000) == 1 && contextLevel(340_000, 368_000) == 2 && contextLevel(340_000, nil) == 0)
    precondition(parseGitInfo(status: "fatal: not a git repository", shortstat: "") == nil && fmtFiles(1) == "1 fichier" && fmtFiles(4) == "4 fichiers")
    let mood = { (rows: [(String, TimeInterval)]) in
        mascotMood(rows.map { SessionRow(id: "", name: "", project: "p", status: $0.0, title: "", activity: "", updated: Date(timeIntervalSinceNow: -$0.1),
                                         tokens5h: 0, pid: 1, agents: [], cwd: "/", sessionId: "", inExtension: false, git: nil) }, now: Date())
    }
    precondition(mood([("idle", 10), ("busy", 9000)]) == .working && mood([("idle", 10), ("?", 10)]) == .idle
                 && mood([("busy", 10), ("waiting", 10)]) == .alert && mood([("busy", 10), ("?", 10)]) == .working)
    precondition([0, 2, 3, 45, 53, 81, 73, 86, 95, 42].map(weatherKind) == ["clear", "partly", "cloudy", "fog", "rain", "rain", "snow", "snow", "storm", "cloudy"])
    let target = { (rows: [(String, String)]) in
        mascotClickTarget(rows.map { SessionRow(id: $0.0, name: "", project: "p", status: $0.1, title: "", activity: "", updated: Date(),
                                                tokens5h: 0, pid: 1, agents: [], cwd: "/", sessionId: "", inExtension: false, git: nil) })?.id
    }
    precondition(target([("a", "idle"), ("b", "busy"), ("c", "waiting"), ("d", "busy")]) == "c"
                 && target([("a", "idle"), ("b", "busy"), ("c", "busy")]) == "b" && target([("a", "idle"), ("b", "?")]) == nil)
    precondition(mood([("idle", 60)]) == .idle && mood([("idle", 4000)]) == .sleeping && mood([]) == .sleeping)
    let letter = { (id: String) in quotaLetter(QuotaRow(id: id, label: "", pct: 0, resetsAt: nil)) }
    precondition(["five_hour", "seven_day", "seven_day_fable", "seven_day_oauth_apps"].map(letter) == ["S", "W", "F", "A"])
    precondition(quotaLevel(79.9) == 0 && quotaLevel(80) == 80 && quotaLevel(96) == 95)
    if CommandLine.arguments.contains("--notify") { notify("Quota Claude : test \"x\"", "80 % utilisés"); sleep(1) }
    print("targets:", availableLaunchTargets().joined(separator: ", "))
    for r in loadRoutines() { print("routine: \(r.name) at \(r.at.isEmpty ? "-" : r.at) \(r.days) in \(r.cwd): \(shorten(r.prompt, 60))") }
    precondition(parseWorktrees("/r\t/r-wt/a\tfeat/a\tkept: local changes\nnoise\n/r\t/x\t?\tmerged into origin/main\n").map { "\($0.branch)|\(worktreeStateLabel($0.state))" }
        == ["feat/a|changements non commités", "?|fusionnée"])
    precondition(parseRoutines(Data(exampleRoutines.utf8)).map(\.ui) == ["", "choices"])
    let fmt = DateFormatter()
    fmt.dateFormat = "yyyy-MM-dd HH:mm"
    let friday = fmt.date(from: "2026-12-04 08:30")!, fridayEarly = fmt.date(from: "2026-12-04 07:59")!, saturday = fmt.date(from: "2026-12-05 09:00")!
    let section = { (reset: String, now: String) in workdaySection(fmt.date(from: reset), now: fmt.date(from: now) ?? Date()) }
    precondition(["2026-12-03 12:00", "2026-12-04 09:00", "2026-12-05 09:00", "2026-12-07 09:00", "2026-12-09 09:00", "2026-12-10 08:00"]
        .map { section("2026-12-10 10:00", $0) } == [0, 1, 1, 2, 4, 4])
    precondition([(0, 15), (0, 16), (0, 20.5), (2, 55), (2, 56), (2, 60), (2, 61)].map { paceLevel($0.1, section: $0.0) } == [0, 1, 2, 0, 1, 1, 2])
    precondition(["2026-12-06 09:00", "2026-12-07 09:00", "2026-12-11 09:00", "2026-12-12 08:00"]
        .map { section("2026-12-12 09:00", $0) } == [0, 0, 4, 4] && section("2026-12-12 09:00", "2026-12-12 10:00") == nil)
    let morning = Routine(name: "m", at: "08:00", days: ["mon", "tue", "wed", "thu", "fri"], cwd: "~/git", prompt: "/morning-recap")
    precondition(routineDue(morning, now: friday, lastRun: nil) && routineDue(morning, now: friday, lastRun: "2026-12-03"))
    precondition(!routineDue(morning, now: friday, lastRun: "2026-12-04") && !routineDue(morning, now: fridayEarly, lastRun: nil))
    precondition(!routineDue(morning, now: saturday, lastRun: nil))
    precondition(routineDue(Routine(name: "e", at: "08:00", days: [], cwd: "~", prompt: "x"), now: saturday, lastRun: nil))
    precondition(!routineDue(Routine(name: "manual", at: "", days: [], cwd: "~", prompt: "x"), now: friday, lastRun: nil))
    precondition(launchScript(claudeRequest(cwd: morning.cwd, prompt: morning.prompt)) == "#!/bin/zsh\ncd '\(NSHomeDirectory())/git' || exit 1\nclaude '/morning-recap'\n")
    precondition(choicesCommand(Routine(name: "c", at: "", days: [], cwd: "/r", prompt: "it's", ui: "choices", allowedTools: ["mcp__x"], model: "haiku", effort: "low"))
        == "cd '/r' && claude -p 'it'\\''s\(choicesInstruction.replacingOccurrences(of: "'", with: "'\\''"))' --output-format json --json-schema \(shq(choicesSchema)) --allowedTools 'mcp__x' --model 'haiku' --effort 'low'")
    precondition(launchScript(claudeRequest(cwd: "/r", prompt: "x", model: "sonnet")) == "#!/bin/zsh\ncd '/r' || exit 1\nclaude 'x' --model 'sonnet'\n")
    precondition(launchScript(claudeRequest(cwd: "/r", prompt: "x", permissionMode: "auto")) == "#!/bin/zsh\ncd '/r' || exit 1\nclaude 'x' --permission-mode 'auto'\n")
    precondition(launchScript(LaunchRequest(dir: "/r", prompt: "")) == "#!/bin/zsh\ncd '/r' || exit 1\nclaude\n")
    precondition(launchScript(LaunchRequest(dir: "/r", prompt: "x", branch: "b", push: true), prepOnly: true)
        == "#!/bin/zsh\ncd '/r' || exit 1\ngit switch 'b' 2>/dev/null || git switch -c 'b' || exit 1\npwd\n")
    precondition(vscodeOpenURL(prompt: "/s a+b & c=é")?.absoluteString == "vscode://anthropic.claude-code/open?prompt=%2Fs%20a%2Bb%20%26%20c%3D%C3%A9")
    precondition(vscodeOpenURL(prompt: "")?.absoluteString == "vscode://anthropic.claude-code/open")
    precondition(desktopOpenURL(dir: "/r x", prompt: "hi")?.absoluteString == "claude://code/new?folder=%2Fr%20x&q=hi")
    let row = { (status: String, age: TimeInterval) in
        SessionRow(id: status + "\(age)", name: "", project: "p", status: status, title: "", activity: "", updated: Date(timeIntervalSinceNow: -age),
                   tokens5h: 0, pid: 1, agents: [], cwd: "/", sessionId: "", inExtension: false, git: nil)
    }
    let agent = { (running: Bool) in AgentRow(id: "a", label: "", kind: "", activity: "", running: running, updated: Date()) }
    precondition(sessionStatus("idle", agents: [agent(false), agent(true)]) == "busy" && sessionStatus("idle", agents: [agent(false)]) == "idle"
                 && sessionStatus("?", agents: [agent(true)]) == "busy" && sessionStatus("waiting", agents: [agent(true)]) == "waiting")
    precondition(idleSessions([row("idle", 4000), row("busy", 4000), row("idle", 100)], now: Date()).map(\.id) == ["idle4000.0"])
    precondition(orderFolders(["/a", "/b", "/c"], defaultFolder: "/d", last: "/b", exists: { _ in true }) == ["/d", "/a", "/b", "/c"])
    precondition(orderFolders(["/a", "/b", "/c"], defaultFolder: "/c", last: "/b", exists: { _ in true }) == ["/c", "/a", "/b"])
    precondition(orderFolders(["/a", "/b"], defaultFolder: "/gone", last: "/b", exists: { _ in false }) == ["/b", "/a"])
    precondition(herdrPaneId(#"{"id":"1","result":{"root_pane":{"pane_id":"p_3"}}}"#) == "p_3" && herdrPaneId("error") == nil)
    precondition(parseRoutines(Data(#"[{"name":"a","prompt":"p","open":"vscode"}]"#.utf8)).first?.open == "vscode")
    precondition(itermTabsScript(["/t/a.command", "/t/b\"c.command"]) == """
        tell application "iTerm"
        activate
        set w to (create window with default profile)
        tell current session of w to write text "'/t/a.command'"
        tell w to create tab with default profile
        tell current session of w to write text "'/t/b\\"c.command'"
        end tell
        """)
    let parsed = parseChoices(Data(#"{"is_error":false,"structured_output":{"choices":[{"section":"A","label":"x","launch":[{"cwd":"~","prompt":"/s 1"}]},{"section":"B","label":"y","launch":[]}]}}"#.utf8))
    precondition(parsed.choices?.map { "\($0.section)|\($0.label)|\($0.launch.map(\.prompt))" } == ["A|x|[\"/s 1\"]", "B|y|[]"])
    precondition(parseChoices(Data(#"{"is_error":true,"result":"boom"}"#.utf8)).error == "boom" && parseChoices(Data("oops".utf8)).choices == nil)
    precondition(issueBranch(linearBranch: "jane/eng-1-add-x", title: "Add x", labels: ["Feature"]) == "feat/eng-1-add-x")
    precondition(issueBranch(linearBranch: "jane/eng-2-crash", title: "Crash", labels: ["Bug"]) == "fix/eng-2-crash")
    precondition(issueBranch(linearBranch: "eng-3-prefix", title: "Fix the prefix", labels: []) == "fix/eng-3-prefix")
    precondition(launchScript(LaunchRequest(dir: "/r", prompt: "/s A-1", branch: "feat/x", worktree: true))
        == "#!/bin/zsh\ncd '/r' || exit 1\n[ -d '/r-worktrees/feat-x' ] || git worktree add '/r-worktrees/feat-x' 'feat/x' 2>/dev/null || git worktree add -b 'feat/x' '/r-worktrees/feat-x' || exit 1\ncd '/r-worktrees/feat-x' || exit 1\nclaude '/s A-1'\n")
    precondition(shq("a'b") == "'a'\\''b'")
    precondition(isNewer("1.2.0", than: "1.1.9") && isNewer("1.10", than: "1.9.3") && isNewer("0.1", than: "dev"))
    precondition(!isNewer("1.2", than: "1.2.0") && !isNewer("1.1.9", than: "1.2.0"))
    precondition(validBranch("feat/x-1") && !validBranch("-f") && !validBranch("a b") && !validBranch("a;b"))
    precondition(launchScript(LaunchRequest(dir: "/r", prompt: "/p:s", branch: "b", push: true))
        == "#!/bin/zsh\ncd '/r' || exit 1\ngit switch 'b' 2>/dev/null || git switch -c 'b' || exit 1\nclaude '/p:s'\ngit push -u origin 'b'\n")
    exit(0)
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
