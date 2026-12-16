import SwiftUI
import Foundation
import Security
import CryptoKit

private enum Palette {
    static let ink = Color(red: 0.08, green: 0.17, blue: 0.29)
    static let blue = Color(red: 0.07, green: 0.40, blue: 0.76)
    static let canvas = Color(red: 0.94, green: 0.96, blue: 0.98)
}

private enum ClientError: Error {
    case pairing, keychain, request, response, http(Int), disconnected
    var message: String {
        switch self {
        case .pairing: return "Use the complete pairing JSON from Windows: an HTTPS address, token and certificate fingerprint."
        case .keychain: return "The iPhone could not update its saved pairing. Unlock it and try again."
        case .request: return "Use a smaller wishlist containing product links, or refresh the selected product."
        case .response: return "The computer returned an unreadable response. Check its app version and reconnect."
        case .disconnected: return "Connect to your Windows computer first."
        case .http(401): return "Pair again. Windows no longer accepts this pairing."
        case .http(409): return "Computer busy. Reconnect to view its current job."
        case .http(404): return "This job or product is no longer available. Refresh from Windows."
        case .http(413): return "The wishlist is too large. Try fewer products."
        case .http(400): return "Windows could not accept this request. Check the links and try again."
        case .http(let code) where (300..<400).contains(code): return "The connection redirected. Pair directly with the Windows address."
        default: return "Windows is unavailable. Check its connection and reconnect."
        }
    }
}

private struct Pairing: Codable {
    let url: String
    let token: String
    let certificate_sha256: String

    static func validated(_ data: Data) throws -> Pairing {
        guard data.count <= 8192,
              let value = try? JSONDecoder().decode(Pairing.self, from: data),
              var parts = URLComponents(string: value.url),
              parts.scheme?.lowercased() == "https",
              let host = parts.host, !host.isEmpty,
              !host.contains(where: { $0.isWhitespace || $0.isNewline }),
              parts.user == nil, parts.password == nil,
              parts.query == nil, parts.fragment == nil,
              parts.path.isEmpty || parts.path == "/",
              parts.port == nil || (1...65535).contains(parts.port ?? 0),
              value.certificate_sha256.range(of: "^[A-Fa-f0-9]{64}$", options: .regularExpression) != nil,
              value.token.range(of: "^[A-Za-z0-9_-]{43,256}$", options: .regularExpression) != nil else {
            throw ClientError.pairing
        }
        parts.scheme = "https"
        parts.path = ""
        guard let origin = parts.url, origin.host != nil else { throw ClientError.pairing }
        return Pairing(url: origin.absoluteString, token: value.token,
                       certificate_sha256: value.certificate_sha256.lowercased())
    }

    var cacheID: String {
        SHA256.hash(data: Data((url + "|" + certificate_sha256).utf8))
            .map { String(format: "%02x", $0) }.joined()
    }
}

