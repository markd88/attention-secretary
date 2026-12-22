import Foundation
import Darwin

struct ServiceEndpoint: Decodable {
    let origin: String
    let bootID: String
    let capability: String
    let pid: Int
    let processIdentity: String
    enum CodingKeys: String, CodingKey {
        case origin, pid
        case bootID = "boot_id", capability = "ui_capability", processIdentity = "process_identity"
    }
    static func load(from file: URL) throws -> ServiceEndpoint {
        var cursor = file
        while cursor.path != "/" {
            var info = stat()
            guard lstat(cursor.path, &info) == 0, (info.st_mode & S_IFMT) != S_IFLNK else { throw LocalError.invalidEndpoint }
            cursor.deleteLastPathComponent()
        }
        var info = stat()
        guard lstat(file.path, &info) == 0, info.st_uid == getuid(), (info.st_mode & S_IFMT) == S_IFREG,
              (info.st_mode & 0o077) == 0, info.st_size <= 16384 else { throw LocalError.invalidEndpoint }
        let endpoint = try JSONDecoder().decode(ServiceEndpoint.self, from: Data(contentsOf: file))
        guard let url = URLComponents(string: endpoint.origin), url.scheme == "http", url.host == "127.0.0.1",
              let port = url.port, (1...65535).contains(port), url.user == nil, url.password == nil,
              url.path.isEmpty, url.query == nil, url.fragment == nil,
              endpoint.capability.count >= 32, !endpoint.bootID.isEmpty, endpoint.pid > 0,
              !endpoint.processIdentity.isEmpty else { throw LocalError.invalidEndpoint }
        return endpoint
    }
    func allowsProjectPicker(_ url: URL, isMainFrame: Bool) -> Bool {
        return isMainFrame && contains(url) && (url.path.isEmpty || url.path == "/")
    }
    func allowsExternalLink(_ target: URL, from source: URL, isMainFrame: Bool, userActivated: Bool) -> Bool {
        guard userActivated, allowsProjectPicker(source, isMainFrame: isMainFrame),
              let parts = URLComponents(url: target, resolvingAgainstBaseURL: false),
              ["https", "http"].contains(parts.scheme ?? ""), let host = parts.host, !host.isEmpty,
              parts.user == nil, parts.password == nil, !contains(target) else { return false }
        if host == "discord.gg" {
            return parts.scheme == "https" && parts.port == nil && parts.query == nil && parts.fragment == nil
                && parts.path.range(of: "^/[A-Za-z0-9_-]{2,100}$", options: .regularExpression) != nil
        }
        return true
    }
    func contains(_ url: URL) -> Bool {
        guard let expected = URLComponents(string: origin), let actual = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return false }
        return actual.scheme == expected.scheme && actual.host == expected.host && actual.port == expected.port && actual.user == nil && actual.password == nil
    }
}

enum LocalError: Error { case invalidEndpoint, serviceUnavailable, invalidResponse, invalidInstallLocation, invalidLaunchAgent }

/// Which build this is: the stable app, or the dev app its author tries changes in. Fixed when the app is built: only a
/// dev build's Info.plist carries `AttentionChannel = dev`; anything else is stable. The two never share a background
/// service or a data folder, so both can be installed and running at once.
struct AppChannel: Equatable {
    let isDev: Bool
    static let stable = AppChannel(isDev: false)
    static let dev = AppChannel(isDev: true)
    var serviceLabel: String { isDev ? "ai.attention.host.dev" : "ai.attention.host" }
    var launchAgentName: String { serviceLabel + ".plist" }
    func runtimeRoot(home: URL) -> URL { home.appendingPathComponent(isDev ? ".attention-dev" : ".attention") }
    func launchAgent(home: URL) -> URL { home.appendingPathComponent("Library/LaunchAgents/" + launchAgentName) }
    /// A window title or other name with the dev build's name in it: "Attention · …" becomes "Attention Dev · …".
    func brand(_ text: String) -> String {
        guard isDev, let range = text.range(of: "Attention") else { return text }
        return text.replacingCharacters(in: range, with: "Attention Dev")
    }
    static func from(info: [String: Any]?) -> AppChannel { info?["AttentionChannel"] as? String == "dev" ? .dev : .stable }
    static var current: AppChannel { from(info: Bundle.main.infoDictionary) }
}

