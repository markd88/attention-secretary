import AppKit
import UserNotifications

final class StatusItem: NSObject {
    let client: ServiceClient
    let workWindow: WorkWindow
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private var state = "idle"
    private var timer: Timer?
    private var notificationsEnabled = false
    private var delivering = Set<String>()
    private let petToggle = NSMenuItem(title: L("隐藏桌宠"), action: nil, keyEquivalent: "")
    var pet: PetWindow? { didSet { pet?.onSkinChange = { [weak self] _ in self?.refreshSkinMenu() }; refreshSkinMenu() } }
    private let skinMenu = NSMenu()
    private let statusLine = NSMenuItem(title: "", action: nil, keyEquivalent: "")
    private var dot: StatusDot = .none
    private var lastCompleted: Int?
    private var lastCelebration = Date.distantPast
    private var connected = false
    private var workStopped=false
    private var stopConfirmed=false
    private var resumeChecked=false  // opening Attention means "run": a stop left over from earlier is undone once
    init(client: ServiceClient, workWindow: WorkWindow) {
        self.client = client; self.workWindow = workWindow
        super.init()
        notificationsEnabled=UserDefaults.standard.bool(forKey:"notificationsEnabled")
        UNUserNotificationCenter.current().getNotificationSettings { settings in
            DispatchQueue.main.async {
                self.notificationsEnabled=self.notificationsEnabled && (settings.authorizationStatus == .authorized || settings.authorizationStatus == .provisional)
            }
        }
        // The dev build says so next to its mark, so it is never mistaken for the stable app beside it.
        item.button?.imagePosition = AppChannel.current.isDev ? .imageLeft : .imageOnly
        if AppChannel.current.isDev { item.button?.title = "DEV" }
        setStatus(L("正在连接"), .none)
        statusLine.isEnabled = false
        statusLine.target = self
        petToggle.target = self; petToggle.action = #selector(togglePet)
        buildMenu()
        timer = Timer.scheduledTimer(withTimeInterval: 10, repeats: true) { [weak self] _ in self?.refresh() }
        refresh()
    }
    /// The menu is rebuilt whenever the interface language changes.
    private func buildMenu() {
        let menu = item.menu ?? NSMenu()
        // Detach reusable entries and submenus before rebuilding their labels.
        for entry in menu.items { entry.submenu = nil }
        menu.removeAllItems()
        menu.addItem(statusLine)
        menu.addItem(.separator())
        func add(_ title: String, _ action: Selector) { let entry = NSMenuItem(title: title, action: action, keyEquivalent: ""); entry.target = self; menu.addItem(entry) }
        add(L("打开工作窗口"), #selector(openWindow))
        add(L("启用系统通知"), #selector(enableNotifications))
        menu.addItem(petToggle)
        let skins = NSMenuItem(title: L("桌宠形象"), action: nil, keyEquivalent: "")
        skinMenu.removeAllItems()
        for skin in PetSkin.allCases {
            let entry = NSMenuItem(title: skin.title, action: #selector(chooseSkin(_:)), keyEquivalent: "")
            entry.target = self; entry.representedObject = skin.rawValue
            skinMenu.addItem(entry)
        }
        skins.submenu = skinMenu
        menu.addItem(skins)
        menu.addItem(.separator())
        add(L("退出 Attention"),#selector(quitAttention))
        item.menu = menu
        refreshSkinMenu()
        petToggle.title = (pet?.isVisible ?? true) ? L("隐藏桌宠") : L("显示桌宠")
    }
    /// Called with the Host's language on every status poll; the rest of the app follows through onLanguageChange.
    var onLanguageChange: (() -> Void)?
    private func followLanguage(_ value: String?) {
        guard let value, AppLanguage.set(value) else { return }
        DispatchQueue.main.async { self.buildMenu(); self.onLanguageChange?() }
    }
    @objc func openWindow() { workWindow.open() }
    /// The yellow line: open the window where the problem can be dealt with.
    @objc func goToStatus() { workWindow.goToStatus() }
    /// The menu enables an item that has an action, so the line gets one only while it is yellow.
    private var failedPolls = 0
    private var needsUser = false { didSet { DispatchQueue.main.async {
        self.statusLine.action = self.needsUser ? #selector(self.goToStatus) : nil
        self.statusLine.isEnabled = self.needsUser
    } } }
    func refresh() {
        client.connect { result in
            // One failed poll (every 10 s) says nothing; three in a row (~30 s, as the window) do.
            guard case .success(let endpoint) = result else {
                self.failedPolls += 1
                if self.failedPolls >= 3 { self.needsUser = false; self.setConnected(false); self.setStatus(L("后台已停止"), .off); self.setPet(.sleep) }
                return
            }
            self.setConnected(true)
            self.workWindow.reconnect(endpoint)
            self.client.request(path: "/v1/status") { result in
                guard case .success(let status) = result, let service = status["service"] as? [String: Any] else {
                    self.failedPolls += 1
                    if self.failedPolls >= 3 { self.needsUser = false; self.setStatus(L("连接中断"), .off) }
                    return
                }
                self.failedPolls = 0
                self.workStopped=service["work_stopped"] as? Bool ?? false
                self.stopConfirmed=service["stop_confirmed"] as? Bool ?? false
                let stopConfirmed=self.stopConfirmed
                if !self.resumeChecked {
                    self.resumeChecked = true
                    if self.workStopped && stopConfirmed {
                        self.client.request(path:"/v1/control",body:["action":"start_work"]) { _ in self.refresh() }
                        return
                    }
                }
                self.state = service["state"] as? String ?? "idle"
                self.followLanguage(service["language"] as? String)
                // Same three states as the window's badge, computed once by the Host.
                let secretary = service["secretary"] as? [String: Any] ?? [:]
                let reason = secretary["reason"] as? String
                self.needsUser = (secretary["state"] as? String) == "attention"
                if self.workStopped {
                    self.setStatus(stopConfirmed ? L("后台工作已停止，记录仍可查看") : L("Attention 没能停下来，还没退出，再试一次。"),.off);self.setPet(.sleep)
                } else if self.needsUser {
                    // The tool can't be started, the secretary keeps failing to reply, or it is waiting for the user's
                    // answer: clicking the line goes there.
                    let line = reason == "not_started" ? L("秘书没能启动") : reason == "waiting_on_you" ? L("秘书在等你回答") : L("秘书最近没能回复")
                    self.setStatus(line, .problem); self.setPet(.attention)
                } else {
                    let working = (secretary["state"] as? String) == "working"
                    // Something waiting on the user outranks work in progress: attention is the point of the pet.
                    let waiting = (service["waiting_on_you"] as? Int ?? 0) > 0
                    if waiting {
                        let decisions = service["pending_decision_count"] as? Int ?? 0
                        let results = service["results_to_review_count"] as? Int ?? 0
                        let message = results == 0 && decisions > 0 ? L("有 {n} 件事等你拍板", ["n": String(decisions)]) : decisions == 0 && results > 0 ? L("有 {n} 份成果待查看", ["n": String(results)]) : L("有待决策事项和成果，打开首页查看")
                        self.setStatus(message + (working ? L("，秘书工作中") : ""), .waiting)
                    } else {
                        self.setStatus(working ? L("秘书工作中") : L("秘书休息中"), working ? .working : .none)
                    }
                    // Accepted through the secretary (the user said so in chat) rather than the button: celebrate on growth.
                    if let done = service["completed_count"] as? Int {
                        if let last = self.lastCompleted, done > last, Date().timeIntervalSince(self.lastCelebration) > 15 { self.celebrate() }
                        self.lastCompleted = done
                    }
                    self.setPet(waiting ? .attention : working ? .running : .idle)
                }
                if self.notificationsEnabled, let messages = status["notifications"] as? [[String: Any]] { self.deliver(messages) }
            }
        }
    }
    /// Menu bar: just the A mark, with a small dot for the state; the words are in the menu. No tooltip: macOS can miss
    /// the pointer leaving the icon, and then every poll that sets one pops it up again wherever the pointer is.
    func setStatus(_ text: String, _ value: StatusDot) {
        DispatchQueue.main.async {
            self.statusLine.title = text
            let name = AppChannel.current.isDev ? "Attention Dev · " : (AppLanguage.current == "zh" ? "Attention 留意 · " : "Attention · ")
            self.item.button?.setAccessibilityLabel(name + text)
            if self.item.button?.image == nil || self.dot != value {
                self.dot = value
                self.item.button?.image = StatusMark.image(dot: value)
            }
            let title = AppChannel.current.isDev ? "DEV" : ""
            if self.item.button?.title != title { self.item.button?.title = title }
        }
    }
    private func setPet(_ state: PetState) {
        DispatchQueue.main.async { self.pet?.pet.setBase(state) }
    }
    /// The user just marked something done: the only moment the pet celebrates.
    func celebrate() {
        DispatchQueue.main.async { self.lastCelebration = Date(); self.pet?.pet.play(.complete, duration: 3) }
    }
    @objc func chooseSkin(_ sender: NSMenuItem) {
        if let raw = sender.representedObject as? String, let skin = PetSkin(rawValue: raw) { pet?.setSkin(skin) }
    }
    private func refreshSkinMenu() {
        let current = PetSkin.saved.rawValue
        for entry in skinMenu.items { entry.state = (entry.representedObject as? String) == current ? .on : .off }
    }
    func setPetVisible(_ visible: Bool) {
        UserDefaults.standard.set(!visible, forKey: "petHidden")
        if visible { pet?.start() } else { pet?.stop() }
        petToggle.title = visible ? L("隐藏桌宠") : L("显示桌宠")
        workWindow.petVisible = visible
    }
    @objc func togglePet() { setPetVisible(!(pet?.isVisible ?? false)) }
    private func setConnected(_ value: Bool) {
        connected = value
    }
    @objc func quitAttention() {NSApp.terminate(nil)}
    @objc func enableNotifications() {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { granted, error in
            DispatchQueue.main.async { self.notificationsEnabled = granted; UserDefaults.standard.set(granted,forKey:"notificationsEnabled");self.refresh() }
        }
    }
    private func deliver(_ messages: [[String: Any]]) {
        for message in messages {
            guard let id = message["message_id"] as? String, !delivering.contains(id) else { continue }
            delivering.insert(id)
            let content = UNMutableNotificationContent()
            content.title = "Attention"
            content.body = L("有待决策事项或成果，请打开工作窗口查看。") // Never mirror private task text into notifications.
            UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: id, content: content, trigger: nil)) { error in
                DispatchQueue.main.async {
                    if error != nil { self.delivering.remove(id); return }
                    self.client.request(path: "/v1/delivery/\(id)/ack", body: [:]) { result in self.delivering.remove(id) }
                }
            }
        }
    }
}


enum StatusDot { case none, working, waiting, problem, off
    var color: NSColor? {
        switch self {
        case .none: return nil
        case .working: return NSColor(calibratedRed: 0.11, green: 0.62, blue: 0.46, alpha: 1)   // green: the secretary is working
        case .waiting: return NSColor(calibratedRed: 0.94, green: 0.62, blue: 0.15, alpha: 1)   // amber: something needs you
        case .problem: return NSColor(calibratedRed: 0.89, green: 0.29, blue: 0.29, alpha: 1)   // red: it could not start
        case .off: return NSColor.secondaryLabelColor                                             // gray: offline or stopped
        }
    }
}

/// The A mark from the logo, tinted to the menu bar's light or dark appearance like a system icon.
enum StatusMark {
    /// The logo's A (with its small triangle), a black-on-clear PNG in Resources, drawn in the menu bar's text colour.
    private static let mark: NSImage? = Bundle.main.url(forResource: "MenuMark", withExtension: "png").flatMap(NSImage.init(contentsOf:))

    static func image(dot: StatusDot) -> NSImage {
        let image = NSImage(size: NSSize(width: 24, height: 18), flipped: false) { _ in
            let glyph = NSRect(x: 1, y: 2, width: 16.2, height: 14)
            if let mark {
                // Draw the mark, then paint the menu bar's label colour into its shape only (follows light and dark).
                NSGraphicsContext.current?.saveGraphicsState()
                mark.draw(in: glyph)
                NSColor.labelColor.set()
                glyph.fill(using: .sourceIn)
                NSGraphicsContext.current?.restoreGraphicsState()
            }
            if let color = dot.color {
                color.setFill()
                NSBezierPath(ovalIn: NSRect(x: 18.4, y: 2, width: 4.6, height: 4.6)).fill()
            }
            return true
        }
        image.isTemplate = false
        return image
    }
}