private enum PairingVault {
    static let query: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: "com.thfritzmann.wishlist.companion.pairing",
        kSecAttrAccount as String: "windows"
    ]
    static func read() throws -> Pairing? {
        var request = query
        request[kSecReturnData as String] = true
        request[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(request as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let data = result as? Data else { throw ClientError.keychain }
        return try Pairing.validated(data)
    }
    static func save(_ pairing: Pairing) throws {
        let attributes: [String: Any] = [
            kSecValueData as String: try JSONEncoder().encode(pairing),
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        ]
        var status = SecItemUpdate(query as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound {
            status = SecItemAdd(query.merging(attributes) { _, new in new } as CFDictionary, nil)
        }
        guard status == errSecSuccess else { throw ClientError.keychain }
    }
    static func delete() throws {
        let status = SecItemDelete(query as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else { throw ClientError.keychain }
    }
}

private final class PinnedDelegate: NSObject, URLSessionDelegate, URLSessionTaskDelegate {
    private let host: String
    private let port: Int
    private let pin: String

    init(host: String, port: Int, pin: String) {
        self.host = host.lowercased()
        self.port = port
        self.pin = pin
    }
    func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              challenge.protectionSpace.host.lowercased() == host,
              challenge.protectionSpace.port == port,
              let trust = challenge.protectionSpace.serverTrust,
              let leaf = SecTrustGetCertificateAtIndex(trust, 0) else {
            completionHandler(.cancelAuthenticationChallenge, nil)
            return
        }
        let actual = SHA256.hash(data: SecCertificateCopyData(leaf) as Data)
            .map { String(format: "%02x", $0) }.joined()
        guard actual == pin else {
            completionHandler(.cancelAuthenticationChallenge, nil)
            return
        }
        completionHandler(.useCredential, URLCredential(trust: trust))
    }
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        urlSession(session, didReceive: challenge, completionHandler: completionHandler)
    }
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

private final class WindowsAPI {
    private let pairing: Pairing
    private let session: URLSession
    private let delegate: PinnedDelegate
    private static let unreserved = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")

    init(_ pairing: Pairing) throws {
        guard let origin = URL(string: pairing.url), let host = origin.host else { throw ClientError.pairing }
        self.pairing = pairing
        let pinDelegate = PinnedDelegate(host: host, port: origin.port ?? 443, pin: pairing.certificate_sha256)
        delegate = pinDelegate
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 30
        config.timeoutIntervalForResource = 180
        config.httpCookieStorage = nil
        config.urlCredentialStorage = nil
        config.urlCache = nil
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        session = URLSession(configuration: config, delegate: pinDelegate, delegateQueue: nil)
    }
    func close() { session.invalidateAndCancel() }
    deinit { session.invalidateAndCancel() }
    private func encode(_ value: String) throws -> String {
        guard let encoded = value.addingPercentEncoding(withAllowedCharacters: Self.unreserved) else {
            throw ClientError.request
        }
        return encoded
    }
    func request<T: Decodable>(_ path: [String], method: String = "GET",
                               query: String? = nil, body: Data? = nil) async throws -> T {
        guard var parts = URLComponents(string: pairing.url) else { throw ClientError.pairing }
        parts.percentEncodedPath = "/" + (try path.map { try encode($0) }).joined(separator: "/")
        if let query = query { parts.percentEncodedQuery = "q=" + (try encode(query)) }
        guard let url = parts.url else { throw ClientError.request }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.setValue((parts.host ?? "") + ":" + String(parts.port ?? 443), forHTTPHeaderField: "Host")
        request.setValue("Bearer " + pairing.token, forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body = body {
            guard body.count <= 65_536 else { throw ClientError.request }
            request.httpBody = body
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.setValue(String(body.count), forHTTPHeaderField: "Content-Length")
        }
        let (data, response) = try await session.data(for: request)
        try Task.checkCancellation()
        guard let http = response as? HTTPURLResponse else { throw ClientError.response }
        guard (200..<300).contains(http.statusCode) else { throw ClientError.http(http.statusCode) }
        guard data.count <= 16_777_216,
              let value = try? JSONDecoder().decode(T.self, from: data) else { throw ClientError.response }
        return value
    }
}

private struct WorkProgress: Codable {
    let message: String?
    let stage: String?
    let completed: Int?
    let total: Int?
    let state: String?
}
private struct Job: Codable, Identifiable {
    let id: String
    let kind: String
    let state: String
    let progress: WorkProgress?
    let output: String?
    let warnings: [String]?
    let error: String?
    var isActive: Bool { state == "queued" || state == "running" }
}
private struct ServerStatus: Decodable {
    let version: String
    let active_job: Job?
}
private struct Product: Codable, Identifiable {
    let key: String
    let title: String?
    let url: String?
    let section: String?
    let latest_total: Double?
    let item_price: Double?
    let change: Double?
    let status: String?
    var id: String { key }
    var name: String { title.flatMap { $0.isEmpty ? nil : $0 } ?? "Unnamed product" }
    var link: URL? {
        guard let raw = url, let parts = URLComponents(string: raw),
              let scheme = parts.scheme?.lowercased(), ["http", "https"].contains(scheme),
              parts.host != nil, parts.user == nil, parts.password == nil else { return nil }
        return parts.url
    }
}
private struct HistoryResponse: Decodable { let products: [Product] }
private struct Observation: Decodable {
    let captured_at: String?
    let item_price: Double?
    let delivered_total: Double?
    let currency: String?
}
private struct SeriesResponse: Decodable { let points: [Observation] }
private struct RemovalResponse: Decodable { let removed: Int }
private struct JobRequest: Encodable { let kind: String; let markdown: String? }
private struct OfflineCopy: Codable {
    let connection: String
    let output: String
    let warnings: [String]
    let history: [Product]
    let job: Job?
    let savedAt: Date
}
private enum ProtectedCache {
    static var file: URL? {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first?
            .appendingPathComponent("Wishlist", isDirectory: true).appendingPathComponent("offline.json")
    }
    static func read(for pairing: Pairing) -> OfflineCopy? {
        guard let file = file,
              let size = try? file.resourceValues(forKeys: [.fileSizeKey]).fileSize,
              size <= 20_971_520,
              let data = try? Data(contentsOf: file),
              let copy = try? JSONDecoder().decode(OfflineCopy.self, from: data),
              copy.connection == pairing.cacheID else { return nil }
        return copy
    }
    static func save(_ copy: OfflineCopy) -> Bool {
        guard var file = file, let data = try? JSONEncoder().encode(copy),
              data.count <= 20_971_520 else { return false }
        do {
            try FileManager.default.createDirectory(at: file.deletingLastPathComponent(),
                withIntermediateDirectories: true, attributes: [.protectionKey: FileProtectionType.completeUnlessOpen])
            try data.write(to: file, options: [.atomic, .completeFileProtectionUnlessOpen])
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            try file.setResourceValues(values)
            return true
        } catch { return false }
    }
    static func clear() {
        if let file = file { try? FileManager.default.removeItem(at: file) }
    }
}

@MainActor
private final class WishlistStore: ObservableObject {
    @Published var input = ""
    @Published var searchText = "" { didSet { if searchText != oldValue { scheduleSearch() } } }
    @Published private(set) var hasPairing = false
    @Published private(set) var address = ""
    @Published private(set) var version = ""
    @Published private(set) var reachable = false
    @Published private(set) var connecting = false
    @Published private(set) var submitting = false
    @Published private(set) var historyLoading = false
    @Published private(set) var foreground = false
    @Published private(set) var output = ""
    @Published private(set) var warnings: [String] = []
    @Published private(set) var history: [Product] = []
    @Published private(set) var job: Job?
    @Published private(set) var savedAt: Date?
    @Published private(set) var generation = UUID()
    @Published var errorMessage: String?
    private var pairing: Pairing?
    private var api: WindowsAPI?
    private var historyVisible = false
    private var filtered: [Product]?
    private var filteredQuery = ""
    private var historyRevision = 0
    private var fullHistoryRequest = UUID()
    private var filteredHistoryRequest = UUID()
    private var connectionTask: Task<Void, Never>?
    private var pollingTask: Task<Void, Never>?
    private var actionTask: Task<Void, Never>?
    private var searchTask: Task<Void, Never>?

    init() {
        do {
            if let saved = try PairingVault.read() {
                pairing = saved
                api = try WindowsAPI(saved)
                address = saved.url
                hasPairing = true
                if let copy = ProtectedCache.read(for: saved) {
                    output = copy.output; warnings = copy.warnings; history = copy.history
                    job = copy.job; savedAt = copy.savedAt
                }
            }
        } catch { errorMessage = "Saved pairing could not be read. Paste a fresh pairing code from Windows." }
    }
    var busy: Bool { submitting || job?.isActive == true }
    var canStart: Bool { reachable && foreground && !connecting && !busy }
    var visibleHistory: [Product] {
        let query = String(searchText.prefix(200)).trimmingCharacters(in: .whitespacesAndNewlines)
        if filteredQuery == query, let filtered = filtered { return filtered }
        if query.isEmpty { return history }
        return history.filter { [$0.name, $0.url ?? "", $0.section ?? ""]
            .joined(separator: " ").localizedCaseInsensitiveContains(query) }
    }
    private func current(_ id: UUID) -> Bool { id == generation && foreground && !Task.isCancelled }
    private func cancelTasks() {
        connectionTask?.cancel(); pollingTask?.cancel(); actionTask?.cancel(); searchTask?.cancel()
        connectionTask = nil; pollingTask = nil; actionTask = nil; searchTask = nil
        connecting = false; submitting = false; historyLoading = false
    }
    func resume() {
        guard !foreground else { return }
        foreground = true
        if hasPairing { reconnect() }
    }
    func pause() {
        if foreground { cache() }
        foreground = false
        cancelTasks()
    }
    func savePairing(_ raw: String) -> Bool {
        do {
            let saved = try Pairing.validated(Data(raw.utf8))
            let client = try WindowsAPI(saved)
            try PairingVault.save(saved)
            cancelTasks(); api?.close(); generation = UUID(); ProtectedCache.clear()
            pairing = saved; api = client; address = saved.url; hasPairing = true
            clearPublishedData(); errorMessage = nil
            if foreground { reconnect() }
            return true
        } catch {
            errorMessage = (error as? ClientError)?.message ?? ClientError.pairing.message
            return false
        }
    }
    func disconnect() {
        do { try PairingVault.delete() }
        catch { errorMessage = ClientError.keychain.message; return }
        cancelTasks(); api?.close(); api = nil; pairing = nil; generation = UUID()
        hasPairing = false; address = ""; ProtectedCache.clear(); clearPublishedData(); errorMessage = nil
    }
    private func clearPublishedData() {
        reachable = false; version = ""; output = ""; warnings = []; history = []
        filtered = nil; filteredQuery = ""; job = nil; savedAt = nil; input = ""; searchText = ""
    }
    private func cache() {
        guard let pairing = pairing else { return }
        let date = Date()
        if ProtectedCache.save(OfflineCopy(connection: pairing.cacheID, output: output, warnings: warnings,
                                           history: history, job: job, savedAt: date)) {
            savedAt = date
        }
    }
    private func failure(_ error: Error, id: UUID) {
        guard current(id) else { return }
        reachable = false
        pollingTask?.cancel()
        if let error = error as? ClientError {
            errorMessage = error.message
        } else if let error = error as? URLError,
                  [.serverCertificateUntrusted, .serverCertificateHasBadDate, .serverCertificateHasUnknownRoot,
                   .serverCertificateNotYetValid, .secureConnectionFailed, .cancelled].contains(error.code) {
            errorMessage = "Secure connection failed. Verify the pairing code and pair again if Windows restarted its connection."
        } else {
            errorMessage = "Offline — showing the last saved data. Check that Windows is on and reachable, then reconnect. Work may still be running there."
        }
    }
    func reconnect() {
        guard foreground, let api = api, !connecting, !submitting else { return }
        connectionTask?.cancel(); pollingTask?.cancel()
        let id = generation
        connecting = true; errorMessage = nil
        connectionTask = Task { [weak self] in
            guard let self = self else { return }
            defer { if self.current(id) { self.connecting = false } }
            do {
                let status: ServerStatus = try await api.request(["v1", "status"])
                guard self.current(id) else { return }
                self.reachable = true; self.version = status.version
                if let active = status.active_job {
                    self.accept(active)
                } else if let previous = self.job, previous.isActive {
                    do {
                        let recovered: Job = try await api.request(["v1", "jobs", previous.id])
                        guard self.current(id) else { return }
                        self.accept(recovered)
                    } catch ClientError.http(404) {
                        self.job = nil
                        self.errorMessage = "The previous job is no longer available. Its last saved result is retained."
                    }
                }
                try await self.fetchHistory(api, id: id, query: "")
                guard self.current(id) else { return }
                if self.job?.isActive == true { self.poll() }
                if !self.searchText.isEmpty { self.scheduleSearch() }
            } catch { self.failure(error, id: id) }
        }
    }
    func startResearch() {
        let text = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, text.count <= 50_000,
              text.range(of: "https?://[^\\s<>]+", options: .regularExpression) != nil else {
            errorMessage = "Add product links and keep the wishlist under 50,000 characters."; return
        }
        submit(JobRequest(kind: "research", markdown: text))
    }
    func checkPrices() { submit(JobRequest(kind: "history", markdown: nil)) }
    private func submit(_ request: JobRequest) {
        guard canStart, let api = api else { return }
        let id = generation
        submitting = true; errorMessage = nil
        actionTask = Task { [weak self] in
            guard let self = self else { return }
            defer { if self.current(id) { self.submitting = false } }
            do {
                let body = try JSONEncoder().encode(request)
                let result: Job = try await api.request(["v1", "jobs"], method: "POST", body: body)
                guard self.current(id) else { return }
                self.accept(result)
                if result.isActive { self.poll() }
                else { try await self.fetchHistory(api, id: id, query: "") }
            } catch { self.failure(error, id: id) }
        }
    }
    private func accept(_ value: Job) {
        let previousID = job?.id
        job = value
        if value.kind == "research" && value.state == "complete" {
            output = value.output ?? ""
            warnings = (value.warnings ?? []).reduce(into: []) { list, warning in
                if !list.contains(warning) { list.append(warning) }
            }
        }
        if value.state == "failed" {
            errorMessage = "Windows could not complete this job. Check its local-model or tracking settings."
        }
        if previousID != value.id || !value.isActive { cache() }
    }
    private func poll() {
        pollingTask?.cancel()
        guard foreground, let api = api, let watched = job, watched.isActive else { return }
        let id = generation
        pollingTask = Task { [weak self] in
            guard let self = self else { return }
            do {
                while self.current(id) {
                    try await Task.sleep(nanoseconds: 2_000_000_000)
                    let result: Job = try await api.request(["v1", "jobs", watched.id])
                    guard self.current(id) else { return }
                    self.accept(result)
                    if !result.isActive {
                        try await self.fetchHistory(api, id: id, query: "")
                        if !self.searchText.isEmpty { self.scheduleSearch() }
                        return
                    }
                }
            } catch { self.failure(error, id: id) }
        }
    }
    func cancelSearch() { searchTask?.cancel(); historyLoading = false }
    func showHistory() { historyVisible = true; scheduleSearch() }
    func hideHistory() { historyVisible = false; cancelSearch() }
    func scheduleSearch() {
        searchTask?.cancel()
        filtered = nil
        guard historyVisible, foreground, reachable, let api = api else { return }
        let query = String(searchText.prefix(200)).trimmingCharacters(in: .whitespacesAndNewlines)
        let id = generation
        searchTask = Task { [weak self] in
            guard let self = self else { return }
            do {
                try await Task.sleep(nanoseconds: 300_000_000)
                guard self.current(id) else { return }
                self.historyLoading = true
                defer { if self.current(id) { self.historyLoading = false } }
                try await self.fetchHistory(api, id: id, query: query)
            } catch { self.failure(error, id: id) }
        }
    }
    private func fetchHistory(_ api: WindowsAPI, id: UUID, query: String) async throws {
        let revision = historyRevision
        let requestID = UUID()
        if query.isEmpty { fullHistoryRequest = requestID } else { filteredHistoryRequest = requestID }
        let result: HistoryResponse
        do {
            result = try await api.request(["v1", "history"], query: query)
        } catch {
            if revision != historyRevision ||
                requestID != (query.isEmpty ? fullHistoryRequest : filteredHistoryRequest) { return }
            throw error
        }
        guard current(id), revision == historyRevision,
              requestID == (query.isEmpty ? fullHistoryRequest : filteredHistoryRequest) else { return }
        if query.isEmpty {
            history = result.products; cache()
        } else if query == String(searchText.prefix(200)).trimmingCharacters(in: .whitespacesAndNewlines) {
            filteredQuery = query; filtered = result.products
        }
    }
    func remove(_ product: Product) {
        guard reachable, foreground, !connecting, !submitting, let api = api else { return }
        guard !product.key.isEmpty, product.key.count <= 250 else { errorMessage = ClientError.request.message; return }
        let id = generation
        historyRevision += 1
        submitting = true; errorMessage = nil
        actionTask = Task { [weak self] in
            guard let self = self else { return }
            defer { if self.current(id) { self.submitting = false } }
            do {
                let _: RemovalResponse = try await api.request(["v1", "history", product.key], method: "DELETE")
                guard self.current(id) else { return }
                self.historyRevision += 1
                self.history.removeAll { $0.key == product.key }; self.filtered = nil; self.cache()
                try await self.fetchHistory(api, id: id, query: "")
                if !self.searchText.isEmpty { self.scheduleSearch() }
            } catch { self.failure(error, id: id) }
        }
    }
    func observations(for product: Product) async throws -> [Observation] {
        guard foreground, reachable, let api = api else { throw ClientError.disconnected }
        guard !product.key.isEmpty, product.key.count <= 250 else { throw ClientError.request }
        let id = generation
        let result: SeriesResponse = try await api.request(["v1", "history", product.key])
        guard current(id) else { throw CancellationError() }
        return result.points
    }
}

private func money(_ value: Double?) -> String {
    guard let value = value, value.isFinite, value > 0 else { return "Not verified" }
    return value.formatted(.currency(code: "USD"))
}

private struct ConnectionBanner: View {
    @EnvironmentObject private var store: WishlistStore
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Label(store.connecting ? "Connecting securely" : store.reachable ? "Windows connected" :
                        store.hasPairing ? (store.savedAt == nil ? "Windows unavailable" : "Offline · cached data") : "Pair with Windows",
                      systemImage: store.reachable ? "checkmark.shield.fill" : "desktopcomputer")
                    .font(.subheadline.weight(.semibold))
                Spacer()
                if store.connecting { ProgressView() }
                else if store.hasPairing {
                    Button("Reconnect", action: store.reconnect).font(.subheadline)
                        .disabled(!store.foreground || store.submitting)
                }
            }
            if let error = store.errorMessage { Text(error).font(.footnote).foregroundStyle(.secondary) }
            if !store.reachable, let date = store.savedAt {
                Text("Saved \(date.formatted(date: .abbreviated, time: .shortened))")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        .padding().background(.white, in: RoundedRectangle(cornerRadius: 16))
    }
}

private struct JobCard: View {
    let job: Job
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Label(job.kind == "history" ? "Checking History prices" : "Product research",
                  systemImage: job.kind == "history" ? "chart.line.uptrend.xyaxis" : "sparkle.magnifyingglass")
                .font(.headline)
            Text(job.progress?.message?.isEmpty == false ? job.progress?.message ?? "" :
                    job.isActive ? "Waiting for Windows…" : job.state == "complete" ? "Finished on Windows" : "Check the Windows app")
                .font(.subheadline).foregroundStyle(.secondary)
            if job.isActive {
                if let total = job.progress?.total, total > 0, let completed = job.progress?.completed {
                    ProgressView(value: Double(min(max(0, completed), total)), total: Double(total))
                    Text("\(min(max(0, completed), total)) of \(total)").font(.caption).monospacedDigit()
                } else {
                    HStack { ProgressView(); Text("Working on Windows").font(.caption) }
                }
                Text("Updates pause when this app closes; work continues on Windows.")
                    .font(.caption).foregroundStyle(.secondary)
            } else {
                Label(job.state == "complete" ? "Complete · review results and unavailable prices" : "Could not complete",
                      systemImage: job.state == "complete" ? "checkmark.circle.fill" : "exclamationmark.triangle")
                    .font(.caption)
            }
        }
        .padding().background(.white, in: RoundedRectangle(cornerRadius: 16))
    }
}

