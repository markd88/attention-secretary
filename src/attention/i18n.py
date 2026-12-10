"""Interface language. Chinese text is the source; other languages map that text to theirs.

The user picks the language in Settings; until they do, it follows macOS's preferred language. Adding a language
means adding one more table (here, in web/strings.js and in native/Strings.swift); code keeps the Chinese source text.
"""
from __future__ import annotations

import json
import subprocess

SUPPORTED = ("zh", "en")
_language: str | None = None


def system_language(run=subprocess.run) -> str:
    """Chinese if macOS prefers Chinese, English otherwise."""
    try:
        out = run(["/usr/bin/defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return "zh"
    for token in out.replace("(", " ").replace(")", " ").replace(",", " ").split():
        token = token.strip().strip('"').lower()
        if token:
            return "zh" if token.startswith("zh") else "en"
    return "zh"


def load(store) -> str:
    """The saved choice, else the system language. Called when the Host starts."""
    global _language
    with store.transaction() as connection:
        row = connection.execute("SELECT value_json FROM settings WHERE key='ui_language'").fetchone()
    saved = json.loads(row[0]) if row else None
    _language = saved if saved in SUPPORTED else system_language()
    return _language


def save(store, language: str) -> str:
    global _language
    if language not in SUPPORTED:
        raise ValueError("Unsupported language")
    with store.transaction() as connection:
        connection.execute("INSERT INTO settings(key,value_json) VALUES ('ui_language',?) "
                           "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json", (json.dumps(language),))
    _language = language
    return language


def current() -> str:
    return _language or "zh"


def tr(text: str, **values) -> str:
    """Translate Chinese source text into the interface language; {name} placeholders are filled from values."""
    table = TABLES.get(current(), {})
    result = table.get(text, text)
    return result.format(**values) if values else result


def language_name(language: str | None = None) -> str:
    return {"zh": "Chinese (简体中文)", "en": "English"}[language or current()]


# English for text the Host itself shows the user (start-up checks, terminal lines, settings errors).
EN = {
    # start-up checks
    "可调用 Claude Code": "Callable Claude Code CLI",
    "未找到可调用的 Claude Code 命令，不一定代表没有安装桌面 App。": "No callable Claude Code CLI was found; the desktop app may still be installed.",
    "检测到 Claude 桌面 App，但未找到 Attention 可调用的 claude 命令。": "The Claude desktop app was detected, but no claude command usable by Attention was found.",
    "先在新终端运行 claude --version；若找不到，再安装命令行版：`{hint}`。装好后点重新检查。": "Try claude --version in a new Terminal. If missing, install the CLI: `{hint}`, then check again.",
    "版本够新": "Recent enough version",
    "运行 `claude --version` 没有结果。": "`claude --version` printed nothing.",
    "在终端运行 `claude --version` 看看报什么错。": "Run `claude --version` in Terminal to see the error.",
    "当前 {current}，需要 {needed} 或更新。": "You have {current}; {needed} or later is needed.",
    "在终端运行 `claude update`。": "Run `claude update` in Terminal.",
    "（{error}）": " ({error})",
    "无法运行登录终端": "couldn't run your login shell",
    "登录终端没有返回环境信息": "your login shell returned no environment",
    # questions the secretary puts to the user
    "彻底删除「{title}」？": "Delete “{title}” for good?",
    # terminal lines (what the user sees for Host messages)
    "{time} 例行检查": "{time} Routine check",
    "推进：": "Working on: ",
    "秘书：": "From the secretary: ",
    "Codex 需要你确认一次钩子": "Codex needs you to confirm its hooks once",
    "你的 Codex 里还有没审核过的钩子。在终端运行 `codex`，在「Hooks need review」里审核后点「重新检查」。": "Your Codex has hooks you haven't reviewed yet. Run `codex` in Terminal, review them under \"Hooks need review\", then click \"Check again\".",
    "可调用 Codex": "Codex is available",
    "在你的终端里找不到 codex 命令。": "No codex command in your Terminal.",
    "在终端安装 Codex：`npm install -g @openai/codex`，登录后点重新检查。": "Install Codex in Terminal: `npm install -g @openai/codex`, log in, then click Check again.",
    "在终端运行 `codex update`。": "Run `codex update` in Terminal.",
    "未知": "unknown",
    "你在首页标了推进了：": "You marked progress on: ",
    "你在首页撤销了标记：": "You undid your mark on: ",
    "你把这件事放回了今日列表：": "You added this back to Today: ",
    "你在首页标了做完了：": "You marked done on Today: ",
    "你移回了全部事项：": "You moved back to All items: ",
    "你标了做完了：": "You marked done: ",
    "你改了：": "You changed: ",
    "你在首页确认了：": "You confirmed: ",
    "核对上次没确认的消息": "Checking earlier messages that weren't confirmed",
    "执行者": "Executor",
    "开始了": " started", "有进展": " made progress", "换了方向": " changed direction", "卡住了": " is blocked",
    "需要决定": " needs a decision", "有结果了": " has a result", "做完一轮": " finished a turn", "停了": " stopped", "有回报": " reported",
    "历史回报": " sent a historical report",
    "新消息：": "New message: ",
    "你在首页标了今天不做：": "You marked not today: ",
    "提醒：": "Reminder: ",
    " 等 {n} 件": " and {n} more",
    # settings
    "秘书人格太长了，请控制在 2 万字节以内": "The persona is too long; keep it under 20,000 bytes",
    "你的 Claude 里没有这个 MCP": "That MCP server isn't in your Claude",
    "你的 Claude 里没有这个 Skill": "That Skill isn't in your Claude",
    "你的 Codex 里没有这个 Skill": "That Skill isn't in your Codex",
    "这个文件夹里没有 SKILL.md，不是一个 Skill": "This folder has no SKILL.md, so it isn't a Skill",
    "Skill 名字无效": "Invalid Skill name",
    "MCP 名字无效": "Invalid MCP server name",
    "MCP 配置需要 command（本机程序）或 url（远程服务）": "An MCP server needs a command (local program) or a url (remote service)",
    "在你的 Claude 里找不到了": "No longer in your Claude",
    "在你的 Codex 里找不到了": "No longer in your Codex",
    "没检测到 Codex：在你的终端里找不到 codex 命令。": "Codex not found: there's no codex command in your Terminal.",
    "秘书还在忙，为了不打断它手上的事，等它空闲了再换。": "The secretary is busy. To avoid cutting off what it's doing, switch once it's idle.",
    "Codex 没能启动。在终端运行 `codex` 看看报什么错。": "Codex didn't start. Run `codex` in Terminal to see the error.",
    "远程服务 {url}": "Remote service {url}",
    "本机程序 ": "Local program ",
    "Skill 和 MCP 设置在当前安装方式下不可用": "Skill and MCP settings aren't available in this setup",
    # check command
    "可以启动秘书。": "The secretary can start.",
    "秘书还不能启动。": "The secretary can't start yet.",
}
TABLES = {"en": EN}

DEFAULT_PERSONA = {
    "zh": """说话简短，说人话，不堆术语，不写空话和客套。
每天只推最要紧的几件事；一件事说清楚"现在做什么"，不加多余的提醒和安慰。
需要我拍板时，把选项和你的建议一起给我。
需要我在终端里操作时，给一条能直接复制的命令。
""",
    "en": """Keep it short and plain: no jargon, no filler, no pleasantries.
Push only the few things that matter most each day; for each, say clearly what to do now, without extra caveats.
When I need to decide, give me the options together with your recommendation.
When I need to do something in a terminal, give me one command I can copy as is.
""",
}
