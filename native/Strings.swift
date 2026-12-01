import Foundation

/// Interface language for the native shell (menu bar, pet menu, Edit menu, alerts). Chinese is the source text; the
/// table below maps it for English. The language follows the user's choice in Settings (read from the Host's status);
/// before the Host answers, the last known choice or macOS's preferred language is used.
enum AppLanguage {
    private static let key = "uiLanguage"
    static var current: String = {
        if let saved = UserDefaults.standard.string(forKey: key), ["zh", "en"].contains(saved) { return saved }
        return (Locale.preferredLanguages.first ?? "zh").hasPrefix("zh") ? "zh" : "en"
    }()
    /// Returns true when the language changed.
    @discardableResult
    static func set(_ value: String) -> Bool {
        guard ["zh", "en"].contains(value), value != current else { return false }
        current = value
        UserDefaults.standard.set(value, forKey: key)
        return true
    }
}

func L(_ text: String, _ values: [String: String] = [:]) -> String {
    var result = AppLanguage.current == "en" ? (englishStrings[text] ?? text) : text
    for (name, value) in values { result = result.replacingOccurrences(of: "{\(name)}", with: value) }
    return result
}

let englishStrings: [String: String] = [
    // menu bar
    "选择文件夹": "Choose folder",
    "选择新目录位置": "Choose new folder location",
    "更新 Attention？": "Update Attention?",
    "开始更新": "Start update",
    "无法启动更新：需要稳定安装位置和可用 Node.js。": "Cannot start update. Install in Applications and ensure Node.js is available.",
    "等待当前工作空闲后验证并更新，保留数据；未发送的输入会阻止更新。更新失败请重新打开查看，必要时恢复安装事务。": "Wait for work to be idle, verify and update while keeping data. Unsent input blocks updating. If it fails, reopen and review; recover the installation transaction if needed.",
    "更新未完成，旧安装和数据请先核对；不要反复更新。": "Update incomplete. Check the previous installation and data before retrying.",
    "关闭工作窗口": "Close work window",
    "退出 Attention": "Quit Attention",
    "退出 Attention？": "Quit Attention?",
    "退出会停止秘书和 Attention 管理的执行任务；已保存记录保留。未保存的生成内容可能中断。": "Quitting stops the secretary and Attention-managed tasks. Saved records are kept; unsaved generation may be interrupted.",
    "后台停止未确认，Attention 尚未退出。请重试。": "Background stop is unconfirmed. Attention has not quit; please retry.",
    "后台工作已停止，记录仍可查看": "Background work stopped; saved records remain available",
    "窗口已关闭，后台工作没有停止": "Window closed; background work continues",
    "可从菜单栏重新打开。要停止秘书和执行任务，请选择“退出 Attention”。": "Reopen from the menu bar. To stop the secretary and tasks, choose Quit Attention.",
    "正在连接": "Connecting",
    "打开工作窗口": "Open work window",
    "启用系统通知": "Turn on notifications",
    "桌宠形象": "Pet",
    "隐藏桌宠": "Hide pet",
    "显示桌宠": "Show pet",
    "启动后台": "Start background service",
    "上班": "Start work",
    "先让秘书上班": "Start the secretary first",
    "Attention 还没启动过后台。点“开始上班”后，后台会在登录后自动运行；模型连接和信任要求仍会在工作窗口说明。": "Attention has not started the background service yet. Choose “Start work” and it will launch at login; model connection and trust requirements are still explained in the work window.",
    "开始上班": "Start work",
    "秘书启动失败": "The secretary couldn't start",
    "刚才没能把秘书叫起来。点“重试上班”再试一次；如果还是不行，再检查当前安装是否只有一个。": "The secretary did not start just now. Choose “Retry” to try again; if it still fails, check that only one installation is present.",
    "重试上班": "Retry",
    "请先放到应用程序目录": "Move Attention to Applications first",
    "这台电脑上有两份 Attention": "There are two copies of Attention on this Mac",
    "正在用的是 {path}。这一份没在用，打开那一份就好；这一份可以移到废纸篓，数据不受影响。": "The one in use is {path}. This copy isn't used: open that one instead. You can move this copy to the Trash; your data isn't affected.",
    "打开正在用的那一份": "Open the copy in use",
    "在访达中显示这一份": "Show this copy in Finder",
    "Attention 需要放在“应用程序”目录，才能稳定启动后台并在登录后自动运行。": "Attention must be in Applications to start the background service reliably and run it automatically after login.",
    "后台已停止": "Background service stopped",
    "连接中断": "Connection lost",
    "秘书没能启动，打开工作窗口看原因": "The secretary couldn't start; open the work window to see why",
    "秘书遇到问题，打开工作窗口看看": "The secretary ran into a problem — open the work window",
    "需要你确认一次：到「秘书」页面信任文件夹": "One confirmation needed: trust the folder on the Secretary page",
    "秘书离线": "Secretary offline",
    "有 {n} 份成果待查看": "{n} results are ready to review",
    "有待决策事项和成果，打开首页查看": "Decisions and results are waiting; open the home page",
    "有 {n} 件事等你拍板": "{n} things need your decision",
    "，秘书工作中": "; the secretary is working",
    "秘书工作中": "The secretary is working",
    "秘书休息中": "The secretary is resting",
    "有待决策事项或成果，请打开工作窗口查看。": "Something needs your decision or a result is ready. Open the work window to see it.",
    "取消": "Cancel",
    // pet
    "布偶猫": "Ragdoll",
    "金渐层": "Golden British Shorthair",
    // Edit menu
    "编辑": "Edit",
    "撤销": "Undo",
    "重做": "Redo",
    "剪切": "Cut",
    "复制": "Copy",
    "粘贴": "Paste",
    "全选": "Select All",
    // welcome screen
    "欢迎使用 Attention": "Welcome to Attention",
    "把注意力留给决策。": "Save your attention for decisions.",
    "开始": "Get started",
    "在访达中显示": "Show in Finder",
    "准备工作目录…": "Preparing the working folder…",
    "正在启动本地后台…": "Starting the background service…",
    // work window
    "Attention · 工作窗口": "Attention · Work window",
    "导出未成功，请检查本机后台连接。": "Export failed. Check the background service.",
    "无法写入选择的位置。": "Couldn't write to that location.",
    "选择连接配置": "Choose connection profile",
    "选择项目": "Choose project",
    "确认": "Confirm",
]
