import AppKit
import WebKit
import UniformTypeIdentifiers

final class WorkWindow: NSObject, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    enum DisconnectedState {
        case firstStart
        case startFailed
        case needsApplicationsInstall
        var title: String {
            switch self {
            case .firstStart: return "先让秘书上班"
            case .startFailed: return "秘书启动失败"
            case .needsApplicationsInstall: return "请先放到应用程序目录"
            }
        }
        var message: String {
            switch self {
            case .firstStart:
                return "Attention 还没启动过后台。点“开始上班”后，后台会在登录后自动运行；模型连接和信任要求仍会在工作窗口说明。"
            case .startFailed:
                return "刚才没能把秘书叫起来。点“重试上班”再试一次；如果还是不行，再检查当前安装是否只有一个。"
            case .needsApplicationsInstall:
                return "Attention 需要放在“应用程序”目录，才能稳定启动后台并在登录后自动运行。"
            }
        }
        var buttonTitle: String {
            switch self {
            case .firstStart: return "开始上班"
            case .startFailed: return "重试上班"
            case .needsApplicationsInstall: return "在访达中显示"
            }
        }
    }
    let client: ServiceClient
    let settings: AppSettings
    private let window: NSWindow
    private let web: WKWebView
    private var endpoint: ServiceEndpoint?
    private var captured = false
    private var disconnectedState: DisconnectedState = .firstStart
    /// Called when the user marks an item done in the window.
    var onCompleted: (() -> Void)?
    /// Settings' "显示桌宠" switch; the app keeps the page in sync when the menu bar or the pet itself changes it.
    var onPetVisible: ((Bool) -> Void)?
    var petVisible = true { didSet { pushPetVisible() } }
    private func pushPetVisible() {
        web.evaluateJavaScript("window.ddSetPetVisible && window.ddSetPetVisible(\(petVisible));", completionHandler: nil)
    }
    init(client: ServiceClient, settings: AppSettings) {
        self.client = client; self.settings = settings
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        web = WKWebView(frame: .zero, configuration: config)
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1180, height: 800), styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        super.init()
        window.title = AppChannel.current.brand(L("Attention · 工作窗口"))
        window.isReleasedWhenClosed = false
        window.delegate=self
        window.minSize = NSSize(width: 680, height: 480)
        window.center()
        window.contentView = web
        web.navigationDelegate = self; web.uiDelegate = self
        config.userContentController.add(self, name: "selectProject")
        config.userContentController.add(self, name: "selectTaskWorkspace")
        config.userContentController.add(self, name: "openExecution")
        config.userContentController.add(self, name: "selectProfile")
        config.userContentController.add(self, name: "exportLedger")
        config.userContentController.add(self, name: "itemCompleted")
        config.userContentController.add(self, name: "updateApp")
        config.userContentController.add(self, name: "cancelUpdate")
        config.userContentController.add(self, name: "installUpdate")
        config.userContentController.add(self, name: "revealWorkspace")
        config.userContentController.add(self, name: "setPetVisible")
    }
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let endpoint = endpoint, let url = message.frameInfo.request.url,
              endpoint.allowsProjectPicker(url, isMainFrame: message.frameInfo.isMainFrame) else { return }
        if message.name=="selectTaskWorkspace" {
            guard let body=message.body as? [String:String],let mode=body["mode"],let token=body["token"],
                  ["existing","new"].contains(mode),UUID(uuidString:token) != nil else {return}
            let panel:NSSavePanel
            if mode=="existing" {
                let open=NSOpenPanel();open.canChooseFiles=false;open.canChooseDirectories=true
                open.allowsMultipleSelection=false;open.canCreateDirectories=true;panel=open  // "New Folder" for a new project
            } else {
                let save=NSSavePanel();save.nameFieldStringValue="Attention-work";save.canCreateDirectories=false
                panel=save
            }
            panel.prompt=L(mode=="new" ? "选择新目录位置":"选择文件夹")
            panel.beginSheetModal(for:window) {response in
                guard response == .OK,let selected=panel.url,
                      let data=try? JSONSerialization.data(withJSONObject:[token,selected.path]),
                      let encoded=String(data:data,encoding:.utf8) else {return}
                // Fill the form only. The user still saves through revision-checked API;
                // opening a picker neither creates directories nor grants execution rights.
                self.web.evaluateJavaScript("window.ddSetTaskWorkspacePath && window.ddSetTaskWorkspacePath(...\(encoded));",completionHandler:nil)
            }
            return
        }
        if message.name=="updateApp" || message.name=="installUpdate" {
            guard let version=message.body as? String else {return}
            let step: UpdateLaunchPlan.Step = message.name=="updateApp" ? .download : .install
            // Only the version the backend itself found on the release page, never one the page names on its own.
            client.request(path:"/v1/updates/check",body:[:]) {result in
                guard case .success(let state)=result,state["latest"] as? String == version else {return}
                self.runUpdate(step, version: version)
            }
            return
        }
        if message.name=="cancelUpdate" { updateCancelled = true; updateDownload?.terminate(); return }
        if message.name == "itemCompleted" { onCompleted?(); return }
        if message.name == "setPetVisible" { if let visible = message.body as? Bool { onPetVisible?(visible) }; return }
        if message.name == "revealWorkspace" {
            // Only a task's own folder inside Attention's workspaces; nothing else on disk is opened from the page.
            guard let path = message.body as? String else { return }
            let root = settings.root.appendingPathComponent("workspaces").standardizedFileURL.resolvingSymlinksInPath()
            let folder = URL(fileURLWithPath: path).standardizedFileURL.resolvingSymlinksInPath()
            var isDirectory: ObjCBool = false
            guard folder.path.hasPrefix(root.path + "/"),
                  FileManager.default.fileExists(atPath: folder.path, isDirectory: &isDirectory), isDirectory.boolValue else { return }
            NSWorkspace.shared.open(folder)
            return
        }
        if message.name == "exportLedger" {
            let completed: (Result<Data,Error>)->Void = { result in
                guard case .success(let data) = result else {
                    let alert = NSAlert(); alert.messageText = L("导出没成功：连不上 Attention 后台。重新打开 Attention 后再试。")
                    alert.beginSheetModal(for: self.window); return
                }
                let panel = NSSavePanel(); panel.nameFieldStringValue = "secretary-ledger.md"
                panel.beginSheetModal(for: self.window) { response in
                    guard response == .OK, let selected = panel.url else { return }
                    do {
                        try data.write(to: selected, options: .atomic)
                        // Say where it went: the page shows it in place of the row's "Markdown 文件" for a few seconds.
                        if let json = try? JSONSerialization.data(withJSONObject: [selected.path]), let text = String(data: json, encoding: .utf8) {
                            self.web.evaluateJavaScript("window.ddExported && window.ddExported(\(text)[0]);", completionHandler: nil)
                        }
                    }
                    catch {
                        let alert = NSAlert(); alert.messageText = L("这个位置存不了，换个文件夹试试。")
                        alert.beginSheetModal(for: self.window)
                    }
                }
            }
            client.exportLedger(completion:completed)
            return
        }
        if message.name == "openExecution" {
            guard let body = message.body as? [String: String], let path = body["path"] else { return }
            let target = URL(fileURLWithPath: path).standardizedFileURL
            let resolved = target.resolvingSymlinksInPath()
            let root = settings.root.appendingPathComponent("runtime/interactive").resolvingSymlinksInPath().standardizedFileURL
            guard target == resolved, target.deletingLastPathComponent() == root, target.pathExtension == "command",
                  FileManager.default.isExecutableFile(atPath: target.path),
                  let attributes = try? FileManager.default.attributesOfItem(atPath: target.path),
                  let permissions = attributes[.posixPermissions] as? NSNumber,
                  permissions.intValue & 0o077 == 0 else { return }
            NSWorkspace.shared.open(target)
            return
        }
        guard message.name == "selectProject" || message.name == "selectProfile" else { return }
        let choosingProfile = message.name == "selectProfile"
        let panel = NSOpenPanel(); panel.canChooseDirectories = !choosingProfile; panel.canChooseFiles = choosingProfile
        panel.allowsMultipleSelection = false; panel.prompt = choosingProfile ? L("选择连接配置") : L("选择项目")
        if choosingProfile { panel.allowedContentTypes = [.json] }
        panel.beginSheetModal(for: window) { response in
            guard response == .OK, let selected = panel.url,
                  let data = try? JSONSerialization.data(withJSONObject: [selected.path]), let encoded = String(data: data, encoding: .utf8) else { return }
            let callback = choosingProfile ? "ddSetProfilePath" : "ddSetProjectPath"
            self.web.evaluateJavaScript("window.\(callback) && window.\(callback)(\(encoded)[0]);", completionHandler: nil)
        }
    }
    func windowWillClose(_ notification:Notification) {
        NSApp.setActivationPolicy(.accessory)
        if !UserDefaults.standard.bool(forKey:"windowCloseExplained") && !settings.quitAfterSnapshot {
            UserDefaults.standard.set(true,forKey:"windowCloseExplained")
            DispatchQueue.main.async {
                let alert=NSAlert();alert.messageText=L("窗口已关闭，后台工作没有停止")
                alert.informativeText=L("可从菜单栏重新打开。要停止秘书和执行任务，请选择“退出 Attention”。")
                alert.runModal()
            }
        }
    }
    /// Open the window where the secretary's badge points (the start check, Settings or the secretary's terminal).
    func goToStatus() {
        open()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) {
            self.web.evaluateJavaScript("window.ddGoToStatus && window.ddGoToStatus();", completionHandler: nil)
        }
    }
    func open() {
        NSApp.setActivationPolicy(.regular)
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        // A start is under way (a Dock click while Attention starts): just bring the window forward. Starting again
        // sent another start request and reloaded the screen, restarting the logo or the first-run steps.
        if starting { return }
        web.evaluateJavaScript("window.ddWindowOpened && window.ddWindowOpened();",completionHandler:nil)
        client.connect { result in
            switch result {
            // Same background as the page already shows: keep the page (and the tab the user is on); it refreshes
            // itself through ddWindowOpened. Only a restarted background or the disconnected screen loads it anew.
            case .success(let endpoint): self.reconnect(endpoint)
            case .failure:
                if self.userQuitBefore() {
                    // Set up before, only stopped: no setup steps, just the logo while the background wakes up.
                    self.showRelaunch()
                    self.startBackground(shownAt: Date(), minimum: WorkWindow.relaunchMinimum)
                    return
                }
                self.showDisconnected(self.defaultDisconnectedState())
            }
        }
    }
    func reconnect(_ value: ServiceEndpoint) { if endpoint?.bootID != value.bootID { load(value) } }
    private func load(_ endpoint: ServiceEndpoint) {
        window.contentView = web
        self.endpoint = endpoint
        guard let data = try? JSONSerialization.data(withJSONObject: [endpoint.origin, endpoint.capability]),
              let encoded = String(data: data, encoding: .utf8) else { return }
        let source = "(() => { const [origin, capability] = \(encoded); if (location.origin !== origin) return; const bind = () => window.ddSetCapability && window.ddSetCapability(capability); if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind, {once:true}); else bind(); })();"
        web.configuration.userContentController.removeAllUserScripts()
        web.configuration.userContentController.addUserScript(WKUserScript(source: source, injectionTime: .atDocumentEnd, forMainFrameOnly: true))
        web.load(URLRequest(url: URL(string: endpoint.origin)!))
    }
    /// Quitting Attention stops the background and leaves a "user stopped" mark. Opening the app again is the user
    /// asking for work, so start right away instead of asking for another click.
    private func userQuitBefore() -> Bool {
        BackgroundStopState.load(root: settings.root).stopped
    }
    private func defaultDisconnectedState() -> DisconnectedState {
        let home = FileManager.default.homeDirectoryForCurrentUser
        let local = BackgroundLocalState.load(root: settings.root, home: home)
        return local.hasLaunchAgent ? .startFailed : .firstStart
    }
    private func selectableLabel(_ text: String, font: NSFont, wrapping: Bool = false) -> NSTextField {
        let field = wrapping ? NSTextField(wrappingLabelWithString: L(text)) : NSTextField(labelWithString: L(text))
        field.font = font
        field.isSelectable = true
        field.isEditable = false
        field.isBezeled = false
        field.drawsBackground = false
        field.allowsEditingTextAttributes = false
        if wrapping {
            field.maximumNumberOfLines = 0
            field.lineBreakMode = .byWordWrapping
        }
        return field
    }
    private func showDisconnected(_ state: DisconnectedState) {
        // App-owned welcome screen: no task state, capability or remote content. Same look as the web welcome screen,
        // which takes over at step 3 once the background service is up.
        web.configuration.userContentController.removeAllUserScripts()
        endpoint = nil
        disconnectedState = state
        window.contentView = web
        web.loadHTMLString(WelcomePage.html(state: state), baseURL: nil)
    }
    /// Advance the welcome screen's bar while the Mac app does steps 1 and 2 itself.
    private func welcomeProgress(_ step: Int, _ text: String) {
        guard let data = try? JSONSerialization.data(withJSONObject: [L(text)]), let json = String(data: data, encoding: .utf8) else { return }
        web.evaluateJavaScript("window.progress && window.progress(\(step), \(json)[0]);", completionHandler: nil)
    }
    /// Each setup step stays up at least this long, even when the work behind it is done sooner, so the user can
    /// read it; the bar may run a little behind the background. A failure shows at once.
    static let stepMinimum: TimeInterval = 1.0
    /// A relaunch's logo screen stays at least this long, so a fast start doesn't flash it.
    static let relaunchMinimum: TimeInterval = 0.8
    /// The background is being started (from the first-run steps or a relaunch), until the window opens or it fails.
    private var starting = false
    @objc private func handleDisconnectedAction() {
        switch disconnectedState {
        case .needsApplicationsInstall:
            NSWorkspace.shared.activateFileViewerSelecting([Bundle.main.bundleURL])
        case .firstStart, .startFailed:
            guard !starting else { return }   // a second click on the start button while it runs
            starting = true                   // from the first step on, so a Dock click doesn't reset the steps
            welcomeProgress(1, "准备工作目录…")
            DispatchQueue.main.asyncAfter(deadline: .now() + WorkWindow.stepMinimum) {
                self.welcomeProgress(2, "正在启动本地后台…")
                self.starting = false   // handed over to startBackground, which holds it until the start ends
                self.startBackground(shownAt: Date(), minimum: WorkWindow.stepMinimum)
            }
        }
    }
    private func showRelaunch() {
        web.configuration.userContentController.removeAllUserScripts()
        endpoint = nil
        window.contentView = web
        web.loadHTMLString(WelcomePage.relaunchHTML(line: L("正在叫醒秘书")), baseURL: nil)
    }
    /// Start the background, then open the work window once the current screen has been up for `minimum` seconds.
    private func startBackground(shownAt: Date, minimum: TimeInterval) {
        guard !starting else { return }
        starting = true
        client.startBackground { result in
            switch result {
            case .success:
                self.client.request(path:"/v1/control",body:["action":"start_work"]) { result in
                    guard case .success = result else { self.starting = false; self.showDisconnected(.startFailed); return }
                    let wait = max(0, minimum - Date().timeIntervalSince(shownAt))
                    DispatchQueue.main.asyncAfter(deadline: .now() + wait) {
                        self.starting = false
                        self.window.contentView = self.web; self.open()
                    }
                }
            case .failure(let error):
                self.starting = false
                if case LocalError.invalidInstallLocation = error { self.showDisconnected(.needsApplicationsInstall) }
                else { self.showDisconnected(.startFailed) }
            }
        }
    }
    // ---- Updating: download in the background, then install by itself once the secretary is idle ------------------
    // Both steps run the updater with JSON events on stdout, passed on to the page (ddUpdateEvent). The window is
    // covered only when the install really starts ("installing"); while it waits for idle the user keeps working.
    private var updateDownload: Process?
    private var updateInstall: Process?
    // Set the moment a step is asked for (finding Node.js takes a moment): the page and the finished download may
    // both ask for the install, and the updater must run once.
    private var updateDownloadPending = false
    private var updateInstallPending = false
    private var updateOutput = Data()
    private var updateCancelled = false
    private var updateInstalling = false
    private func updateEvent(_ event: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: event), let json = String(data: data, encoding: .utf8) else { return }
        web.evaluateJavaScript("window.ddUpdateEvent && window.ddUpdateEvent(\(json));", completionHandler: nil)
    }
    private func runUpdate(_ step: UpdateLaunchPlan.Step, version: String) {
        if step == .download { if updateDownloadPending || updateInstallPending { return }; updateDownloadPending = true }
        else { if updateInstallPending { return }; updateInstallPending = true }
        let finish = { if step == .download { self.updateDownloadPending = false } else { self.updateInstallPending = false } }
        client.updatePlan(version: version, step: step) { result in
            guard case .success(let plan) = result else {
                finish(); self.updateEvent(["event": "failed", "message": L("没法开始更新：需要装好 Node.js。")]); return
            }
            let process = Process(); process.executableURL = plan.executable; process.arguments = plan.arguments
            process.standardError = FileHandle.nullDevice
            let pipe = Pipe(); process.standardOutput = pipe
            self.updateOutput = Data()
            pipe.fileHandleForReading.readabilityHandler = { handle in
                let data = handle.availableData
                if data.isEmpty { handle.readabilityHandler = nil; return }
                DispatchQueue.main.async { self.readUpdateOutput(data, version: version) }
            }
            if step == .download { self.updateCancelled = false; self.updateDownload = process }
            else { self.updateInstalling = false; self.updateInstall = process }
            process.terminationHandler = { finished in DispatchQueue.main.async {
                finish()
                if step == .download {
                    self.updateDownload = nil
                    if self.updateCancelled { self.updateEvent(["event": "cancelled"]) }
                    else if finished.terminationStatus != 0 { self.updateEvent(["event": "failed"]) }
                    return
                }
                self.updateInstall = nil
                guard finished.terminationStatus != 0 else { return }
                if self.updateInstalling {
                    // Still here after the install started: it didn't go through and the old version is back.
                    self.open()
                    let alert = NSAlert(); alert.messageText = L("更新没有完成，现在用的还是原来的版本。"); alert.beginSheetModal(for: self.window)
                }
            }}
            do { try process.run() } catch {
                finish()
                if step == .download { self.updateDownload = nil } else { self.updateInstall = nil }
                self.updateEvent(["event": "failed"])
            }
        }
    }
    private func readUpdateOutput(_ data: Data, version: String) {
        updateOutput.append(data)
        if updateOutput.count > 65536 { updateOutput.removeAll() }   // the updater writes short lines; never buffer more
        while let newline = updateOutput.firstIndex(of: 0x0A) {
            let line = updateOutput.subdata(in: updateOutput.startIndex..<newline)
            updateOutput.removeSubrange(updateOutput.startIndex...newline)
            guard let event = (try? JSONSerialization.jsonObject(with: line)) as? [String: Any] else { continue }
            switch event["event"] as? String {
            case "ready": updateEvent(event); runUpdate(.install, version: version)   // downloaded: install when idle
            case "installing": updateInstalling = true; showUpdating(version)
            default: if !updateInstalling { updateEvent(event) }
            }
        }
    }
    private func showUpdating(_ version: String) {
        web.configuration.userContentController.removeAllUserScripts()
        endpoint = nil
        window.contentView = web
        web.loadHTMLString(WelcomePage.relaunchHTML(line: String(format: L("正在更新到 %@"), version)), baseURL: nil)
    }
    func applyLanguage() { window.title = AppChannel.current.brand(L("Attention · 工作窗口")) }
    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else { decisionHandler(.cancel); return }
        if url.absoluteString == "about:blank" { decisionHandler(.allow); return }
        if endpoint == nil, url.scheme == "attention", url.host == "action" { handleDisconnectedAction(); decisionHandler(.cancel); return }
        if let endpoint = endpoint, endpoint.contains(url), url.path.isEmpty || url.path == "/" { decisionHandler(.allow); return }
        if let endpoint = endpoint, let source = navigationAction.sourceFrame.request.url,
           endpoint.allowsExternalLink(url, from: source, isMainFrame: navigationAction.sourceFrame.isMainFrame,
                                       userActivated: navigationAction.navigationType == .linkActivated) { NSWorkspace.shared.open(url) }
        decisionHandler(.cancel)
    }
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let endpoint = endpoint, let target = navigationAction.request.url, let source = navigationAction.sourceFrame.request.url,
           endpoint.allowsExternalLink(target, from: source, isMainFrame: navigationAction.sourceFrame.isMainFrame,
                                       userActivated: navigationAction.navigationType == .linkActivated) { NSWorkspace.shared.open(target) }
        return nil
    }
    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        guard let endpoint = endpoint, let url = frame.request.url,
              endpoint.allowsProjectPicker(url, isMainFrame: frame.isMainFrame) else { completionHandler(false); return }
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: L("确认"))
        alert.addButton(withTitle: L("取消"))
        alert.beginSheetModal(for: window) { result in completionHandler(result == .alertFirstButtonReturn) }
    }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        pushPetVisible()
        guard let path = settings.snapshotPath, endpoint != nil, !captured else { return }
        // Snapshot only this app's view, never the user's desktop or other windows.
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) {
            webView.takeSnapshot(with: nil) { image, error in
                guard let image = image, let tiff = image.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff),
                      let png = rep.representation(using: .png, properties: [:]) else { return }
                do { try png.write(to: path, options: .atomic); self.captured = true; if self.settings.quitAfterSnapshot { NSApp.terminate(nil) } }
                catch { NSLog("App-view snapshot could not be saved") }
            }
        }
    }
}