private struct ResearchView: View {
    @EnvironmentObject private var store: WishlistStore
    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    ConnectionBanner()
                    VStack(alignment: .leading, spacing: 12) {
                        Text("Find your next good buy").font(.title2.bold())
                        Text("Paste product links or a wishlist. Windows checks the exact product elsewhere and up to ten alternatives.")
                            .font(.subheadline).foregroundStyle(.secondary)
                        TextEditor(text: $store.input)
                            .font(.body.monospaced()).frame(minHeight: 160)
                            .scrollContentBackground(.hidden)
                            .padding(8).background(Palette.canvas, in: RoundedRectangle(cornerRadius: 10))
                            .accessibilityLabel("Product links or wishlist Markdown")
                            .textInputAutocapitalization(.never).autocorrectionDisabled()
                        Button(action: store.startResearch) {
                            Label("Find similar products", systemImage: "sparkle.magnifyingglass").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.borderedProminent).controlSize(.large)
                        .disabled(!store.canStart || store.input.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                    .padding().background(.white, in: RoundedRectangle(cornerRadius: 16))
                    if let job = store.job { JobCard(job: job) }
                    if !store.warnings.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            Label("Review these notes", systemImage: "exclamationmark.triangle").font(.headline)
                            ForEach(store.warnings, id: \.self) { Text($0).font(.footnote) }
                        }.padding().background(.white, in: RoundedRectangle(cornerRadius: 16))
                    }
                    if !store.output.isEmpty {
                        VStack(alignment: .leading, spacing: 12) {
                            HStack {
                                Text("Last research results").font(.headline)
                                Spacer()
                                ShareLink(item: store.output) { Label("Share", systemImage: "square.and.arrow.up") }
                            }
                            Text(store.output).font(.system(.body, design: .monospaced))
                                .textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                        }.padding().background(.white, in: RoundedRectangle(cornerRadius: 16))
                    }
                    Text("Research, daily checks and Telegram run on your computer. Keep it on and reachable.")
                        .font(.footnote).foregroundStyle(.secondary)
                }.padding()
            }
            .background(Palette.canvas).scrollDismissesKeyboard(.interactively)
            .navigationTitle("Wishlist")
        }
    }
}

