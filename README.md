# Attention 留意

**你的个人秘书：从一堆事里找出最要紧的，把注意力留给决策。**

[English](README.en.md)

> 早期版本（0.1）。作者自己每天在用，还在打磨，遇到问题欢迎[提 Issue](../../issues)。

Attention 是一个 macOS 应用。它用你自己的 [Claude Code](https://docs.claude.com/en/docs/claude-code) 或 [Codex](https://github.com/openai/codex) 当秘书：帮你记住每件事，每天排出最该做的几件，盯着各项工作的进度，把需要你拍板的事摆到你面前。真正的活交给它派出去的执行者，或者你自己接手的会话。

- **今日事项**：每天 3–5 件最要紧的事，一件一行，说清楚现在做什么。
- **需要你拍板**：只有需要你决定的事、等你看的结果才会出现在这里。
- **秘书**：一个常驻的终端，直接打字就是跟它说话；它派出去的执行者各占一个标签，你随时可以点进去接手。
- **全部事项**：按工作分组，每件事的进度、下一步、项目目录都在详情里。
- **桌宠**：一只小猫（布偶猫或金渐层）待在桌面上，秘书在忙、有事等你拍板、你完成一件事时，它的动作会跟着变。单击摸摸它，双击打开工作窗口。

几条不变的规矩：新事项先给你看草稿，你同意才记下；只有你能把一件事标记为完成；对外的动作（发消息、提交、付款、发布）都要你授权。

## 前提

- macOS 13 或更新。
- **Claude Code 或 Codex 已经装好并且登录了**：在终端里运行 `claude`（或 `codex`）能正常对话就行。Attention 用的就是你终端里的那个，你的登录方式、网关、API Key 都原样沿用。第一次打开时选用哪一个，之后可以在设置里换。
- 用 npm 安装需要 Node.js 18 或更新。

还没装 Claude Code 的话：

```bash
curl -fsSL https://claude.ai/install.sh | bash
```

装好后在终端运行一次 `claude` 完成登录。

## 安装

### 用 npm（推荐）

```bash
npm install -g attention-secretary
```

```bash
attention install
```

`attention install` 会从 GitHub Releases 下载对应你 Mac 芯片的版本，先验证发布签名和校验值，再装到「应用程序」里并启动。npm 安装本身不运行任何脚本，只有你敲下面这些命令时才会动：

| 命令 | 作用 |
|---|---|
| `attention install` | 安装 |
| `attention update` | 更新到最新版本，数据保留 |
| `attention rollback` | 回到上一个版本 |
| `attention uninstall` | 卸载，数据保留在 `~/.attention` |
| `attention doctor` | 检查 Claude Code 能不能运行秘书 |
| `attention open` | 打开工作窗口 |

### 下载 DMG

到 [Releases](../../releases) 下载 `Attention-<版本>-macos-arm64.dmg`（Apple 芯片）或 `-x86_64.dmg`（Intel），打开后把 Attention 拖进「应用程序」。

### 第一次打开被 macOS 拦住

Attention 没有做苹果公证，第一次打开时 macOS 会提示“无法验证开发者”（npm 和 DMG 装的都一样）。这样放行，只需要一次：

1. 先双击打开一次 Attention，看到提示后点「完成」。
2. 打开「系统设置 → 隐私与安全性」，往下翻到安全性那一栏，会看到“已阻止打开 Attention”，点「仍要打开」。
3. 输入密码确认。

### 更新

有新版本时，关于页会提示。点「更新 Attention」或在终端运行 `attention update`，会等秘书和执行者忙完手头这一轮再更新，数据保留。这一步要用到 Node.js；只用 DMG、没装 Node.js 的话，重新下载新版 DMG 覆盖即可。

## 第一次打开

1. 菜单栏出现 **Attn**，桌面上出现一只小猫。
2. 选用 Claude Code 还是 Codex。Attention 会检查它装没装、版本够不够新、有没有登录、能不能真正调用一次模型；哪一项没过，窗口顶部会写清原因和解决办法，改好后点「重新检查」。
3. 秘书第一次启动时，在「秘书」页面的终端里会问是否信任 Attention 的工作文件夹。选 **Yes, I trust this folder** 回车，以后就不用再确认了。
4. 直接在秘书终端里跟它说你手上有哪些事，它会整理成事项草稿给你确认，再排出今天该做的。比如：
   - “帮我记一件事：周五前给王琳回邮件。”
   - “把我今天要做的整理一下，按优先级排出来。”
   - “这个任务在 `~/code/shop-app` 里做。”

## 秘书自己会做的事

秘书平时只管进度。目前它会主动做的只有一件：**预先调研**。

已经建好、还没开始、第一步就是查资料的事项（比如“看看 XX 方向有哪些做法”），秘书会自己派一个执行者先调研一轮，写成一份调研文档，然后停下来，事项显示「等你」。

- 只在 Attention 自己的工作区里做，不碰你的项目文件夹；不做任何对外动作。
- 同时最多 2 个，多了排队，不会丢。
- 列表上会显示「秘书调研中」或「秘书排队调研」。
- 你随时可以插手：打开看看不算打断；在里面说话就算你接手；点「停下」「不用调研」或关掉标签，这件事以后不会再被自动调研。

## 关窗口和退出

- **关工作窗口（⌘W）**：只关界面，菜单栏、桌宠和秘书继续工作。
- **退出 Attention（⌘Q）**：停止秘书和它管理的执行者再退出，已保存的事项和会话记录都保留。下次打开 Attention 会自动重新开始工作；不打开的话，登录时也不会自动启动。

## 秘书的 Skill、MCP 和人格

在「设置」里：

- **Skill / MCP**：第一次打开时，会把你 Claude Code（或 Codex）里已有的 Skill、插件和 MCP 都给秘书用上。不需要的可以删掉；想加新的，直接跟秘书说“帮我加一个 xx”。秘书只有在你亲口要求时才会改这些。
- **秘书人格**：写给秘书的说话风格和偏好，相当于 CLAUDE.md / AGENTS.md。它改不掉秘书的核心规矩。

## 有项目的任务

一个任务可以有自己的项目目录（比如一个代码仓库）。你告诉秘书“这件事在 `~/code/xxx` 里做”，任务就记住了这个目录。

之后为它开的会话会**直接在这个目录里启动，跟你自己在那里敲 `claude` 一样**：加载项目的 CLAUDE.md、Skill、MCP 和你的全局设置，用你自己的权限设置。秘书不会自己在你的项目里开工，要你点「去推进」或亲口让它做。

## 数据、隐私和费用

- 事项、成果和设置都保存在本机 `~/.attention`。
- 对话和工作中读到的内容，会经由你的 Claude Code / Codex 发给你自己选的模型服务（或你配置的网关）；Attention 不经手、不转发。
- Attention 自己唯一的对外请求，是每天问一次 GitHub 上最新的版本号，不带任何你的数据，可以在关于页关掉。没有使用统计。
- 秘书默认每 30 分钟巡检一次；节约模式下白天间隔更长、夜间不打扰。模型调用消耗的是你自己账号的额度。

## 从源码构建

需要 Python 3.12、Xcode 命令行工具和 Node.js（用于一部分测试）。

```bash
python3.12 -m venv .venv && .venv/bin/python -m pip install -e '.[api,dev,build]'
```

```bash
.venv/bin/python -m pytest -q
```

```bash
.venv/bin/python scripts/build_app.py --output dist/Attention.app
```

架构说明见 [docs/architecture.md](docs/architecture.md)，发布流程见 [RELEASING.md](RELEASING.md)。

## 反馈

- 问题和建议：[GitHub Issues](../../issues)。提交前请删掉私人对话、事项标题、路径和任何凭据。
- 安全问题请按 [SECURITY.md](SECURITY.md) 私下报告，不要公开发。

## 许可

[MIT](LICENSE)。用到的第三方组件和桌宠美术的来源见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
