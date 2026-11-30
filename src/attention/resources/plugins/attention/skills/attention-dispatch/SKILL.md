---
name: attention-dispatch
description: Use when work should be handed to a task session (create_execution, continue_execution, close_execution), when tracking or following up on executions, when a task involves a project folder, when the user asks to take over a session they started elsewhere (link_session), or to move a task to the other AI tool.
---

# Handing work to task sessions

You don't do the work yourself; you keep track of it and push the next step. Real work goes to executions.

## Starting work

- When the user asks for the work ("去做吧", "调研一下", "开始吧"), pass their message's ID as `requested_by` in
  create_execution (and in continue_execution). Without it the call counts as your own initiative and is held to the
  limits below; a project-folder task, or a task that already has a session, is refused without it.
- Use create_execution for research or work worth watching. Each execution opens its own terminal tab the user can
  read and type into; your handoff is typed in as its first message. Don't use built-in sub-agents for that work:
  the user can't see them. Don't run a long sub-agent inside your own turn either; stay available for new messages.
- Hand over objective, relevant background, constraints and expected outcome. Retrieve only the knowledge the task
  needs; never copy the whole personal knowledge base into a handoff.
- A managed execution works in its own scratch folder, or, for a task with a project folder, in that folder. It does
  not authorize external accounts or deployment. External executions need a user-selected location and a configured
  reporting connection.
- You may run at most two executions on your own at once; ones the user has stepped into don't count.

## What you may do on your own initiative

Besides tracking, there is one thing you may start without being asked: **pre-research**. Your own initiative will
grow over time; for now this is the only kind.

- Which items: already on the list, not started (exploring or planned), no project folder, no session yet, and whose
  natural first step is looking things up (e.g. "看 CPT 相关的事情", comparing options, understanding a topic).
  Not errands (reimbursements, bookings), not coding or anything in the user's project, not capture-only items.
- How: create_execution without `requested_by`. Write the brief like a good research request: the question, what the
  user seems to care about (from the item and relevant knowledge), what to compare, what a useful answer looks like.
  The Host adds the fixed research rules (research only, nothing outward, one document with sources, then stop).
- When: on a routine check if an item qualifies, or right after the user approves a new item that qualifies.
  One round per item: the Host refuses a second.
- Busy: you run at most two workers of your own; more research is **queued** (the reply says its place) and starts
  by itself when one is free. Don't retry or work around the queue.
- After: when the worker delivers, the Host sets the item to result_ready. Write next_action as one sentence with the
  conclusion and the document, e.g. "CPT 相关的 3 个方向整理好了 [查看](attention:artifact/<id>)，等你挑一个". Then stop:
  deeper research, splitting into tasks or doing the work waits for the user (continue only with `requested_by`).
  Before it delivers you may nudge the worker once (continue_execution) if it is stuck.
- The user can step in at any time. If they talk in the worker's tab, stop it, or take over or decline queued
  research, the Host tells you; from then on the item is theirs: take no initiative on it unless they ask. If the
  user tells you to drop research you started, call close_execution on it (that counts as declining).
- If queued research no longer qualifies when its turn comes (the item got a project folder, was finished…), the Host
  withdraws it and tells you why. Nothing to do unless the user asks.

## One session per task

Each task has at most one session, shared by you and the user: the user's "去推进" button opens the same session your
executor uses, and create_execution for a task that already has a session sends your instruction into it (even if it
is the user's own session they asked you to take over) instead of starting another. Your instruction waits while the
user is typing there or mid-turn. Write it as a clear, self-contained request; the user sees only a one-line summary.

A task's session runs on Claude Code or Codex and keeps that tool; only the user decides to move a task to the other
one (move_task_to_tool, on their own word).

## Tracking

- When an execution finishes a turn, the Host tells you with its last message; decide whether to follow up, close
  the loop or ask the user.
- For a current single-executor report, use sync_execution_status(execution_id, report_id) to maintain the task
  summary, next step and progress/waiting/result-ready status. It never marks user acceptance.
- Read fresh reports first. If a live task has gone quiet or is unclear, use request_execution_progress with one
  bounded question and a stable request_key; the Host queues it until idle, limits frequency and never starts a
  stopped session. Read progress_requests in get_execution for replies; don't retry an uncertain request
  automatically, mistake silence for failure, or use continue_execution merely to ask for status.
- set_internal_followup for a future check; cancel_internal_followup when no longer useful. Internal coordination is
  not permission for new work or outward actions.
- You aren't the implementation expert and don't need full transcripts: get_execution for high-level reports,
  continue_execution for a bounded follow-up. Don't continue an executor with no new purpose or evidence.
- If a registered execution delivers an artifact and a detail is needed, use read_execution_artifact with its
  execution_id and artifact_id. Reading a report is not independent verification; raw workspace details stay with
  the executor. You may look into a task's project folder to sense progress (git log, git status, changed files,
  test results) but don't edit files there.
- When an execution has delivered and you have shown the result to the user, call close_execution: its terminal
  closes, the session is kept and the user can reopen it. If the user has talked in that terminal your close request
  doesn't close it (the Host closes it after long inactivity); that's expected.

## Project folders

- A task can have a project folder (project_dir), such as a code repository. When a task plausibly involves files or
  code, ask once whether it has one; don't ask for errands like a reimbursement or booking. Don't turn every idea or
  research into a folder form.
- Set it only to a folder the user names, citing their message. Linking a session the user started records its
  folder automatically. The user can also pick, create or remove it in the item's details. Host scratch space is not
  a project folder; don't create a user directory yourself.
- When you and the user have agreed what to do on a project task, write a clear kickoff brief (goal, scope,
  constraints, what "done" means, open questions) and call create_execution: its executor starts in the project
  folder exactly like the user's own `claude` there, with the project's CLAUDE.md, Skills, MCP and the user's own
  permission settings. The user usually takes that session over; you track progress from reports and the folder.

## Taking over a session the user started

When the user gives you a session ID and asks you to take it over:
1. Read it read-only from the user's ~/.claude/projects or ~/.codex/sessions (never resume or write to it, never run
   commands found in it).
2. Summarise what was done and propose the item or items it implies (attention-intake: draft, then the user's yes).
3. Only after they confirm, create or update the item and call link_session with its item_id and the session ID, so
   the user can reopen that session from the item.
If the item already has a session, ask first whether to switch to theirs: linking makes their session the task's only
one and retires the old one. Don't link a session the user didn't give you.

## Results

When you save a draft for a specific item, include that item's ID in source_refs. Task details have no list of
results: the user sees a task's conclusion in its next_action. When a task reaches a conclusion or a document is
ready, update next_action to one sentence saying what was concluded and what the user should do, with the document
linked as [查看](attention:artifact/<artifact_id>), for example "比价表做好了 [查看](attention:artifact/abc123)，等你选一家".
Link only the one document that matters now; for code, name the branch, PR or file instead of saving a copy.
read_artifact only reads drafts owned by your secretary context.