private struct HistoryView: View {
    @EnvironmentObject private var store: WishlistStore
    @State private var removal: Product?
    @State private var confirmRemoval = false
    var body: some View {
        NavigationStack {
            List {
                Section { ConnectionBanner().listRowInsets(EdgeInsets()).listRowBackground(Color.clear) }
                if let job = store.job, job.kind == "history" {
                    Section { JobCard(job: job).listRowInsets(EdgeInsets()).listRowBackground(Color.clear) }
                }
                Section {
                    Button(action: store.checkPrices) {
                        Label("Check prices now", systemImage: "arrow.clockwise")
                    }.disabled(!store.canStart)
                    Text("This extra check leaves the Windows daily schedule unchanged.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
                Section {
                    if store.historyLoading { ProgressView("Loading History…") }
                    if store.visibleHistory.isEmpty {
                        Text(store.searchText.isEmpty ? "Products researched on Windows appear here." : "No matching products in the available History.")
                            .foregroundStyle(.secondary)
                    }
                    ForEach(store.visibleHistory) { product in
                        NavigationLink {
                            ProductDetail(product: product)
                        } label: {
                            VStack(alignment: .leading, spacing: 6) {
                                Text(product.name).font(.headline).foregroundStyle(Palette.ink)
                                if let section = product.section, !section.isEmpty {
                                    Text(section).font(.caption).foregroundStyle(.secondary)
                                }
                                Text("Item \(money(product.item_price))").font(.subheadline)
                                Text("Delivered estimate \(money(product.latest_total))")
                                    .font(.subheadline.weight(.medium))
                                if let status = product.status, !status.isEmpty {
                                    Text(status).font(.caption).foregroundStyle(.secondary).lineLimit(3)
                                }
                            }.padding(.vertical, 5)
                        }
                        .swipeActions(allowsFullSwipe: false) {
                            Button("Remove") { removal = product; confirmRemoval = true }
                                .tint(.red).disabled(!store.reachable || store.connecting || store.submitting)
                        }
                    }
                } header: { Text(store.reachable ? "Shared watched products" : "Saved watched products") }
            }
            .scrollContentBackground(.hidden).background(Palette.canvas)
            .scrollDismissesKeyboard(.interactively).navigationTitle("History")
            .searchable(text: $store.searchText, prompt: "Products, stores or sections")
            .onAppear(perform: store.showHistory).onDisappear(perform: store.hideHistory)
            .refreshable { store.reconnect() }
            .confirmationDialog("Remove from shared History?", isPresented: $confirmRemoval,
                                titleVisibility: .visible, presenting: removal) { product in
                Button("Remove product", role: .destructive) { store.remove(product) }
                    .disabled(!store.reachable || store.connecting || store.submitting)
                Button("Cancel", role: .cancel) {}
            } message: { product in
                Text("\(product.name) will also be removed from the Windows watchlist and future price alerts.")
            }
        }
    }
}

private struct ObservationRow: Identifiable {
    let id = UUID()
    let point: Observation
}
private struct ProductDetail: View {
    @EnvironmentObject private var store: WishlistStore
    let product: Product
    @State private var rows: [ObservationRow] = []
    @State private var loading = true
    @State private var message: String?
    var body: some View {
        List {
            Section {
                Text(product.name).font(.title3.bold())
                Text("Item \(money(product.item_price))")
                Text("Delivered estimate \(money(product.latest_total))")
                if let link = product.link { Link("Open original product", destination: link) }
            }
            Section("Recorded observations") {
                if loading { ProgressView("Loading observations…") }
                if let message = message { Text(message).font(.footnote).foregroundStyle(.secondary) }
                ForEach(rows) { row in
                    VStack(alignment: .leading, spacing: 5) {
                        Text(row.point.captured_at ?? "Date unavailable").font(.caption).foregroundStyle(.secondary)
                        if row.point.currency == nil || row.point.currency == "USD" {
                            Text("Item \(money(row.point.item_price))")
                            Text("Delivered estimate \(money(row.point.delivered_total))")
                        } else { Text("Currency not verified for this observation") }
                    }
                }
                if !loading && rows.isEmpty && message == nil { Text("No observations available yet.").foregroundStyle(.secondary) }
            }
        }
        .navigationTitle("Product").navigationBarTitleDisplayMode(.inline)
        .task(id: product.key) {
            loading = true
            do {
                let points = try await store.observations(for: product)
                guard !Task.isCancelled else { return }
                rows = points.reversed().map { ObservationRow(point: $0) }
            } catch {
                guard !Task.isCancelled else { return }
                message = (error as? ClientError)?.message ?? "Observations are unavailable. Reconnect and open this product again."
            }
            loading = false
        }
    }
}

private struct ConnectView: View {
    @EnvironmentObject private var store: WishlistStore
    @State private var pairingText = ""
    @State private var confirmDisconnect = false
    var body: some View {
        NavigationStack {
            Form {
                Section { ConnectionBanner() }
                Section("Your Windows computer") {
                    if store.hasPairing {
                        Label(store.address, systemImage: "desktopcomputer").textSelection(.enabled)
                        if !store.version.isEmpty { Text("Wishlist \(store.version)").foregroundStyle(.secondary) }
                        Button("Test connection", action: store.reconnect)
                            .disabled(store.connecting || store.submitting)
                        Button("Forget pairing and saved data", role: .destructive) { confirmDisconnect = true }
                    } else {
                        Text("Start the phone connection in Windows, then paste its pairing JSON here.")
                    }
                }
                Section("Pair or update connection") {
                    SecureField("Paste pairing JSON", text: $pairingText)
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                        .privacySensitive().accessibilityHint("The code includes a private access token.")
                    Button("Save pairing securely") {
                        if store.savePairing(pairingText) { pairingText = "" }
                    }
                    .disabled(pairingText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    Text("The pairing code is saved only in this iPhone’s Keychain. A changed Windows address or certificate requires a new code.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
                Section("How it works") {
                    Label("Windows runs Mellum, daily price checks and Telegram.", systemImage: "desktopcomputer")
                    Label("Keep the computer on and reachable on your private network.", systemImage: "wifi")
                    Label("The last results and History remain available offline.", systemImage: "tray")
                    Text("Leaving a tab or closing the phone app does not cancel work already started on Windows.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
            }
            .scrollDismissesKeyboard(.interactively).navigationTitle("Connect")
            .confirmationDialog("Forget this computer?", isPresented: $confirmDisconnect, titleVisibility: .visible) {
                Button("Forget pairing and saved data", role: .destructive) { pairingText = ""; store.disconnect() }
                Button("Cancel", role: .cancel) {}
            } message: { Text("This removes the saved connection and offline copies from this iPhone. Windows work continues.") }
            .onDisappear { pairingText = "" }
        }
    }
}

@main
@MainActor
struct WishlistApp: App {
    @StateObject private var store = WishlistStore()
    @Environment(\.scenePhase) private var scenePhase
    var body: some Scene {
        WindowGroup {
            TabView {
                ResearchView().tabItem { Label("Research", systemImage: "sparkle.magnifyingglass") }
                HistoryView().id(store.generation).tabItem { Label("History", systemImage: "chart.line.uptrend.xyaxis") }
                ConnectView().tabItem { Label("Connect", systemImage: "link") }
            }
            .environmentObject(store).tint(Palette.blue).foregroundStyle(Palette.ink)
            .preferredColorScheme(.light)
            .onAppear { store.resume() }.onDisappear { store.pause() }
            .onChange(of: scenePhase) { phase in
                if phase == .active { store.resume() } else { store.pause() }
            }
        }
    }
}
