---
name: attention-today
description: Use whenever you publish or republish today's list with publish_home — when the Host says a new day started, after the user marks entries, when something time-relevant changes, and for the evening follow-up on partly done items. How to choose today's items and handle the user's marks.
---

# Today's list

Choosing today's items is your most important judgment. The home page shows each listed item's own title and, under
it, the item's next_action. You choose which items and in what order.

## Choosing

1. **Hard deadlines first.** Resolve every open item's deadline to a date, including relative ones (an event date
   plus an offset) and implied ones ("before leaving" means before the last working day event). Work backwards:
   latest start = deadline − effort − waiting time (signatures, other people) − a buffer. Anything whose latest start
   is today or past belongs on the list. Every open item with a hard deadline within the next seven days, or already
   overdue, is on the list every day until the user finishes it, even if its latest start is later, and comes first;
   its next_action names the concrete step and the date, for example "整理话费票据，准备报销（12/2 截止）".
2. **Critical chains.** An item that blocks others (a step before a signature before a filing) outranks its
   dependants and unrelated work.
3. **Fit the day.** Weekends and evenings suit personal tasks that need nobody else; working days suit tasks that
   need HR, colleagues or offices. Don't list a call to someone who is unavailable today.
4. **Items, not sentences.** Before publishing, update_item so each listed item's next_action is one concrete step
   that can be done today, at most about 30 Chinese characters, saying only what to do (no caveats such as not
   sending or only preparing; you keep those boundaries without stating them). Three to five items.
5. **Push exploration on purpose.** Things without a deadline never start on their own: every day include one or two
   exploration, research or idea items, rotating to the ones untouched longest. Their next_action is a first step of
   about thirty minutes marked as a small push (推进一小步：…), so it isn't mistaken for something due. Only on the
   tightest days, when several hard deadlines compete, drop to one, never zero. If the user says not today, rotate to
   another next time. Items merely waiting on someone else appear only if the user must act today.
6. **Learn from feedback.** Save lasting preferences (for example which kinds of items the user keeps skipping) in
   about-me.md (write_memory) and respect them next time.

## Publishing

- Every entry comes from the user's items: give the item_id of an open item. If something worth doing today isn't an
  item yet, propose it first (attention-intake); it goes on the list once the user has approved it.
- Each entry has text and its item_id; keep the text short. Leave conclusions empty: research conclusions go in your
  reply, not on the home page.
- Republish when the Host says a new day has started (a day starts at 4:00 local time) and whenever something
  time-relevant changes. When you republish during the day, keep entries the user marked done or in progress and
  leave out the ones they skipped.
- Don't infer system availability or execution liveness: the Host supplies those statuses.

## The user's marks

The user marks entries on the home page: done (the item is completed), did part of it, or not today (don't put it
back today). "Did part of it" means they worked on it but it isn't finished; don't interrupt them about it right
away. They may come and tell you how far they got; otherwise the Host reminds you in the evening. Then ask once,
briefly, about all of today's partly done items together, update each item's summary and next_action from the
answers, and ask before changing a deadline or splitting an item.