/// The first screen: logo, welcome, and a progress bar for the setup steps. The Mac app shows it before the
/// background service exists (steps 1-2); the web page's checklist takes over from step 3 on.
enum WelcomePage {
    /// The web checklist's steps: 准备工作目录, 启动本地后台, 选择 AI 工具, 检查版本, 叫醒秘书.
    static let steps = 5
    /// The A logo from Resources, inlined so the generated page needs no file access.
    static let logo: String = {
        guard let url = Bundle.main.url(forResource: "Logo", withExtension: "png"), let data = try? Data(contentsOf: url) else { return "" }
        return "data:image/png;base64," + data.base64EncodedString()
    }()
    static func html(state: WorkWindow.DisconnectedState) -> String {
        func esc(_ text: String) -> String {
            text.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;").replacingOccurrences(of: ">", with: "&gt;")
        }
        var title = L("欢迎使用 Attention"), sub = L("把注意力留给决策。"), failedStep = 0, failText = "", detail = ""
        switch state {
        case .firstStart: break
        case .startFailed: failedStep = 2; failText = L(state.title); detail = L(state.message); sub = ""
        case .needsApplicationsInstall: failedStep = 1; failText = L(state.title); detail = L(state.message); sub = ""
        }
        let bar = failedStep > 0 ? "<div class='bar'><div class='fill failed' style='width:\(Int(Double(failedStep) / Double(steps) * 100))%'></div></div>" : "<div class='bar' id='bar' hidden><div class='fill' id='fill'></div></div>"
        let step = failedStep > 0 ? "<div class='step'><span class='count'>\(failedStep)/\(steps)</span>\(esc(failText))</div><div class='detail'>\(esc(detail))</div>" : "<div class='step' id='step'></div>"
        return """
        <!doctype html><html><head><meta charset='utf-8'><style>
        html,body{margin:0;height:100%;background:#f7f7f6;color:#1d1d1f;font:15px -apple-system,BlinkMacSystemFont,sans-serif;-webkit-user-select:text}
        main{height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;padding:32px;box-sizing:border-box}
        h1{font-size:32px;font-weight:600;letter-spacing:-0.5px;margin:24px 0 10px;text-align:center}.cn{margin-left:.3em;font-weight:400;opacity:.55}
        .sub{font-size:14px;color:#6e6e73;margin:0 0 30px;text-align:center;max-width:440px;line-height:1.6}
        .bar{width:420px;max-width:90%;height:3px;background:#e6e6e6;border-radius:2px;overflow:hidden;margin-top:24px}
        .fill{height:100%;width:0;background:#1d1d1f;transition:width .5s ease}.fill.failed{background:#e24b4a}
        .step{margin-top:24px;font-size:15px;min-height:22px;font-variant-numeric:tabular-nums;text-align:center}.count{margin-right:10px}
        .detail{margin-top:10px;max-width:440px;font-size:13px;line-height:1.7;color:#6e6e73;text-align:center}
        a.go{display:inline-block;margin-top:18px;background:#1d1d1f;color:#fff;text-decoration:none;border-radius:8px;padding:8px 26px;font-size:14px}
        </style></head><body><main>
        <img src='\(WelcomePage.logo)' width='72' height='72' alt=''>
        <h1>\(esc(title))\(AppLanguage.current == "zh" && title == L("欢迎使用 Attention") ? "<span class='cn'>留意</span>" : "")</h1>\(sub.isEmpty ? "" : "<p class='sub' id='sub'>\(esc(sub))</p>")
        \(bar)\(step)
        <a class='go' id='go' href='attention://action'>\(esc(L(state.buttonTitle == "开始上班" ? "开始" : state.buttonTitle)))</a>
        </main><script>
        window.progress = function(n, text) {
          var bar = document.getElementById('bar'), fill = document.getElementById('fill'), step = document.getElementById('step');
          var sub = document.getElementById('sub'), go = document.getElementById('go');
          if (!bar || !fill || !step) return;
          bar.hidden = false; if (sub) sub.style.visibility = 'hidden'; if (go) go.style.display = 'none';
          fill.style.width = Math.round(n / \(steps) * 100) + '%';
          step.innerHTML = ''; var c = document.createElement('span'); c.className = 'count'; c.textContent = n + '/\(steps)';
          step.appendChild(c); step.appendChild(document.createTextNode(text));
        };
        </script></body></html>
        """
    }
    /// Reopening after the background was stopped, or restarting to update: the logo breathing and one line.
    static func relaunchHTML(line text: String) -> String {
        let line = text.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
        return """
        <!doctype html><html><head><meta charset='utf-8'><style>
        html,body{margin:0;height:100%;background:#f7f7f6;color:#1d1d1f;font:15px -apple-system,BlinkMacSystemFont,sans-serif}
        main{height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center}
        @keyframes breathe{0%,100%{transform:scale(1);opacity:1}50%{transform:scale(1.05);opacity:.85}}
        @keyframes dots{0%{content:''}25%{content:'.'}50%{content:'..'}75%,100%{content:'...'}}
        img{width:72px;height:72px;animation:breathe 2.4s ease-in-out infinite}
        p{margin:22px 0 0}.dots::after{content:'';display:inline-block;width:1.2em;text-align:left;animation:dots 1.6s steps(1) infinite}
        @media (prefers-reduced-motion: reduce){img{animation:none}.dots::after{animation:none;content:'…'}}
        @media (prefers-color-scheme: dark){html,body{background:#1a221d;color:#e7ede7}}
        </style></head><body><main role='status'>
        <img src='\(WelcomePage.logo)' alt=''><p>\(line)<span class='dots'></span></p>
        </main></body></html>
        """
    }
}
