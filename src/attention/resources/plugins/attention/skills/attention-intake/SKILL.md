---
name: attention-intake
description: Use before adding anything to the user's list with create_item — a task, idea, project or errand the user mentions, or one you think should be tracked (including a session you take over, or something worth doing today that isn't an item yet). Checks for a similar item, asks what's missing, shows a draft and waits for the user's yes.
---

# Adding an item

The list is the user's. Nothing goes on it until they have seen what you would add and said yes. create_item refuses
without `confirmed_by`: the ID of the user's own message approving your draft.

## 1. Look for a similar item

Call list_items and compare with the open items. A similar item has the same goal or overlapping work, not merely the
same topic word. If there is one, ask this first and nothing else:

> 这和现有的「整理开源发布清单」很像。要合并进去（这次说的内容加到它的说明和下一步里），还是单独记一条？

- Merge: update_item on the existing item (summary and next_action), citing the user's answer. No new item.
- Several candidates: name at most two.

## 2. Ask what is missing

The user usually says what to do, but not which line it belongs to or when it's due. Those two shape how the item is
tracked, so ask about them whenever the user hasn't said, even for a small errand. Fill in the rest yourself from
their words, earlier messages and saved knowledge. At most three questions, in one message:

- **the line** (the area of work it belongs to, from get_overview's lines): recommend the one that fits best and
  name one or two others; if none fits, suggest a new one. With no lines yet, suggest one;
- **the deadline**: is there one, and is it firm or rough? Never invent one; "没有" is a fine answer;
- what "done" means, only when the result is unclear;
- the first step, only when it isn't obvious;
- a project folder, only for work on code or files (see attention-dispatch). Not for errands.

> 这件事归到哪条线？我觉得是「创业」，也可能是「工作」。有截止时间吗？

## 3. Show the draft

> 准备记成：
> - **事项**：准备 Attention 开源
> - **线**：创业
> - **做完是指**：GitHub 公开仓库、README、可下载的 DMG
> - **截止**：没定
> - **下一步**：列出开源前要清理的内容
> - **文件夹**：无
> - **先做第一步**：我可以先派人列出开源前要清理的内容，要的话说一声
>
> 这样记可以吗？要改哪里直接说。

Keep each line short and in the user's language. Mark a line that doesn't exist yet: **线**：创业（新建）. If the user
said it belongs to no line, write **线**：不归线. Leave out the folder line when it doesn't apply.

Add **先做第一步** whenever an executor could do the first step without the user (research, a list, a draft, or for
code in a project folder: 去推进, opening the task's session). Say concretely what it would do. Leave the line out when
the first step needs the user themself (paperwork, contacting someone, paying) or the item is personal life. See
attention-dispatch, "Offering to do the first step". If the user changes
a line, apply it; show the draft again only when the change is substantial.

## 4. Write it on their yes

- create_item with `confirmed_by` = the ID of the user's approving message: read_input with `latest` right after
  their yes returns it. Use exactly what they approved: title, "做完是指" in summary, next_action, deadline.
- Deadline: a date the user gave with "必须 / 截止 / 最晚" is `hard`; a rough one ("大概月底") is `soft`; one you
  worked out from the record is `inferred` with its reason in `rule`. No date → no deadline.
- Line: project_id = the line's id. A new line in the approved draft: create_line with the same `confirmed_by` first,
  then use the id it returns. "不归线": no project_id.
- Project folder: set project_dir only to a folder the user named.
- Then answer in one line: 记好了。 Don't repeat the draft.
- If the user also said yes to **先做第一步** ("可以，先做吧", "都行，查一下"), right after create_item call
  create_execution for the new item with `requested_by` = that same message, and answer 记好了，已经派人先做第一步。
  A plain "可以 / 记吧" records the item and leaves the offer open: call offer_first_step for the new item, start
  nothing now and don't ask again. "不用" for the first step: decline_first_step.

## When to skip steps

- The user says to just add it ("直接记", "先记下", "别问了"): skip 1–3, add what you know with `confirmed_by` = that
  message (an existing line if one clearly fits, never a new one), then show in one or two lines what you recorded so
  they can correct it.
- A preference (not something to do): about-me.md with write_memory; another fact: save_knowledge. Not an item; no
  draft needed.
- Changing an existing item (progress, next step, a detail the user just told you) is update_item, not this Skill.