struct BackgroundStopState {
    let stopped: Bool
    let confirmed: Bool
    static let running = BackgroundStopState(stopped: false, confirmed: false)
    static func load(root: URL, uid: UInt32 = getuid()) -> BackgroundStopState {
        let database = root.appendingPathComponent("runtime/runtime.sqlite3").standardizedFileURL
        var info = stat()
        guard lstat(database.path, &info) == 0,
              (info.st_mode & S_IFMT) == S_IFREG,
              info.st_uid == uid,
              (info.st_mode & 0o077) == 0,
              info.st_size <= 16 * 1024 * 1024,
              FileManager.default.isExecutableFile(atPath: "/usr/bin/sqlite3") else { return .running }
        let process = Process()
        let output = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/sqlite3")
        process.arguments = ["-readonly", database.path, "SELECT value_json FROM settings WHERE key='background_user_stopped' LIMIT 1;"]
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        process.environment = ProcessInfo.processInfo.environment.filter { ["PATH", "HOME", "LANG", "TMPDIR"].contains($0.key) }
        do {
            try process.run()
            DispatchQueue.global().asyncAfter(deadline: .now() + 2) {
                if process.isRunning { process.terminate() }
            }
            process.waitUntilExit()
            guard process.terminationStatus == 0 else { return .running }
            let data = output.fileHandleForReading.readDataToEndOfFile()
            guard data.count <= 4096,
                  let text = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !text.isEmpty,
                  let json = try JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any] else { return .running }
            return BackgroundStopState(stopped: json["stopped"] as? Bool == true, confirmed: json["confirmed"] as? Bool == true)
        } catch {
            return .running
        }
    }
}

struct BackgroundLocalState {
    let hasLaunchAgent: Bool
    let stopState: BackgroundStopState
    static func load(root: URL, home: URL, uid: UInt32 = getuid(), channel: AppChannel = .current) -> BackgroundLocalState {
        let plist = channel.launchAgent(home: home)
        var info = stat()
        let hasLaunchAgent = lstat(plist.path, &info) == 0 && (info.st_mode & S_IFMT) == S_IFREG && info.st_uid == uid
        return BackgroundLocalState(hasLaunchAgent: hasLaunchAgent, stopState: BackgroundStopState.load(root: root, uid: uid))
    }
}

/// Another copy of Attention owns the background service: its LaunchAgent runs that copy's backend. Only a copy in a
/// stable location (Applications or ~/Applications) other than `bundle` counts; nil when this copy is the one, or unknown.
func serviceOwnerBundle(bundle: URL, home: URL, channel: AppChannel = .current) -> URL? {
    let stable = [URL(fileURLWithPath:"/Applications"), home.appendingPathComponent("Applications")].map { $0.standardizedFileURL }
    let me = bundle.standardizedFileURL
    guard stable.contains(me.deletingLastPathComponent()) else { return nil }
    let plist = channel.launchAgent(home: home)
    guard let data = try? Data(contentsOf: plist),
          let body = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
          body["Label"] as? String == channel.serviceLabel,
          let binary = (body["ProgramArguments"] as? [String])?.first else { return nil }
    let owner = URL(fileURLWithPath: binary).standardizedFileURL   // <app>/Contents/Resources/backend/<name>
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    guard owner != me, owner.pathExtension == "app", stable.contains(owner.deletingLastPathComponent()),
          FileManager.default.fileExists(atPath: owner.path) else { return nil }
    return owner
}

struct BackgroundStartPlan {
    let executable: URL
    let arguments: [String]
    let fallbackArguments: [String]?
    static func make(bundle: URL, root: URL, home: URL, uid: UInt32 = getuid(), channel: AppChannel = .current) throws -> BackgroundStartPlan {
        let bundle = bundle.standardizedFileURL
        let stable = [URL(fileURLWithPath:"/Applications"),home.appendingPathComponent("Applications")]
        guard bundle == bundle.resolvingSymlinksInPath(), bundle.pathExtension == "app",
              root.standardizedFileURL == channel.runtimeRoot(home: home).standardizedFileURL else {throw LocalError.invalidEndpoint}
        guard stable.contains(where: {bundle.deletingLastPathComponent() == $0.standardizedFileURL}) else {throw LocalError.invalidInstallLocation}
        let backend=bundle.appendingPathComponent("Contents/Resources/backend/attention-backend")
        guard FileManager.default.isExecutableFile(atPath:backend.path) else {throw LocalError.serviceUnavailable}
        let plist=channel.launchAgent(home: home)
        var info=stat()
        if lstat(plist.path,&info)==0 {
            guard (info.st_mode & S_IFMT)==S_IFREG,info.st_uid==uid,(info.st_mode & 0o077)==0,info.st_size<=16384,
                  let body=try PropertyListSerialization.propertyList(from:Data(contentsOf:plist),format:nil) as? [String:Any],
                  body["Label"] as? String == channel.serviceLabel,
                  let args=body["ProgramArguments"] as? [String],let binary=args.first,
                  URL(fileURLWithPath:binary).standardizedFileURL==backend,
                  let rootIndex=args.firstIndex(of:"--root-dir"),rootIndex+1<args.count,URL(fileURLWithPath:args[rootIndex+1]).standardizedFileURL==root.standardizedFileURL else {throw LocalError.invalidLaunchAgent}
            return BackgroundStartPlan(executable:URL(fileURLWithPath:"/bin/launchctl"),arguments:["kickstart","gui/\(uid)/\(channel.serviceLabel)"],fallbackArguments:["bootstrap","gui/\(uid)",plist.path])
        }
        return BackgroundStartPlan(executable:backend,arguments:["install","--root-dir",root.path,"--confirm-install","--enable-model"],fallbackArguments:nil)
    }
}

