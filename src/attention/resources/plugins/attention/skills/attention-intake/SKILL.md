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

Fill in what you can from the user's words, earlier messages and saved knowledge. Ask only what you cannot infer and
what changes how the item is tracked; at most three questions, in one message:

- what "done" means, when the result is unclear;
- a real deadline: is there one, and is it firm or rough? Never invent one;
- the first step, when it isn't obvious;
- a project folder, only for work on code or files (see attention-dispatch). Not for errands.

A small errand ("周五前交报销") usually needs no questions: go straight to the draft.

## 3. Show the draft

> 准备记成：
> - **事项**：准备 Attention 开源
> - **做完是指**：GitHub 公开仓库、README、可下载的 DMG
> - **截止**：没定
> - **下一步**：列出开源前要清理的内容
> - **文件夹**：无
>
> 这样记可以吗？要改哪里直接说。

Keep each line short and in the user's language. Leave out the folder line when it doesn't apply. If the user changes
a line, apply it; show the draft again only when the change is substantial.

## 4. Write it on their yes

- create_item with `confirmed_by` = the ID of the user's approving message (input event IDs are in your context;
  read_input can check one). Use exactly what they approved: title, "做完是指" in summary, next_action, deadline.
- Deadline: a date the user gave with "必须 / 截止 / 最晚" is `hard`; a rough one ("大概月底") is `soft`; one you
  worked out from the record is `inferred` with its reason in `rule`. No date → no deadline.
- Project folder: set project_dir only to a folder the user named.
- Then answer in one line: 记好了。 Don't repeat the draft.
- If the new item qualifies for pre-research (see attention-dispatch), you may start it right away instead of waiting
  for the next routine check; say so in the same line, e.g. 记好了，我先查一轮资料。

## When to skip steps

- The user says to just add it ("直接记", "先记下", "别问了"): skip 1–3, add what you know with `confirmed_by` = that
  message, then show in one or two lines what you recorded so they can correct it.
- A preference, fact or decision (not something to do): save_knowledge, not an item; no draft needed.
- Changing an existing item (progress, next step, a detail the user just told you) is update_item, not this Skill.
