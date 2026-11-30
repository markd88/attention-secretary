# Attention

**A personal secretary for your Mac: it finds what matters most in everything on your plate, so your attention goes to decisions.**

[中文](README.md)

> Early version (0.1). The author uses it every day and it is still being polished. Problems and ideas are welcome as [Issues](../../issues).

Attention is a macOS app that uses your own [Claude Code](https://docs.claude.com/en/docs/claude-code) or [Codex](https://github.com/openai/codex) as a secretary. It remembers everything you hand it, picks the few things that matter most each day, keeps track of how each piece of work is going, and puts what needs you in front of you. The actual work goes to executors it starts, or to sessions you take over yourself.

- **Today**: 3–5 things that matter most today, one line each, saying what to do now.
- **Needs your decision**: only what you have to decide, and results waiting for you.
- **Secretary**: a resident terminal; type in it to talk to the secretary. Each executor it starts gets its own tab, and you can step into any of them.
- **All items**: grouped by area of work; each item's progress, next step and project folder are in its details.
- **Desktop pet**: a cat (ragdoll or golden British shorthair) on your desktop that reacts when the secretary is busy, when something needs your decision, and when you finish something. Click to pet it, double-click to open the work window.

A few rules never change: a new item is shown to you as a draft and recorded only after you agree; only you can mark something done; anything outward-facing (sending messages, committing, paying, publishing) needs your authorization.

## Requirements

- macOS 13 or later.
- **Claude Code or Codex installed and signed in**: running `claude` (or `codex`) in Terminal should start a working conversation. Attention uses the same one, with your sign-in, gateway and API key as they are. You choose which one on first launch and can switch in Settings later.
- Node.js 18 or later if you install with npm.

If you don't have Claude Code yet:

```bash
curl -fsSL https://claude.ai/install.sh | bash
```

Then run `claude` once in Terminal to sign in.

## Install

### With npm (recommended)

```bash
npm install -g attention-secretary
```

```bash
attention install
```

`attention install` downloads the build for your Mac's chip from GitHub Releases, verifies the release signature and checksums, installs it in Applications and starts it. Installing the npm package runs no scripts; nothing happens until you type one of these commands:

| Command | What it does |
|---|---|
| `attention install` | Install |
| `attention update` | Update to the latest version, keeping your data |
| `attention rollback` | Go back to the previous version |
| `attention uninstall` | Uninstall; your data stays in `~/.attention` |
| `attention doctor` | Check that Claude Code can run the secretary |
| `attention open` | Open the work window |

### Download the DMG

Download `Attention-<version>-macos-arm64.dmg` (Apple silicon) or `-x86_64.dmg` (Intel) from [Releases](../../releases), open it and drag Attention into Applications.

### If macOS blocks the first launch

Attention is not notarized by Apple, so the first launch shows "cannot verify the developer" (for npm and DMG installs alike). To allow it, once:

1. Open Attention once and click "Done" on the warning.
2. Open System Settings → Privacy & Security, scroll to Security, and click "Open Anyway" next to "Attention was blocked".
3. Confirm with your password.

### Updates

When a new version is out, the About page says so. Click "Update Attention" or run `attention update` in Terminal; it waits until the secretary and executors finish their current round, and keeps your data. This uses Node.js; with a DMG install and no Node.js, download the new DMG and replace the app.

## First launch

1. **Attn** appears in the menu bar, and a cat appears on your desktop.
2. Choose Claude Code or Codex. Attention checks that it is installed, recent enough, signed in, and can actually call the model; anything that fails is explained at the top of the window with how to fix it, then click "Check again".
3. The first time the secretary starts, its terminal on the Secretary page asks whether to trust Attention's working folder. Choose **Yes, I trust this folder** and press Return; you won't be asked again.
4. Tell the secretary what's on your plate. It turns that into item drafts for you to confirm, then lays out today. For example:
   - "Note something for me: reply to Lin's email before Friday."
   - "Sort out what I have to do today, most important first."
   - "This task lives in `~/code/shop-app`."

## What the secretary does on its own

Day to day the secretary only keeps track. Today there is one thing it does on its own: **pre-research**.

For an item that exists, hasn't started, and whose first step is looking things up ("see what approaches exist for X"), the secretary starts an executor to do a first round of research, writes it up as a research document, and stops; the item then shows "Waiting on you".

- It works only in Attention's own workspace, never in your project folders, and takes no outward-facing action.
- At most 2 at a time; more wait in a queue and are never dropped.
- The list shows "Secretary researching" or "Queued for research".
- You can step in any time: opening it to look doesn't interrupt; typing in it means you've taken over; "Stop", "No research" or closing the tab means that item won't be researched on its own again.

## Closing the window and quitting

- **Close the work window (⌘W)**: only the window closes; the menu bar, the pet and the secretary keep working.
- **Quit Attention (⌘Q)**: stops the secretary and its executors, then quits. Saved items and session history stay. The next time you open Attention it starts working again; until then it doesn't start at login.

## The secretary's Skills, MCP servers and persona

In Settings:

- **Skills / MCP**: on first launch the secretary gets the Skills, plugins and MCP servers you already have in Claude Code (or Codex). Remove what you don't need; to add one, just ask the secretary. It changes these only when you ask it to yourself.
- **Persona**: how the secretary talks and what you prefer, like CLAUDE.md / AGENTS.md. It can't override the secretary's core rules.

## Tasks with a project

A task can have its own project folder, such as a code repository. Tell the secretary "this happens in `~/code/xxx`" and the task remembers it.

Sessions for that task then **start right in that folder, just as if you ran `claude` there yourself**: the project's CLAUDE.md, Skills, MCP servers and your global settings, with your own permission settings. The secretary never starts work in your project on its own; you click "Work on it" or tell it to.

## Data, privacy and cost

- Items, results and settings are stored on your Mac in `~/.attention`.
- Conversations, and what the work reads, go through your Claude Code / Codex to the model service you chose (or your configured gateway). Attention doesn't handle or forward them.
- Attention's only own network request is asking GitHub once a day for the latest version number. It sends none of your data and can be turned off on the About page. There are no usage statistics.
- The secretary checks in every 30 minutes by default; saver mode checks less often during the day and stays quiet at night. Model calls use your own account's quota.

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

See [docs/architecture.md](docs/architecture.md) for the architecture and [RELEASING.md](RELEASING.md) for releasing.

## Feedback

- Problems and ideas: [GitHub Issues](../../issues). Remove private conversations, item titles, paths and any credentials before posting.
- Report security problems privately as described in [SECURITY.md](SECURITY.md), not in public.

## License

[MIT](LICENSE). Third-party components and the source of the pet artwork are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
