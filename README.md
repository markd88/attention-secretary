# Attention

**A personal secretary for your Mac. It keeps track of everything on your plate and puts what matters in front of you.**

English | [中文](https://github.com/markd88/attention-secretary/blob/main/README.zh-CN.md)

> Early version (0.1). The author uses it every day and it is still being polished. Problems and ideas are welcome as [Issues](https://github.com/markd88/attention-secretary/issues).

## What it is

Attention is a macOS app that uses your own [Claude Code](https://docs.claude.com/en/docs/claude-code) or [Codex](https://github.com/openai/codex) as a secretary. It remembers everything you hand it, picks the few things that matter most each day, keeps track of how each piece of work is going, and brings you what needs your decision. The actual work goes to sessions it starts for you, or that you take over yourself.

- **Today**: the 3–5 things that matter most today, one line each.
- **Needs you**: only decisions that are yours to make, and results waiting for you.
- **Secretary**: a resident terminal. Type in it to talk to the secretary; each session it starts gets its own tab you can step into.
- **All items**: everything, grouped by area of work, with progress and the next step.
- **Desktop pet**: a cat that reacts when the secretary is busy, when something needs you, and when you finish something.

## Install

You need macOS 13 or later, and Claude Code or Codex installed and signed in (running `claude` or `codex` in Terminal works). Attention uses that same one, with your sign-in and settings as they are.

With npm (Node.js 18 or later):

```bash
npm install -g attention-secretary
```

```bash
attention install
```

Or download the DMG for your chip (`arm64` for Apple silicon, `x86_64` for Intel) from [Releases](https://github.com/markd88/attention-secretary/releases) and drag Attention into Applications.

Attention is not notarized by Apple. If macOS blocks the first launch, go to System Settings → Privacy & Security and click **Open Anyway**.

## You stay in control

- A new item is shown to you as a draft and recorded only after you agree.
- Only you can mark something done.
- Anything outward-facing (sending messages, committing, paying, publishing) needs your authorization.

Your data stays on your Mac in `~/.attention`. Conversations go through your own Claude Code or Codex to the model service you chose. Attention's only network request of its own is a daily check for a new version number.

## More

<details>
<summary>CLI commands</summary>

Installing the npm package runs no scripts; nothing happens until you type one of these:

| Command | What it does |
|---|---|
| `attention install` | Download, verify (release signature and checksums) and install |
| `attention update` | Update to the latest version, keeping your data |
| `attention rollback` | Go back to the previous version |
| `attention uninstall` | Uninstall; your data stays in `~/.attention` |
| `attention doctor` | Check that Claude Code can run the secretary |
| `attention open` | Open the work window |

When a new version is out, the About page says so. "Update Attention" there, or `attention update`, waits until the secretary finishes its current round. Without Node.js, download the new DMG and replace the app.

The `attention` command itself updates through npm: `npm install -g attention-secretary@latest`. `attention update` tells you when there is a newer one.

</details>

<details>
<summary>What the secretary does on its own</summary>

Day to day the secretary only keeps track. The one thing it does on its own is **pre-research**: for an item that hasn't started and whose first step is looking things up, it starts a session to do a first round of research, writes it up, and stops, waiting for you.

- It works only in Attention's own workspace, never in your project folders, and takes no outward-facing action.
- At most 2 at a time; the rest wait in a queue.
- You can step in any time. Typing in its tab means you've taken over; "Stop", "No research" or closing the tab means that item won't be researched on its own again.

</details>

<details>
<summary>Skills, MCP servers and persona</summary>

In Settings:

- **Skills / MCP**: on first launch the secretary gets the Skills, plugins and MCP servers you already have in Claude Code (or Codex). Remove what you don't need; to add one, ask the secretary. It changes these only when you ask.
- **Persona**: how the secretary talks and what you prefer, like CLAUDE.md / AGENTS.md. It can't override the secretary's core rules.

</details>

<details>
<summary>Tasks with a project folder</summary>

Tell the secretary "this happens in `~/code/xxx`" and the task remembers the folder. Sessions for it start right there, just as if you ran `claude` in that folder yourself: the project's CLAUDE.md, Skills, MCP servers and your own permission settings. The secretary never starts work in your project on its own; you click "Work on it" or tell it to.

</details>

<details>
<summary>Closing the window and quitting</summary>

- **Close the work window (⌘W)**: the menu bar, the pet and the secretary keep working.
- **Quit Attention (⌘Q)**: stops the secretary and its sessions, then quits. Items and history stay. It starts again the next time you open Attention, not at login. When the Mac shuts down, restarts or logs out, it stops and quits by itself, without asking.

</details>

<details>
<summary>Data and cost</summary>

- Items, results and settings are stored in `~/.attention`.
- Conversations, and what the work reads, go through your Claude Code / Codex to the model service you chose (or your gateway). Attention doesn't handle or forward them.
- The update check sends none of your data. There are no usage statistics.
- The secretary checks in every 30 minutes by default; saver mode checks less often during the day and stays quiet at night. Model calls use your own account's quota.

</details>

<details>
<summary>How it works</summary>

The secretary isn't running all the time. It wakes up when something happens, does one round of work, writes down
what it needs to remember, and goes back to sleep:

- **Inbox**: your messages, scheduled check-ins and reports from its sessions queue up first, and it handles them one
  round at a time.
- **Timers**: a check-in every 30 minutes, plus follow-ups it sets for itself.
- **Memory**: your items, what it has learned about you and its own notes live in Attention, not in a chat history.
- **Permissions**: new items, marking things done and anything outward-facing wait for your yes.
- **Saying less**: it reaches you through Today, Needs you and a few notifications, not a stream of messages.

Further reading: [Building always-on agents](https://claude.com/resources/articles/building-always-on-agents)

</details>

## Build from source

You need Python 3.12, the Xcode command line tools and Node.js (for some tests).

```bash
python3.12 -m venv .venv && .venv/bin/python -m pip install -e '.[api,dev,build]'
```

```bash
.venv/bin/python -m pytest -q
```

```bash
.venv/bin/python scripts/build_app.py --output dist/Attention.app
```

### Trying your changes beside the app you use

Build the dev app instead:

```bash
.venv/bin/python scripts/build_app.py --channel dev
```

This makes `dist/Attention Dev.app`. Move it to `~/Applications` and open it. It keeps its data in `~/.attention-dev` and runs its own background service, so it can run at the same time as your installed Attention without touching its items. Its menu bar mark says `DEV`, and it never updates itself. Running the backend straight from source (`python -m attention.cli serve`) also uses `~/.attention-dev` unless you pass `--root-dir`.

See [docs/architecture.md](https://github.com/markd88/attention-secretary/blob/main/docs/architecture.md) and [RELEASING.md](https://github.com/markd88/attention-secretary/blob/main/RELEASING.md).

## Feedback

- Problems and ideas: [GitHub Issues](https://github.com/markd88/attention-secretary/issues). Remove private conversations, item titles, paths and credentials before posting.
- Security problems: report privately as described in [SECURITY.md](https://github.com/markd88/attention-secretary/blob/main/SECURITY.md).

## License

[MIT](https://github.com/markd88/attention-secretary/blob/main/LICENSE). Third-party components and the pet artwork's sources are listed in [THIRD_PARTY_NOTICES.md](https://github.com/markd88/attention-secretary/blob/main/THIRD_PARTY_NOTICES.md).