struct UpdateLaunchPlan {
    /// download: fetch and verify the new version in the background, reporting progress as JSON lines.
    /// install: put the downloaded version in place and restart (the user chose 重启并更新).
    enum Step { case download, install }
    let executable:URL
    let arguments:[String]
    static func make(bundle:URL,root:URL,home:URL,node:URL,version:String,step:Step = .download,channel:AppChannel = .current) throws -> UpdateLaunchPlan {
        // The dev app is never updated: `attention update` would replace it with the stable release.
        guard !channel.isDev else {throw LocalError.invalidEndpoint}
        let stable=[URL(fileURLWithPath:"/Applications"),home.appendingPathComponent("Applications")]
        let bundle=bundle.standardizedFileURL
        guard bundle == bundle.resolvingSymlinksInPath(), bundle.pathExtension == "app",
              stable.contains(where:{bundle.deletingLastPathComponent() == $0.standardizedFileURL}),
              root.standardizedFileURL == home.appendingPathComponent(".attention").standardizedFileURL,
              version.range(of:"^(0|[1-9][0-9]*)[.](0|[1-9][0-9]*)[.](0|[1-9][0-9]*)$",options:.regularExpression) != nil,
              node.isFileURL,FileManager.default.isExecutableFile(atPath:node.path) else {throw LocalError.invalidEndpoint}
        let script=bundle.appendingPathComponent("Contents/Resources/updater/bin/attention.js")
        guard FileManager.default.fileExists(atPath:script.path) else {throw LocalError.serviceUnavailable}
        let mode = step == .download ? ["--download","--progress"] : ["--install-downloaded"]
        return UpdateLaunchPlan(executable:node,arguments:[script.path,"update","--from-app",bundle.path,"--version",version]+mode)
    }
}

struct AppSettings {
    let root: URL
    let snapshotPath: URL?
    let quitAfterSnapshot: Bool
    init(arguments: [String] = CommandLine.arguments, channel: AppChannel = .current) {
        func value(_ name: String) -> String? {
            guard let index = arguments.firstIndex(of: name), index + 1 < arguments.count else { return nil }
            return arguments[index + 1]
        }
        root = URL(fileURLWithPath: value("--runtime-root") ?? channel.runtimeRoot(home: FileManager.default.homeDirectoryForCurrentUser).path)
        snapshotPath = value("--snapshot").map { URL(fileURLWithPath: $0) }
        quitAfterSnapshot = arguments.contains("--quit-after-snapshot")
    }
    var endpointFile: URL { root.appendingPathComponent("runtime/endpoint.json") }
}

/// Did macOS ask the app to quit because the Mac is shutting down, restarting or logging out? The quit event says why;
/// the user's own quit (⌘Q, the menu, the Dock) carries no such reason.
func quitsWithSystem(_ event: NSAppleEventDescriptor?) -> Bool {
    guard let event, event.eventClass == 0x61657674, event.eventID == 0x71756974, // 'aevt' 'quit'
          let why = event.attributeDescriptor(forKeyword: 0x7768793F) ?? event.paramDescriptor(forKeyword: 0x7768793F) // 'why?'
    else { return false }
    let shutDown: OSType = 0x73687574, restart: OSType = 0x72657374, logOut: OSType = 0x726C676F // 'shut' 'rest' 'rlgo'
    return [shutDown, restart, logOut].contains(why.typeCodeValue) || [shutDown, restart, logOut].contains(why.enumCodeValue)
}
