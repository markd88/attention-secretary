# Attention 留意

**你 Mac 上的个人秘书：帮你记住手上的每件事，把最要紧的摆到你面前。**

[English](https://github.com/markd88/attention-secretary/blob/main/README.md) | 中文

> 早期版本（0.1）。作者自己每天在用，还在打磨，遇到问题欢迎[提 Issue](https://github.com/markd88/attention-secretary/issues)。

## 这是什么

Attention 是一个 macOS 应用，用你自己的 [Claude Code](https://docs.claude.com/en/docs/claude-code) 或 [Codex](https://github.com/openai/codex) 当秘书：记住你交给它的每件事，每天排出最该做的几件，盯着各项工作的进度，把需要你拍板的事摆到你面前。真正的活交给它为你开的会话，或者你自己接手。

- **今日事项**：今天最要紧的 3–5 件事，一件一行。
- **需要你拍板**：只有该你决定的事和等你看的结果。
- **秘书**：一个常驻的终端，直接打字就是跟它说话；它开的每个会话各占一个标签，你随时可以点进去。
- **全部事项**：按工作分组，每件事的进度和下一步。
- **桌宠**：一只小猫，秘书在忙、有事等你、你完成一件事时，它的动作会跟着变。

## 安装

需要 macOS 13 或更新，并且 Claude Code 或 Codex 已经装好、登录了（在终端里运行 `claude` 或 `codex` 能正常对话）。Attention 用的就是你终端里的那个，登录方式和设置原样沿用。

用 npm 安装（需要 Node.js 18 或更新）：

```bash
npm install -g attention-secretary
```

```bash
attention install
```

也可以到 [Releases](https://github.com/markd88/attention-secretary/releases) 下载对应芯片的 DMG（Apple 芯片选 `arm64`，Intel 选 `x86_64`），把 Attention 拖进「应用程序」。

Attention 没有做苹果公证。第一次打开如果被 macOS 拦住，到「系统设置 → 隐私与安全性」点 **仍要打开**。

## 你说了算

- 新事项先给你看草稿，你同意才记下。
- 只有你能把一件事标记为完成。
- 对外的动作（发消息、提交、付款、发布）都要你授权。

数据保存在你自己的 Mac 上（`~/.attention`）。对话经由你自己的 Claude Code 或 Codex 发给你选的模型服务。Attention 自己唯一的联网请求是每天检查一次新版本号。

## 更多

<details>
<summary>命令行</summary>

npm 安装本身不运行任何脚本，只有你敲下面这些命令时才会动：

| 命令 | 作用 |
|---|---|
| `attention install` | 下载、验证（发布签名和校验值）并安装 |
| `attention update` | 更新到最新版本，数据保留 |
| `attention rollback` | 回到上一个版本 |
| `attention uninstall` | 卸载，数据保留在 `~/.attention` |
| `attention doctor` | 检查 Claude Code 能不能运行秘书 |
| `attention open` | 打开工作窗口 |

有新版本时关于页会提示。点「更新 Attention」或运行 `attention update`，会等秘书忙完手头这一轮再更新。没装 Node.js 的话，下载新版 DMG 覆盖即可。

`attention` 命令本身通过 npm 更新：`npm install -g attention-secretary@latest`。有新版本时 `attention update` 会提醒你。

</details>

<details>
<summary>秘书自己会做的事</summary>

秘书平时只管进度。它唯一会主动做的是**预先调研**：还没开始、第一步就是查资料的事项，它会开一个会话先调研一轮，写成文档，然后停下来等你。

- 只在 Attention 自己的工作区里做，不碰你的项目文件夹，不做任何对外动作。
- 同时最多 2 个，其余排队。
- 你随时可以插手。在它的标签里打字就算你接手；点「停下」「不用调研」或关掉标签，这件事以后不会再被自动调研。

</details>

<details>
<summary>Skill、MCP 和秘书人格</summary>

在「设置」里：

- **Skill / MCP**：第一次打开时，秘书会用上你 Claude Code（或 Codex）里已有的 Skill、插件和 MCP。不需要的可以删掉；想加新的，跟秘书说就行。秘书只有在你要求时才会改这些。
- **秘书人格**：秘书的说话风格和你的偏好，相当于 CLAUDE.md / AGENTS.md。它改不掉秘书的核心规矩。

</details>

<details>
<summary>有项目文件夹的任务</summary>

告诉秘书“这件事在 `~/code/xxx` 里做”，任务就记住了这个文件夹。之后为它开的会话直接在那里启动，跟你自己在那里敲 `claude` 一样：加载项目的 CLAUDE.md、Skill、MCP，用你自己的权限设置。秘书不会自己在你的项目里开工，要你点「去推进」或亲口让它做。

</details>

<details>
<summary>关窗口和退出</summary>

- **关工作窗口（⌘W）**：菜单栏、桌宠和秘书继续工作。
- **退出 Attention（⌘Q）**：停止秘书和它开的会话再退出，事项和记录都保留。下次打开 Attention 时重新开始工作，登录时不会自动启动。关机、重启或注销时不会弹窗询问，自动停好就退出。

</details>

<details>
<summary>数据和费用</summary>

- 事项、成果和设置都保存在 `~/.attention`。
- 对话和工作中读到的内容，经由你的 Claude Code / Codex 发给你选的模型服务（或你配置的网关）；Attention 不经手、不转发。
- 检查更新不带任何你的数据。没有使用统计。
- 秘书默认每 30 分钟巡检一次；节约模式下白天间隔更长、夜间不打扰。模型调用消耗的是你自己账号的额度。

</details>

<details>
<summary>它是怎么工作的</summary>

秘书并不是一直在跑。有事发生时它醒来，干完一轮，把该记的记下，然后接着睡：

- **收件箱**：你的消息、定时检查、执行者的汇报，都先排队，它一轮一轮地处理。
- **定时器**：每 30 分钟一次例行检查，加上它自己设的跟进提醒。
- **记忆**：你的事项、它对你的了解、它的工作笔记都存在 Attention 里，不靠聊天记录。
- **权限**：新建事项、标记完成和任何对外的动作，都等你点头。
- **少说话**：它通过「今天」「需要你拍板」和少量通知找你，不会一条接一条地发消息。

延伸阅读：[Building always-on agents](https://claude.com/resources/articles/building-always-on-agents)

</details>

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

### 在日常用的版本旁边试改动

改成打开发版：

```bash
.venv/bin/python scripts/build_app.py --channel dev
```

会生成 `dist/Attention Dev.app`，把它移到 `~/Applications` 再打开。它的数据放在 `~/.attention-dev`，有自己的后台服务，可以和你装好的 Attention 同时运行，不会动到那边的事项。它的菜单栏图标旁边写着 `DEV`，也不会自己更新。从源码直接跑后台（`python -m attention.cli serve`）时，不加 `--root-dir` 也默认用 `~/.attention-dev`。

架构说明见 [docs/architecture.md](https://github.com/markd88/attention-secretary/blob/main/docs/architecture.md)，发布流程见 [RELEASING.md](https://github.com/markd88/attention-secretary/blob/main/RELEASING.md)。

## 反馈

- 问题和建议：[GitHub Issues](https://github.com/markd88/attention-secretary/issues)。提交前请删掉私人对话、事项标题、路径和任何凭据。
- 安全问题请按 [SECURITY.md](https://github.com/markd88/attention-secretary/blob/main/SECURITY.md) 私下报告。

## 许可

[MIT](https://github.com/markd88/attention-secretary/blob/main/LICENSE)。第三方组件和桌宠美术的来源见 [THIRD_PARTY_NOTICES.md](https://github.com/markd88/attention-secretary/blob/main/THIRD_PARTY_NOTICES.md)。
