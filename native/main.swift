import AppKit

final class AppDelegate: NSObject, NSApplicationDelegate {
    private var client: ServiceClient!
    private var workWindow: WorkWindow!
    private var statusItem: StatusItem!
    private var pet: PetWindow!
    private var quitting=false
    func applicationShouldTerminate(_ sender:NSApplication)->NSApplication.TerminateReply {
        if CommandLine.arguments.contains("--quit-after-snapshot") {return .terminateNow} // isolated capture must not stop its test Host
        // Shutting down, restarting, logging out: a question here would hold up the whole Mac until someone clicks it.
        let withSystem=quitsWithSystem(NSAppleEventManager.shared().currentAppleEvent)
        if quitting {return withSystem ? .terminateLater : .terminateCancel}
        if withSystem {
            quitting=true
            // Quit even if the stop isn't confirmed: the service saves what is unfinished before it closes anything.
            client.stopForExit(limit:20) { _ in sender.reply(toApplicationShouldTerminate:true) }
            return .terminateLater
        }
        let alert=NSAlert();alert.messageText=L("退出 Attention？")
        alert.informativeText=L("秘书和正在跑的任务会停下，记录都会保留。")
        alert.addButton(withTitle:L("退出 Attention"));alert.addButton(withTitle:L("取消"))
        let answer=alert.runModal()
        if quitting {return .terminateLater} // the Mac began shutting down while the question was open
        guard answer == .alertFirstButtonReturn else {return .terminateCancel}
        quitting=true
        client.stopForExit { result in
            switch result {
            case .success:sender.reply(toApplicationShouldTerminate:true)
            case .failure:
                self.quitting=false;sender.reply(toApplicationShouldTerminate:false)
                let error=NSAlert();error.messageText=L("Attention 没能停下来，还没退出，再试一次。")
                error.runModal()
            }
        }
        return .terminateLater
    }
    func applicationDidFinishLaunching(_ notification: Notification) {
        if let owner = serviceOwnerBundle(bundle: Bundle.main.bundleURL, home: FileManager.default.homeDirectoryForCurrentUser) {
            // A second copy: the background service belongs to the other one. Send the user there; start nothing here.
            NSApp.activate(ignoringOtherApps: true)
            let alert = NSAlert(); alert.messageText = L("这台电脑上有两份 Attention")
            alert.informativeText = L("正在用的是 {path}。这一份没在用，打开那一份就好；这一份可以移到废纸篓，数据不受影响。", ["path": owner.path])
            alert.addButton(withTitle: L("打开正在用的那一份")); alert.addButton(withTitle: L("在访达中显示这一份"))
            if alert.runModal() == .alertFirstButtonReturn { NSWorkspace.shared.open(owner) }
            else { NSWorkspace.shared.activateFileViewerSelecting([Bundle.main.bundleURL]) }
            exit(0)
        }
        let settings = AppSettings()
        client = ServiceClient(settings: settings)
        workWindow = WorkWindow(client: client, settings: settings)
        statusItem = StatusItem(client: client, workWindow: workWindow)
        pet = PetWindow(open: { [weak self] in self?.workWindow.open() },
                        hide: { [weak self] in self?.statusItem.setPetVisible(false) })
        statusItem.pet = pet
        workWindow.onCompleted = { [weak self] in self?.statusItem.celebrate() }
        workWindow.onPetVisible = { [weak self] visible in self?.statusItem.setPetVisible(visible) }
        statusItem.onLanguageChange = { [weak self] in
            NSApp.mainMenu = editMenu()
            self?.workWindow.applyLanguage()
        }
        statusItem.setPetVisible(!UserDefaults.standard.bool(forKey: "petHidden"))
        workWindow.open()
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool { workWindow.open(); return true }
}
/// Standard Edit commands. A menu-bar-only app shows no menu bar, but macOS still routes ⌘C/⌘V/⌘A/⌘Z
/// through the main menu; without it, copy and paste do nothing in the window and its terminals.
func editMenu() -> NSMenu {
    let main = NSMenu()
    let applicationItem=NSMenuItem(),application=NSMenu(title:"Attention")
    application.addItem(withTitle:L("关闭工作窗口"),action:#selector(NSWindow.performClose(_:)),keyEquivalent:"w")
    application.addItem(withTitle:L("退出 Attention"),action:#selector(NSApplication.terminate(_:)),keyEquivalent:"q")
    applicationItem.submenu=application;main.addItem(applicationItem)
    let editItem = NSMenuItem()
    let edit = NSMenu(title: L("编辑"))
    edit.addItem(withTitle: L("撤销"), action: Selector(("undo:")), keyEquivalent: "z")
    let redo = edit.addItem(withTitle: L("重做"), action: Selector(("redo:")), keyEquivalent: "z")
    redo.keyEquivalentModifierMask = [.command, .shift]
    edit.addItem(.separator())
    edit.addItem(withTitle: L("剪切"), action: #selector(NSText.cut(_:)), keyEquivalent: "x")
    edit.addItem(withTitle: L("复制"), action: #selector(NSText.copy(_:)), keyEquivalent: "c")
    edit.addItem(withTitle: L("粘贴"), action: #selector(NSText.paste(_:)), keyEquivalent: "v")
    edit.addItem(withTitle: L("全选"), action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
    editItem.submenu = edit
    main.addItem(editItem)
    return main
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.mainMenu = editMenu()
app.run()
