"use strict";
// The local capability remains in memory and never enters URLs or browser storage.
(() => {
  const $ = id => document.getElementById(id);
  let capability = null, fresh = false, refreshing = false, status = null, office = null;
  let selectedPage = "today", searchTimer = null;
  const signatures = new Map();
  // Interface language. Chinese is the source text; window.ATTENTION_STRINGS (strings.js) maps it for other languages.
  let lang = document.documentElement.lang.startsWith("en") ? "en" : "zh";
  function t(text, values) {
    const table = (window.ATTENTION_STRINGS || {})[lang] || {};
    const out = table[text] ?? text;
    return values ? out.replace(/\{(\w+)\}/g, (match, key) => values[key] ?? match) : out;
  }
  const localized = map => new Proxy(map, {get: (target, key) => typeof target[key] === "string" ? t(target[key]) : target[key]});
  const locale = () => lang === "en" ? "en-US" : "zh-CN";
  // The page's own fixed text, recorded once before anything is rendered, so switching language never touches the
  // user's task titles or the secretary's words.
  const staticText = [], staticAttrs = [];
  function recordStatic() {
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for(let text = walker.nextNode(); text; text = walker.nextNode()) if(/[\u4e00-\u9fff]/.test(text.nodeValue)) staticText.push([text, text.nodeValue]);
    document.querySelectorAll("[placeholder],[aria-label],[title]").forEach(el => ["placeholder","aria-label","title"].forEach(name => {
      const value = el.getAttribute(name); if(value && /[\u4e00-\u9fff]/.test(value)) staticAttrs.push([el, name, value]);
    }));
    staticText.push([document.querySelector("title").firstChild, document.title]);
  }
  function translateStatic() {
    staticText.forEach(([text, source]) => { const key = source.trim(); text.nodeValue = source.replace(key, t(key)); });
    staticAttrs.forEach(([el, name, source]) => el.setAttribute(name, t(source)));
    document.documentElement.lang = lang === "en" ? "en" : "zh-CN";
  }
  function applyLanguage(next) {
    if(next === lang || !["zh","en"].includes(next)) return;
    lang = next; translateStatic(); signatures.clear();
    renderLanguagePicker();
    if(status && office) { render(); renderServiceNotice(); }
    if(selectedPage === "settings") loadKit();
    renderCommunity();
  }
  const stages = localized({exploring:"探索中",planned:"待推进",in_progress:"推进中",waiting:"等待中",result_ready:"结果就绪",completed:"已完成",accepted:"已接受",registered:"已登记",running:"执行中",idle:"本轮已结束",blocked:"有阻塞",waiting_user:"等待决策",stopped:"已停止跟进"});
  const kinds = localized({idea:"想法",task:"事项",project:"项目",information:"信息"});
  const offlineReasons = localized({unconfigured:"未配置模型",disabled:"模型未启用",network:"网络不可用",model:"模型不可用"});
  const node = (tag, value, cls) => { const el = document.createElement(tag); if(value !== undefined) el.textContent = String(value); if(cls) el.className = cls; return el; };
  const empty = (root, value) => root.append(node("p", value, "empty"));
  // One notice at a time, in the top-right corner. What came of a click: "success" (green edge, gone after 4 s) or
  // "error" (orange edge, gone after 8 s), both closable with ×. "state" (grey edge, no ×) describes how things are
  // (work paused, the secretary offline) and stays until that changes; renderServiceNotice clears it.
  let noticeTimer = null;
  function announce(value, kind = "error") {
    const root = $("notice"); clearTimeout(noticeTimer);
    root.dataset.text = value || ""; root.hidden = !value; root.className = value ? "notice-" + kind : "";
    if(!value) { root.replaceChildren(); return; }
    const text = node("span", value, "notice-text");
    if(kind === "state") { root.replaceChildren(text); return; }
    const close = node("button", "×", "notice-close"); close.type = "button"; close.setAttribute("aria-label", t("关闭"));
    close.addEventListener("click", () => announce(""));
    root.replaceChildren(text, close);
    noticeTimer = setTimeout(() => { if(root.dataset.text === value) announce(""); }, kind === "success" ? 4000 : 8000);
  }
  const when = value => value ? new Date(value).toLocaleString(locale(),{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}) : t("尚未同步");
  const button = (title, action, write=false) => {
    const el = node("button",title); el.type = "button";
    if(write) { el.dataset.write = ""; el.disabled = !fresh; }
    el.addEventListener("click",async () => { el.disabled = true; try { await action(); } catch(error) { announce(error.message); } finally { el.disabled = write && !fresh; } });
    return el;
  };
  // Sections redraw when their data changes, often while the user is in them (the window refreshes every few
  // seconds). Elements marked data-keep="<stable key>" keep what the user did there: an opened <details>, typed text,
  // the cursor.
  function keptState(root) {
    const kept = new Map();
    root.querySelectorAll("[data-keep]").forEach(el => kept.set(el.dataset.keep, {
      open: el.open, value: el.value, focused: el === document.activeElement,
      selection: el.selectionStart === undefined ? null : [el.selectionStart, el.selectionEnd]}));
    return kept;
  }
  function restoreState(root, kept) {
    root.querySelectorAll("[data-keep]").forEach(el => {
      const was = kept.get(el.dataset.keep);
      if(!was) return;
      if(el.tagName === "DETAILS") el.open = was.open;
      else if(typeof was.value === "string") el.value = was.value;
      if(was.focused) { el.focus(); if(was.selection) el.setSelectionRange(...was.selection); }
    });
  }
  function renderOnce(id, value, render) {
    const signature = JSON.stringify(value);
    if(signatures.get(id) === signature) return;
    const root = $(id), kept = keptState(root);
    signatures.set(id,signature); root.replaceChildren();
    // A failed render must not be remembered as done, or the section stays blank until the data changes.
    try { render(root,value); } catch(error) { signatures.delete(id); throw error; }
    restoreState(root,kept);
  }
  // The server's reasons are written for logs, not for the user. Known ones get a sentence of their own (and a refresh
  // when the window was looking at an older state); anything else gets a plain fallback. error.detail keeps the
  // server's words for the few callers whose server messages are written for the user (switching tools).
  const SERVER_REASONS = [
    [/revision changed|snapshot changed|reload before/i, "这件事刚被更新过，已经刷新，请再操作一次。", true],
    [/item was deleted|already deleted/i, "这件事已经删除了。", true],
    [/Decision changed|already resolved|another immutable answer|changed proposal/i, "这个问题已经回答过了。", true],
    [/Background work is stopped/i, "工作暂停中，重新打开 Attention 后再试。"],
    [/Interactive session|Interactive process|scoped connection/i, "没能打开这个会话，稍后再试。"],
    [/project's own folder/i, "请选这个项目自己的文件夹，不要选整个用户目录。"],
    [/Artifact integrity|Artifact not found/i, "这份结果打不开了：文件可能被移动、删除或改动过。"],
    [/Work item not found|Unknown record/i, "找不到这件事了，可能已经删除。", true],
  ];
  function failureMessage(status, detail) {
    if(status === 401 || status === 403) return t("和 Attention 后台的连接断了，请重新打开窗口。");
    const known = SERVER_REASONS.find(([pattern]) => pattern.test(detail));
    if(known && known[2] && typeof refresh === "function") { signatures.clear(); refresh(); }
    return known ? t(known[1]) : t("没能完成，请再试一次。如果一直不行，重新打开 Attention。");
  }
  async function api(path, body) {
    if(!capability) throw new Error(t("请从 Mac 应用打开工作窗口，建立本地连接。"));
    const response = await fetch(path,{
      method:body === undefined ? "GET" : "POST", cache:"no-store",
      headers:{Authorization:`Bearer ${capability}`,...(body === undefined ? {} : {"Content-Type":"application/json"})},
      ...(body === undefined ? {} : {body:JSON.stringify(body)})
    });
    if(!response.ok) {
      let detail = "";
      try { const data = await response.json(); if(typeof data.detail === "string") detail = data.detail; } catch {}
      let reason = null;
      if(response.status === 503) { try { reason = (await response.clone().json()).detail?.reason; } catch {} }
      if(reason) throw new Error(t("秘书离线：{reason}。消息没有发出，内容保留在输入框里，恢复后再发送。",{reason: offlineReasons[reason] || t("暂不可用")}));
      const error = new Error(failureMessage(response.status, detail));
      error.status = response.status; error.detail = detail;   // the server's own words, for callers that show them as-is
      throw error;
    }
    return response;
  }
  const json = async (path, body) => (await api(path,body)).json();
  function showPage(name) {
    if(!["today","terminal","work","done","settings","about"].includes(name)) name = "today";
    selectedPage = name;
    renderDraftNotice();   // 回到草稿 → only away from the secretary's page
    document.querySelectorAll(".page").forEach(el => el.hidden = el.id !== name);
    document.querySelectorAll("[data-page]").forEach(el => {
      if(el.dataset.page === name) el.setAttribute("aria-current","page"); else el.removeAttribute("aria-current");
    });
    if(name === "settings" && office && fresh) {
      json("/v1/tools/recheck",{}).then(result => { office.tools = result.available; renderTaskTool(); })
        .catch(error => announce(error.message));
    }
    if(name === "about" && capability) loadCommunity();
    if(name === "done" && capability) loadDone().catch(error => announce(error.message));
    window.scrollTo({top:0,behavior:"instant"});
    // Open the terminal right away instead of waiting for the next 5-second refresh; keep an open one alive.
    if(name === "terminal" && capability) {
      if(term.xterm) requestAnimationFrame(() => { try { term.fit.fit(); } catch {} term.xterm.focus(); });
      else refreshTerminals();
    }
  }
  // Today's list. Each entry comes from an item. A circle in front opens three choices: done (completes the
  // item), made progress (with an optional note) and not today. Done and in-progress entries stay, dimmed, at the
  // bottom; not-today ones leave, with a few seconds to undo, and wait in "今天不做的" at the end to be put back.
  let todayChoicesFor = null;  // {id, step}: the row whose small menu is open, and which step it is on
  async function markToday(entry, state, note="") {
    const result = await json("/v1/home/today",{item_id:entry.item_id,text:entry.text,state,note});
    office.today_marks = result.marks;
    // 做完了, or leaving it, changes the item itself (its ✓ here follows the item): bring the items up to date before
    // drawing, so the row never shows its old state (and a menu that follows the change isn't dropped).
    try { await afterItemsChanged(); } finally { signatures.delete("today-items"); renderToday(); }
  }
  function renderToday() {
    const known = Array.isArray(office?.items) ? office.items : (office?.items?.items || []);
    // Every item the list may show (today's entries and the ones marked today): a change to one, such as being done
    // or restored somewhere else, redraws the list.
    const ids = [...(office.home.today || []).map(entry => entry.item_id), ...Object.keys(office.today_marks || {})];
    const shown = ids.map(id => known.find(item => item.id === id)).filter(Boolean).map(item => [item.id,item.title,item.next_action,item.stage]);
    renderOnce("today-items",{today:office.home.today,marks:office.today_marks || {},lang,shown},
      (root,value) => summaryEntries(root,value,t("今天的安排还没有形成。")));
  }
  // Today's ✓ follows the item itself: done wherever it was marked done (here, its details, the secretary), and not
  // done once it's restored. 做了一部分 and 今天不做 are today's own marks; 放回今天 ("back") reads as unmarked.
  function effectiveMarks(marks, itemOf, ids) {
    const result = {};
    ids.forEach(id => {
      const mark = marks[id], item = itemOf(id);
      if(item?.stage === "completed") result[id] = {...(mark || {}), state: "done"};
      else if(mark && mark.state !== "back" && !(mark.state === "done" && item)) result[id] = mark;
    });
    return result;
  }
  // Prefilled, not sent: the user finishes the sentence and presses Return themselves. The mark that brought them here
  // is on its way to the secretary too; typing into the same box while the Host types that in would mix the two, so
  // the start of the sentence goes in once the Host has handed it over (or the secretary is already working on it).
  async function secretaryReadyForTyping(limit = 10000) {
    for(const started = Date.now(); Date.now() - started < limit; await new Promise(r => setTimeout(r, 400))) {
      try {
        const [terminals, secretary] = await Promise.all([json("/v1/terminals"), json("/v1/secretary")]);
        const tab = (terminals.terminals || []).find(entry => entry.key === "secretary");
        if(!tab?.open) continue;
        if(!tab.awaiting_submit && !tab.queued && (!secretary.pending_inputs || !tab.idle)) return;
      } catch {}
    }
  }
  async function prefillSecretary(text) {
    showPage("terminal"); openTerminal("secretary");
    await secretaryReadyForTyping();
    inputs.append("secretary","\x1b[200~"+text+"\x1b[201~");
  }
  function tellProgress(title) { return prefillSecretary(t("关于「{title}」：今天做了",{title})); }
  // What came of a done item, told to the secretary, which keeps it as the item's 结果.
  function tellResult(title) { return prefillSecretary(t("关于「{title}」：结果是",{title})); }
  function summaryEntries(root, value, fallback) {
    // Each entry is an item: show the item's own title and, under it, its next step.
    const known = Array.isArray(office?.items) ? office.items : (office?.items?.items || []);
    const itemOf = id => known.find(item => item.id === id);
    const raw = value.marks || {};
    const marks = effectiveMarks(raw, itemOf, [...value.today.map(entry => entry.item_id), ...Object.keys(raw)]);
    // Entries the secretary has since dropped still show if the user marked them today (finished, moved, put back).
    const listed = new Set(value.today.map(entry => entry.item_id));
    // A task the user deleted leaves today's list at once, without waiting for the secretary to republish it.
    const present = entry => !office?.items || Boolean(itemOf(entry.item_id));
    const entries = [...value.today, ...Object.entries(raw).filter(([id,mark]) => !listed.has(id) && mark.text)
      .map(([item_id,mark]) => ({item_id,text:mark.text}))].filter(present);
    const open = entries.filter(entry => !marks[entry.item_id]);
    const handled = entries.filter(entry => ["done","progress"].includes(marks[entry.item_id]?.state));
    const skipped = entries.filter(entry => marks[entry.item_id]?.state === "skip");
    if(!entries.length) empty(root,fallback);
    const row = entry => {
      const mark = marks[entry.item_id], line = node("div","","record today-row" + (mark ? " today-" + mark.state : ""));
      const circle = node("button",mark?.state === "done" ? "✓" : mark?.state === "progress" ? "◐" : "","today-check"); circle.type = "button";
      circle.setAttribute("aria-label",mark?.state === "done" ? t("做完了") : mark?.state === "progress" ? t("做了一部分") : t("标记这件事"));
      const item = itemOf(entry.item_id), title = item?.title || entry.text;
      entry = {...entry, text: title};
      const text = node("button",title,"today-text"); text.type = "button";
      text.addEventListener("click",() => openItem(entry.item_id));
      line.append(circle,text);
      if(mark?.state === "progress") {
        // ◐ says "did part of it"; the words stay for hovering and screen readers. More can be told any time.
        circle.title = t("做了一部分");
        const tell = node("button",t("说说进展 →"),"today-tell"); tell.type = "button";
        tell.addEventListener("click",() => tellProgress(title));
        line.append(tell);
      }
      const wrap = node("div","","today-entry"); wrap.append(line);
      if(item?.next_action && mark?.state !== "done") {
        // One line only, cut with an ellipsis; the whole next step shows on hover.
        const next = node("p","","today-next"); next.title = item.next_action;
        next.append(inlineMarkdown(t("下一步：{text}",{text:item.next_action}))); copyableInline(next); wrap.append(next);
      }
      // The circle always opens the same menu: today's states, the current one highlighted, and 还没做 once marked.
      // Choosing another state switches to it (leaving 做完了 reopens the item). A ◐ row has 说说进展 → beside it.
      const showChoices = step => {
        wrap.querySelector(".today-choices")?.remove();
        todayChoicesFor = {id: entry.item_id, step};
        const choices = node("div","","today-choices");
        const close = () => { todayChoicesFor = null; };
        const choose = (label, action, current = false) => { const b = node("button",t(label),current ? "current" : undefined); b.type = "button";
          if(current) b.setAttribute("aria-pressed","true");
          b.addEventListener("click",async () => { try { await action(); } catch(error) { announce(error.message); } }); return b; };
        const set = (state, then = close) => async () => {
          if(mark?.state === state) { close(); wrap.querySelector(".today-choices")?.remove(); return; }
          then(); await markToday(entry,state);
        };
        choices.append(
          choose("做完了",set("done"),mark?.state === "done"),
          choose("做了一部分",set("progress"),mark?.state === "progress"),
          choose("今天不做",set("skip"),mark?.state === "skip"));
        if(mark) choices.append(choose("还没做",set("clear")));
        wrap.append(choices);
      };
      circle.addEventListener("click",() => {
        if(wrap.querySelector(".today-choices")) { wrap.querySelector(".today-choices").remove(); todayChoicesFor = null; return; }
        showChoices("mark");
      });
      // A redraw while the menu is open (the window refreshes every few seconds) shows it again.
      if(todayChoicesFor?.id === entry.item_id) showChoices(todayChoicesFor.step);
      return wrap;
    };
    open.forEach(entry => root.append(row(entry)));
    handled.forEach(entry => root.append(row(entry)));
    // 今天不做 goes straight to the bottom, folded; 放回今天 puts it back on the list at once.
    if(skipped.length) {
      const box = node("details","","today-skipped"); box.dataset.keep = "today-skipped"; box.append(node("summary",t("今天不做的 · {n}",{n:skipped.length})));
      skipped.forEach(entry => {
        const title = itemOf(entry.item_id)?.title || entry.text;
        const line = node("div","","today-skipped-row"), name = node("span",title,"today-skipped-title"); name.title = title;
        line.append(name);
        const back = node("button",t("放回今天"),"today-put-back"); back.type = "button";
        back.addEventListener("click",async () => { try { await markToday(entry,"back"); } catch(error) { announce(error.message); } });
        line.append(back); box.append(line);
      });
      root.append(box);
    }
  }
  // Copying commands: the secretary gives one-line commands for the user to paste into a terminal.
  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); }
    catch {
      const area = document.createElement("textarea"); area.value = text; area.setAttribute("readonly",""); area.style.position = "fixed"; area.style.opacity = "0";
      document.body.append(area); area.select(); document.execCommand("copy"); area.remove();
    }
    announce(t("已复制"), "success");
  }
  function codeBlock(text) {
    const wrap = node("div", undefined, "md-code"), pre = document.createElement("pre");
    pre.append(node("code", text));
    const copy = node("button",t("复制"),"copy-button"); copy.type = "button"; copy.addEventListener("click",() => copyText(text));
    wrap.append(pre, copy); return wrap;
  }
  function copyableInline(fragment) {
    // Inline `code` in task text is usually a command or a path: one click copies it.
    fragment.querySelectorAll?.("code").forEach(code => { code.classList.add("copyable"); code.title = t("点一下复制"); code.addEventListener("click",() => copyText(code.textContent)); });
    return fragment;
  }
  // Markdown for results. Reports can carry text from the web, so nothing in them is ever parsed as HTML:
  // every element is created here and filled with textContent; only http(s) links become clickable.
  function inlineMarkdown(text) {
    const out = document.createDocumentFragment();
    const pattern = /(`+)([\s\S]+?)\1|\*\*([\s\S]+?)\*\*|__([\s\S]+?)__|~~([\s\S]+?)~~|\*([^*\s][^*]*?)\*|(^|[^\w])_([^_\s][^_]*?)_(?!\w)|\[([^\]]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)|<(https?:\/\/[^>\s]+)>|(https?:\/\/[^\s<>()]+[^\s<>().,;:!?，。；：！？）])/g;
    let last = 0, match;
    const link = (label, href, bare) => {
      // [查看](attention:artifact/ID): a document saved in Attention, opened in place (the secretary links conclusions this way).
      const saved = /^attention:artifact\/([A-Za-z0-9._-]{1,200})$/.exec(href);
      if(saved) { const open = button(label,() => artifact(saved[1])); open.classList.add("link-button","inline-link"); return open; }
      if(!/^https?:\/\//i.test(href)) return document.createTextNode(label);
      const a = document.createElement("a"); a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer";
      a.append(bare ? document.createTextNode(label) : inlineMarkdown(label)); return a;  // a bare URL is its own label
    };
    while((match = pattern.exec(text))) {
      let start = match.index;
      if(match[7] !== undefined) { start += match[7].length; }
      out.append(document.createTextNode(text.slice(last, start)));
      if(match[2] !== undefined) out.append(node("code", match[2]));
      else if(match[3] !== undefined || match[4] !== undefined) { const b = document.createElement("strong"); b.append(inlineMarkdown(match[3] ?? match[4])); out.append(b); }
      else if(match[5] !== undefined) { const d = document.createElement("del"); d.append(inlineMarkdown(match[5])); out.append(d); }
      else if(match[6] !== undefined || match[8] !== undefined) { const i = document.createElement("em"); i.append(inlineMarkdown(match[6] ?? match[8])); out.append(i); }
      else if(match[9] !== undefined) out.append(link(match[9], match[10]));
      else out.append(link(match[11] ?? match[12], match[11] ?? match[12], true));
      last = pattern.lastIndex;
    }
    out.append(document.createTextNode(text.slice(last)));
    return out;
  }
  function renderMarkdown(source) {
    const root = document.createDocumentFragment();
    const lines = source.replace(/\r\n?/g, "\n").split("\n");
    const cells = line => line.trim().replace(/^\||\|$/g, "").split("|").map(cell => cell.trim());
    const isList = line => /^\s*([-*+]|\d+[.)])\s+/.test(line);
    let i = 0;
    while(i < lines.length) {
      const line = lines[i];
      if(!line.trim()) { i++; continue; }
      const fence = line.match(/^\s*(```|~~~)/);
      if(fence) {
        const body = []; i++;
        while(i < lines.length && !lines[i].trim().startsWith(fence[1])) body.push(lines[i++]);
        i++; root.append(codeBlock(body.join("\n"))); continue;
      }
      const heading = line.match(/^(#{1,6})\s+(.*?)\s*#*\s*$/);
      if(heading) { const h = document.createElement("h" + Math.min(6, heading[1].length + 1)); h.append(inlineMarkdown(heading[2])); root.append(h); i++; continue; }
      if(/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { root.append(document.createElement("hr")); i++; continue; }
      if(/^\s*>/.test(line)) {
        const body = [];
        while(i < lines.length && /^\s*>/.test(lines[i])) body.push(lines[i++].replace(/^\s*>\s?/, ""));
        const quote = document.createElement("blockquote"); quote.append(renderMarkdown(body.join("\n"))); root.append(quote); continue;
      }
      if(line.includes("|") && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(lines[i + 1])) {
        const table = document.createElement("table"), head = document.createElement("tr");
        cells(line).forEach(cell => { const th = document.createElement("th"); th.append(inlineMarkdown(cell)); head.append(th); });
        const thead = document.createElement("thead"); thead.append(head); table.append(thead);
        const tbody = document.createElement("tbody"); i += 2;
        while(i < lines.length && lines[i].includes("|") && lines[i].trim()) {
          const row = document.createElement("tr");
          cells(lines[i++]).forEach(cell => { const td = document.createElement("td"); td.append(inlineMarkdown(cell)); row.append(td); });
          tbody.append(row);
        }
        table.append(tbody); const wrap = node("div", undefined, "md-table"); wrap.append(table); root.append(wrap); continue;
      }
      if(isList(line)) {
        // Collect the whole list (items plus indented continuation lines), then build it with nesting by indent.
        const items = [];
        while(i < lines.length && (isList(lines[i]) || (lines[i].trim() && /^\s{2,}/.test(lines[i]) && items.length))) {
          const m = lines[i].match(/^(\s*)([-*+]|\d+[.)])\s+(.*)$/);
          if(m) items.push({indent: m[1].replace(/\t/g, "    ").length, ordered: /\d/.test(m[2]), text: m[3]});
          else items[items.length - 1].text += " " + lines[i].trim();
          i++;
        }
        const build = (start, indent) => {
          const list = document.createElement(items[start].ordered ? "ol" : "ul");
          let k = start;
          while(k < items.length && items[k].indent >= indent) {
            if(items[k].indent > indent && list.lastChild) {
              const [child, next] = build(k, items[k].indent); list.lastChild.append(child); k = next; continue;
            }
            const li = document.createElement("li");
            const task = items[k].text.match(/^\[([ xX])\]\s+(.*)$/);
            if(task) { li.append(node("span", task[1].trim() ? "☑ " : "☐ ")); li.append(inlineMarkdown(task[2])); }
            else li.append(inlineMarkdown(items[k].text));
            list.append(li); k++;
          }
          return [list, k];
        };
        let k = 0;
        while(k < items.length) { const [list, next] = build(k, items[k].indent); root.append(list); k = next; }
        continue;
      }
      const body = [];
      while(i < lines.length && lines[i].trim() && !/^\s*(```|~~~|#{1,6}\s|>)/.test(lines[i]) && !isList(lines[i])) body.push(lines[i++].trim());
      const para = document.createElement("p");
      body.forEach((text, index) => { if(index) para.append(document.createElement("br")); para.append(inlineMarkdown(text)); });
      root.append(para);
    }
    return root;
  }
  async function artifact(ident) {
    const text = await (await api(`/v1/artifacts/${encodeURIComponent(ident)}`)).text();
    $("artifact-content").replaceChildren(renderMarkdown(text));
    if(!$("artifact-dialog").open) $("artifact-dialog").showModal();
  }
  function renderWaitingItems(root, items) {
    if(!items.length) empty(root,t("目前没有需要你拍板的事项。秘书会继续处理其他工作。"));
    for(const item of items) {
      const row = node("div","","decision"), heading = node("h3");
      const title = button(item.title,() => openItem(item.item_id));
      title.className = "waiting-title";
      heading.append(title);
      // Reports sometimes link to a document. The task detail keeps those links actionable.
      const description = inlineMarkdown(item.description || t("请查看结果，决定下一步。")).textContent;
      row.append(heading,node("p",description));
      root.append(row);
    }
  }
  function renderDecisionForms(root, values) {
    values.forEach(decision => {
      const card = node("form","","decision"), proposal = decision.proposal || {};
      // The secretary can't delete: it asks, and only this card's 彻底删除 deletes.
      const deleting = proposal.kind === "delete_item";
      if(deleting) { card.classList.add("decision-delete"); card.append(node("span",t("秘书请你确认"),"decision-ask")); }
      card.append(node("h3",deleting ? t("彻底删除「{title}」？",{title: proposal.title}) : decision.question));
      if(proposal.recommendation) card.append(node("p",proposal.recommendation));
      const send = async answer => { await json(`/v1/decisions/${encodeURIComponent(decision.decision_id)}/resolve`,{answer,payload_hash:decision.payload_hash}); await refresh(); };
      if(deleting) {
        card.append(node("p",t("删除后找不回来。项目文件夹里的文件会保留。")));
        const remove = button(t("彻底删除"),async () => { await send({approved:true}); if($("detail-dialog").open) $("detail-dialog").close(); await afterItemsChanged(); },true);
        remove.classList.add("danger-solid");
        const actions = node("div","","decision-actions");
        actions.append(button(t("保留"),() => send({approved:false}),true),remove);
        card.append(actions);
      } else if(proposal.kind === "goal_activation") {
        const details = document.createElement("details"); details.dataset.keep = "details:" + decision.decision_id; details.append(node("summary",t("查看具体内容")),node("pre",JSON.stringify(proposal,null,2))); card.append(details);
        const actions = node("div","","decision-actions");
        actions.append(button(t("确认这项操作"),() => send({approved:true}),true),button(t("暂不执行"),() => send({approved:false}),true));
        card.append(actions);
      } else if(proposal.reason === "terminal_delivery_uncertain") {
        card.append(node("p",t("消息可能已执行，请先核对当前状态；继续不会撤回已有改动。")));
        const actions = node("div","","decision-actions");
        actions.append(button(t("核对后继续"),()=>send({approved:true}),true),button(t("不再重发"),()=>send({approved:false}),true));
        card.append(actions);
      } else {
        const input = document.createElement("textarea"); input.rows = 2; input.required = true; input.setAttribute("aria-label",t("你的决定"));
        input.dataset.keep = "answer:" + decision.decision_id;
        const reply = node("details","","decision-reply"); reply.dataset.keep = "reply:" + decision.decision_id;
        input.placeholder = t("写下你的回复…");
        const submit = node("button",t("发送回复"),"decision-send"); submit.type = "submit"; submit.dataset.write = "";
        reply.append(node("summary",t("回复秘书"),"decision-action"),input,submit);
        card.append(reply);
        card.addEventListener("submit",async event => {
          event.preventDefault(); if(!fresh || !input.value.trim()) return;
          submit.disabled = true;
          try { await send({text:input.value}); } catch(error) { announce(error.message); } finally { submit.disabled = !fresh; }
        });
      }
      root.append(card);
    });
  }
  const CLOSED = ["completed"];
  // Display only four states; the secretary keeps the finer stages internally.
  const DISPLAY = {exploring:"todo",planned:"todo",in_progress:"doing",waiting:"others",result_ready:"you"};
  const DISPLAY_LABEL = localized({todo:"未开始",doing:"进行中",others:"等别人",you:"等你"});
  const displayLabel = stage => DISPLAY_LABEL[DISPLAY[stage]] || "";
  const STAGE_ORDER = ["result_ready","in_progress","waiting","planned","exploring","completed"];
  const short = value => new Date(value + "T00:00:00").toLocaleDateString(locale(),{month:"numeric",day:"numeric"});
  function openableExecution(entry) {
    if(!entry || entry.state!=="single" || !Array.isArray(entry.entries)) return null;
    return entry.entries.find(value => value.can_open) || null;
  }
  function renderExecutionShortcut(root, item) {
    const entry = openableExecution(item.execution_entry);
    if(!entry) return;
    const quick = button(t("打开执行"),() => openExecutionTerminal(entry.execution_id));
    quick.classList.add("link-button","work-open");
    root.append(quick);
  }
  // While the secretary works on an item on its own, the label says so; the stage itself doesn't change.
  function statusTag(item, initiative) {
    if(initiative) return node("span",initiative.state === "queued" ? t("秘书排队调研") : t("秘书调研中"),"tag status-secretary");
    return DISPLAY[item.stage] ? node("span",displayLabel(item.stage),`tag status-${DISPLAY[item.stage]}`) : null;
  }
  // Turn a ledger deadline into a concrete date when its event date is known; otherwise explain it in words.
  function deadlineOf(item) {
    const deadline = item.deadline;
    if(!deadline) return null;
    const hard = deadline.strength === "hard" ? t("硬截止") : deadline.strength === "inferred" ? t("推断截止") : t("截止");
    if(deadline.kind === "fixed" && deadline.on) return {date:deadline.on,text:`${hard} ${short(deadline.on)}`};
    if(deadline.kind === "relative") {
      const event = (office.events || []).find(value => value.id === deadline.event_id);
      const name = event ? event.title : t("某个事件");
      const unit = deadline.unit === "business_days" ? t("个工作日") : t("天");
      if(typeof deadline.offset !== "number") return {date:null,text:t("{name}后，期限待定",{name})};
      const base = event && (event.occurred_on || event.planned?.start);
      if(base && unit === t("天")) {
        const date = new Date(base + "T00:00:00"); date.setDate(date.getDate() + deadline.offset);
        const iso = `${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,"0")}-${String(date.getDate()).padStart(2,"0")}`;
        return {date:iso,text:t("{hard} {date}（{name}后 {n} 天{planned}）",{hard, date: short(iso), name, n: deadline.offset, planned: event.occurred_on ? "" : t("，按计划日期")})};
      }
      return {date:null,text:t("{name}后 {n} {unit}",{name, n: deadline.offset, unit})};
    }
    return null;
  }
  function daysUntil(iso) { const today = new Date(); today.setHours(0,0,0,0); return Math.round((new Date(iso + "T00:00:00") - today) / 86400000); }
  function itemRow(item) {
    const row = node("div","","work-row"), open = node("button","","work-row-main"); open.type = "button";
    const deadline = deadlineOf(item);
    const head = node("div","","work-row-head");
    head.append(node("span",item.title,"work-title"));
    const tag = statusTag(item, item.execution_entry?.initiative); if(tag) head.append(tag);
    open.append(head);
    const meta = node("div","","work-meta");
    if(deadline) { const left = deadline.date ? daysUntil(deadline.date) : null; meta.append(node("span",deadline.text,left !== null && left <= 7 && !CLOSED.includes(item.stage) ? "deadline soon" : "deadline")); }
    if(item.next_action) meta.append(node("span",t("下一步：{text}",{text: item.next_action}),"next"));
    if(meta.childNodes.length) open.append(meta);
    open.addEventListener("click",() => openItem(item.id));
    row.append(open);
    renderExecutionShortcut(row,item);
    return row;
  }
  function renderItems(root, values) {
    const visible = values;  // open work only (open_only): done items are on the 已完成 page
    if(!visible.length) { empty(root,t("还没有匹配的事项。")); return; }
    const streams = new Map((office.workstreams || []).map(value => [value.id,value]));
    const groups = new Map();
    visible.forEach(item => {
      const key = streams.has(item.project_id) ? item.project_id : "__loose__";
      if(!groups.has(key)) groups.set(key,[]); groups.get(key).push(item);
    });
    const order = [...(office.workstreams || []).map(value => value.id),"__loose__"].filter(key => groups.has(key));
    order.forEach(key => {
      const items = groups.get(key).sort((a,b) => {
        const stage = STAGE_ORDER.indexOf(a.stage) - STAGE_ORDER.indexOf(b.stage);
        if(stage) return stage;
        const da = deadlineOf(a)?.date || "9999", db = deadlineOf(b)?.date || "9999";
        return da.localeCompare(db) || a.title.localeCompare(b.title);
      });
      const group = node("section","","panel work-group");
      group.append(node("h2",key === "__loose__" ? t("新事项与想法") : streams.get(key).title));
      items.forEach(item => group.append(itemRow(item)));
      root.append(group);
    });
  }
  let checkingUpdate = false;
  // Updating from the app: 更新 downloads the new version in the background (progress here, via ddUpdateEvent); once
  // it's downloaded the Mac app installs it by itself as soon as the secretary is idle. Only that covers the window.
  let updateProgress = null;  // {state: "downloading"|"verifying"|"failed", received, total, message}
  const inApp = () => !!window.webkit?.messageHandlers?.updateApp;
  window.ddUpdateEvent = event => {
    if(event.event === "progress") updateProgress = {state: event.received >= event.total ? "verifying" : "downloading", received: event.received, total: event.total};
    else if(event.event === "failed") updateProgress = {state: "failed", message: event.message || updateProgress?.message || ""};
    else if(event.event === "ready") { updateProgress = null; if(status?.service?.update) status.service.update.downloaded = true; }
    else if(event.event === "cancelled" || event.event === "up_to_date" || event.event === "waiting") updateProgress = null;
    else return;
    if(status?.service) renderVersion(status.service);
  };
  let installAsked = false;
  function updateState(update) {
    if(!update.latest) return null;
    if(updateProgress) return updateProgress.state;
    if(!update.downloaded) return "available";
    // Downloaded earlier (the app was reopened meanwhile): make sure the install is waiting for idle. The app runs
    // one install at a time, so asking again is harmless.
    if(inApp() && !installAsked) { installAsked = true; window.webkit.messageHandlers.installUpdate.postMessage(update.latest); }
    return "ready";
  }
  function renderVersion(service) {
    $("app-version").textContent = t("版本 {v}",{v: service.version || "—"});
    const update = service.update || {}, line = $("update-line"), state = updateState(update);
    const percent = updateProgress?.total ? Math.floor(100 * updateProgress.received / updateProgress.total) : 0;
    // Wherever the user is: the download's percentage, then 新 once it's ready to install.
    const badge = state === "downloading" ? percent + "%" : "";
    const about = document.querySelector('nav [data-page="about"]');
    if(about.dataset.badge !== badge) { about.dataset.badge = badge; about.classList.toggle("has-badge", !!badge); }
    const note = checkingUpdate ? t("正在检查…") : !update.published ? t("这个版本还没有设置发布地址，暂时没法检查更新。")
      : update.error ? t("未能检查更新，请稍后重试。") : update.checked_at ? t("已是最新版本") : t("软件更新");
    const checked = !checkingUpdate && update.published && update.checked_at ? checkedWhen(update.checked_at) : "";
    $("check-update").hidden = !!state;
    const key = JSON.stringify([lang, update.latest, note, checked, state, percent, updateProgress?.message]);
    if(line.dataset.key === key) return;
    line.dataset.key = key; line.replaceChildren();
    line.dataset.state = state || (checkingUpdate || update.error || !update.checked_at || !update.published ? "idle" : "current");
    // Left: what is going on, with one quiet line under it. Right: the one thing to do (检查更新 sits there when idle).
    const card = node("div","","update-card"), words = node("div","","update-text"), actions = node("div","","update-actions");
    const title = text => words.append(node("strong", text)), detail = (text, cls = "subtle") => words.append(node("p", text, cls));
    card.append(words, actions);
    line.append(card);
    if(!state) { title(note); if(checked && !update.error) detail(checked); return; }
    const mb = bytes => (bytes / 1048576).toFixed(0);
    const send = (name, value) => window.webkit.messageHandlers[name].postMessage(value);
    const start = () => { updateProgress = {state:"downloading", received:0, total:0}; renderVersion(service); send("updateApp", update.latest); };
    if(state === "available") {
      title(t("有新版本 {v}",{v: update.latest}));
      if(inApp()) { detail(t("下载后，秘书空闲时自动安装。")); actions.append(button(t("更新"), start, true)); }
      else { const how = node("p","","subtle"); how.append(document.createTextNode(t("在终端运行 ")),inlineMarkdown("`attention update`")); copyableInline(how); words.append(how); }
    } else if(state === "downloading" || state === "verifying") {
      title(t("正在下载 {v}",{v: update.latest}));
      const bar = node("div","","update-bar"), fill = node("div","","update-fill"); fill.style.width = percent + "%"; bar.append(fill); words.append(bar);
      detail(state === "verifying" ? t("正在核对安装包…") : updateProgress.total ? t("{p}% · {a} / {b} MB",{p: percent, a: mb(updateProgress.received), b: mb(updateProgress.total)}) : t("正在连接…"));
      if(state === "downloading") actions.append(button(t("取消"),() => send("cancelUpdate", "")));
    } else if(state === "ready") {
      title(t("更新已下载 · {v}",{v: update.latest})); detail(t("秘书空闲时会自动更新。"));
    } else if(state === "failed") {
      title(t("下载没有完成")); detail(updateProgress.message || t("检查一下网络，再试一次。"));
      actions.append(button(t("重试"), start, true));
    }
  }
  // When the last check ran, so "已是最新版本" never looks stale: 今天 15:01 检查 / 昨天 09:30 检查 / 12月9日检查.
  function checkedWhen(iso) {
    const when = new Date(iso);
    if(isNaN(when)) return "";
    const day = d => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime(), now = new Date();
    const time = when.toLocaleTimeString(lang === "en" ? "en-US" : "zh-CN", {hour:"2-digit", minute:"2-digit", hour12:false});
    const days = Math.round((day(now) - day(when)) / 86400000);
    if(days === 0) return t("今天 {time} 检查",{time});
    if(days === 1) return t("昨天 {time} 检查",{time});
    return t("{date}检查",{date: lang === "en" ? when.toLocaleDateString("en-US",{month:"short", day:"numeric"}) : `${when.getMonth()+1}月${when.getDate()}日`});
  }
  // The desktop pet lives in the Mac app, so this switch only shows inside it; the menu bar's toggle stays in sync.
  if(window.webkit?.messageHandlers?.setPetVisible) {
    $("pet-settings").hidden = false;
    $("pet-visible").addEventListener("change", () => window.webkit.messageHandlers.setPetVisible.postMessage($("pet-visible").checked));
  }
  window.ddSetPetVisible = visible => { $("pet-visible").checked = !!visible; };
  // The Dock icon or the menu bar brought the window back: stay on the same page, just bring its data up to date.
  window.ddWindowOpened = () => { if(capability) refresh(); };
  $("check-update").addEventListener("click",async () => {
    if(checkingUpdate) return;
    checkingUpdate = true;
    const button = $("check-update"); button.disabled = true;
    renderVersion(status.service);
    try { status.service.update = await json("/v1/updates/check",{}); }
    catch(error) { announce(error.message); }
    finally { checkingUpdate = false; button.disabled = !fresh; renderVersion(status.service); }
  });
  // Welcome screen. Steps 1-2 (working folder, background service) run in the Mac app before this page exists;
  // this page continues at step 3. It also shows up later when Attention can't start the user's tool (not there, too
  // old). Sign-in and model problems are the tool's own: they show in the secretary's terminal (see renderTrouble).
  // Shown as a checklist: done steps get a tick, the current one spins, a failed one gets a cross with the fix under it.
  const WELCOME_STEPS = localized(["准备工作目录","启动本地后台","选择 AI 工具","检查版本","叫醒秘书"]);
  const LAST_STEP = WELCOME_STEPS.length;
  const STEP_OF_CHECK = {installed: 4, version: 4};
  const FAIL_TITLE = {installed: "没找到 {tool}", version: "{tool} 版本太旧"};
  const welcome = {mode: null, dismissed: null};   // mode: running | failed | trust | login | ready
  let toolChecking = false;   // Settings › AI 工具: a switch is being checked
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  function welcomeShow() { const root = $("welcome"); root.hidden = false; root.classList.remove("leaving"); }
  function welcomeHide() {
    const root = $("welcome"); if(root.hidden) return;
    root.classList.add("leaving"); setTimeout(() => { root.hidden = true; root.classList.remove("leaving"); }, 350);
  }
  // state: active (spinner) | failed (cross) | waiting (needs the user) | done (every step ticked).
  // The current step's detail and buttons open right under its row; once all are done they sit under the list.
  function welcomeStep(n, text, state="active") {
    $("welcome").classList.toggle("failed", state === "failed");
    const list = $("welcome-steps"), detail = $("welcome-detail"), actions = $("welcome-actions");
    detail.replaceChildren(); actions.replaceChildren();
    list.replaceChildren();
    WELCOME_STEPS.forEach((label, index) => {
      const number = index + 1, current = number === n && state !== "done";
      const status = state === "done" || number < n ? "done" : current ? state : "pending";
      const row = node("li", "", `welcome-row ${status}`);
      row.append(node("span", "", "welcome-mark-icon"), node("span", current && text ? text : t(label), "welcome-label"));
      if(current) row.setAttribute("aria-current", "step");
      list.append(row);
      if(current) row.append(detail, actions);
    });
    $("welcome-body").querySelector(".welcome-done")?.remove();
    if(state === "done") $("welcome-body").append(node("p", text, "welcome-done"), detail, actions);
    $("welcome-step").textContent = text || t(WELCOME_STEPS[n - 1] || "");
  }
  function welcomeAction(label, action, quiet=false) {
    const el = node("button", label, quiet ? "link-button" : "primary-dark"); el.type = "button";
    el.addEventListener("click", action); $("welcome-actions").append(el); return el;
  }
  function failedCheck(report) { return (report?.checks || []).find(check => !check.ok); }
  function welcomeFail(report) {
    const check = failedCheck(report), n = check ? (STEP_OF_CHECK[check.id] || LAST_STEP) : LAST_STEP;
    const tool = office?.task_tool === "codex" ? "Codex" : "Claude Code";
    welcome.mode = "failed"; welcomeShow();
    welcomeStep(n, check ? t(FAIL_TITLE[check.id] || "检查没有通过。",{tool}) : t("{name}没能启动",{name: office?.secretary_name || t("秘书")}), "failed");
    const detail = $("welcome-detail");
    const why = node("p"); why.append(inlineMarkdown(report?.summary || t("检查没有通过。"))); detail.append(why);
    if(report?.fix) { const fix = node("p"); fix.append(node("strong", t("怎么解决：")), inlineMarkdown(report.fix)); detail.append(fix); }
    copyableInline(detail);
    welcomeAction(t("重新检查"), () => runWelcome());
    if(status?.service?.onboarded) welcomeAction(t("先看看"), () => { welcome.dismissed = report?.checked_at || "x"; welcome.mode = null; welcomeHide(); }, true);
  }
  function welcomeTrust() {
    welcome.mode = "trust"; welcomeShow();
    welcomeStep(LAST_STEP, t("需要你确认一次"), "waiting");
    $("welcome-detail").append(node("p", t("到「{name}」页面，在终端里选 “Yes, I trust this folder”，按回车。之后不用再确认。",{name: office?.secretary_name || t("秘书")})));
    welcomeAction(t("去确认"), () => { welcome.mode = "confirming"; welcomeHide(); openTerminal("secretary"); });
  }
  function welcomeLogin(tool) {
    const name = tool === "codex" ? "Codex" : "Claude Code";
    welcome.mode = "login"; welcomeShow();
    welcomeStep(LAST_STEP, t("需要先登录 {tool}",{tool: name}), "waiting");
    $("welcome-detail").append(node("p", t("到「{name}」页面，在终端里按提示登录 {tool}。登录好之后秘书会自己接着干活。",{name: office?.secretary_name || t("秘书"), tool: name})));
    welcomeAction(t("去登录"), () => { welcome.mode = "confirming"; welcomeHide(); openTerminal("secretary"); });
  }
  function welcomeReady() {
    welcome.mode = "ready"; welcomeShow();
    welcomeStep(LAST_STEP, t("准备好了"), "done");
    welcomeAction(t("进入"), async () => {
      try { await json("/v1/onboarding/done",{}); status.service.onboarded = true; } catch(error) { announce(error.message); }
      welcome.mode = null; welcomeHide(); showPage("terminal");
    });
  }
  // First run: which tool the secretary uses. Both always show; one that isn't on this computer can't be picked.
  // The one used more recently here is preselected.
  async function welcomeChooseTool() {
    const info = await json("/v1/tools");
    if(info.chosen) return;
    const NAMES = {claude:"Claude Code", codex:"Codex"};
    let picked = info.available[info.recent] ? info.recent : ["claude","codex"].find(tool => info.available[tool]) || null;
    await new Promise((resolve, reject) => {
      welcomeStep(3, t("你的秘书用哪个？"), "waiting");
      const detail = $("welcome-detail"), choices = node("div","","tool-choices");
      ["claude","codex"].forEach(tool => {
        const card = node("button","","tool-choice"); card.type = "button";
        card.append(node("strong",NAMES[tool]), node("span",info.available[tool] ? t("已检测到") : t("没检测到"),"tool-state"));
        card.disabled = !info.available[tool];
        card.setAttribute("aria-pressed", String(tool === picked));
        card.addEventListener("click",() => { picked = tool; choices.querySelectorAll(".tool-choice").forEach(other => other.setAttribute("aria-pressed", String(other === card))); });
        choices.append(card);
      });
      detail.append(choices);
      if(!picked) {
        const fix = node("p"); fix.append(inlineMarkdown(t("这台电脑上还没有可用的 Claude Code 或 Codex。在终端装好其中一个并登录，然后点「重新检查」。")));
        detail.append(fix);
        welcomeAction(t("重新检查"), () => resolve(welcomeChooseTool()));
        return;
      }
      detail.append(node("p",t("之后可以在设置里改"),"subtle"));
      welcomeAction(t("继续"), async () => {
        welcomeStep(3);   // saving the choice re-runs the free checks: show it working, not a frozen button
        try { await json("/v1/settings/task-tool",{tool: picked}); resolve(); } catch(error) { reject(error); }
      });
    });
  }
  // Each step stays up at least a second, even when its work is done sooner, so the user can read it; the list may
  // run a little behind the background.
  const WELCOME_STEP_MINIMUM = 1000;
  let welcomeStepShownAt = 0;
  async function nextWelcomeStep(n) {
    await pause(WELCOME_STEP_MINIMUM - (Date.now() - welcomeStepShownAt));
    welcomeStep(n); welcomeStepShownAt = Date.now();
  }
  async function runWelcome() {
    if(welcome.mode === "running") return;
    welcome.mode = "running"; welcome.dismissed = null; welcomeShow();
    try {
      // Steps 1-2 already ran in the Mac app before this page existed: tick them off so the user sees they happened.
      await nextWelcomeStep(1);
      await nextWelcomeStep(2);
      await nextWelcomeStep(3);
      if(!status?.service?.onboarded) await welcomeChooseTool();   // first run only; later it's in Settings
      await nextWelcomeStep(4);
      const checked = await json("/v1/setup/check",{});
      if(!checked.ok) return welcomeFail(checked);   // a failure shows at once
      await nextWelcomeStep(5);
      for(let waited = 0; waited < 90000; waited += 1500) {   // the secretary starts within a few seconds
        if(waited === 6000) $("welcome-detail").append(node("p", t("秘书第一次启动要多等一会儿"), "subtle"));
        const data = await json("/v1/terminals");
        const secretary = (data.terminals || []).find(tab => tab.key === "secretary");
        if(secretary?.awaiting_trust) return welcomeTrust();
        if(secretary?.awaiting_login) return welcomeLogin(secretary.tool);
        if(secretary?.open && waited >= 4500) return welcomeReady();   // a trust question can take a few seconds to appear
        await pause(1500);
      }
      welcomeFail({summary: t("秘书终端正在启动……"), fix: ""});
    } catch(error) { welcomeFail({summary: error.message}); }
  }
  // Called on every refresh: decide whether the welcome screen should be showing.
  function renderWelcome(setup, awaitingTrust, awaitingLogin) {
    if(["running","ready"].includes(welcome.mode)) return;
    const onboarded = !!status.service.onboarded;
    if(!onboarded && welcome.mode === null) { runWelcome(); return; }
    if(welcome.mode === "confirming") {
      if(!awaitingTrust && !awaitingLogin) { onboarded ? (welcome.mode = null) : welcomeReady(); }
      return;
    }
    if(setup && !setup.ok) {
      if(welcome.dismissed && welcome.dismissed === setup.checked_at) return;
      if(welcome.mode !== "failed" || $("welcome").dataset.key !== setup.checked_at) { $("welcome").dataset.key = setup.checked_at || ""; welcomeFail(setup); }
      return;
    }
    if(awaitingTrust && welcome.mode !== "trust") { if(!welcome.dismissed) welcomeTrust(); return; }
    if(awaitingLogin && !awaitingTrust && welcome.mode !== "login") { if(!welcome.dismissed) welcomeLogin(awaitingLogin); return; }
    if(!awaitingTrust && !awaitingLogin && ["failed","trust","login"].includes(welcome.mode)) { welcome.mode = null; welcomeHide(); }
  }
  function render() {
    $("today-date").textContent = new Intl.DateTimeFormat(locale(),{dateStyle:"full"}).format(new Date());
    const model = status.service.model_state;
    const badge = $("service-state");
    const availability = status.service.availability;
    renderVersion(status.service);
    const setup = status.service.setup;
    renderWelcome(setup, status.service.awaiting_trust, status.service.awaiting_login);
    if(setup && !setup.ok) {
      badge.textContent = t("{name}没能启动",{name: office.secretary_name || t("秘书")}); badge.dataset.state = "offline";
    } else if(availability && !availability.online) {
      badge.textContent = t("{name}离线 · {reason}",{name: office.secretary_name || t("秘书"), reason: offlineReasons[availability.reason] || t("暂不可用")}); badge.dataset.state = "offline";
    } else {
      const working = status.service.activity === "working";
      const name = office.secretary_name || t("秘书");
      badge.textContent = t(model === "error" ? "{name}需要检查" : working ? "{name}工作中" : "{name}休息中",{name});
      badge.dataset.state = model === "error" ? "offline" : working ? "working" : "resting";
    }
    $("home-updated").textContent = office.home_updated_at ? t("更新于 {time}",{time: when(office.home_updated_at)}) : t("尚未发布");
    renderToday();
    const actions=status.actionable || office.actionable;
    const waiting = actions?.waiting_items || [];
    $("decision-count").textContent = waiting.length;
    renderOnce("decisions",waiting,renderWaitingItems);
    renderOnce("office-decisions",status.decisions.filter(d=>!d.item_id),renderDecisionForms);
    const detail = $("detail-decisions");
    if(detail && $("detail-dialog").open) renderOnce("detail-decisions",status.decisions.filter(d=>d.item_id === detail.dataset.item),renderDecisionForms);
    promptRequestedDeletes(status.decisions).catch(error => announce(error.message));
    syncItemPage(office.open_items);
    renderTaskTool();
    document.querySelectorAll("[data-write]").forEach(el => el.disabled = !fresh || el.hasAttribute("data-builtin"));
    const name = office.secretary_name || t("秘书");
    document.querySelector('[data-page="terminal"]').textContent = name;
    if(document.activeElement !== $("secretary-name") && !$("secretary-name").dataset.edited) $("secretary-name").value = name;
  }
  // The secretary hit something only the user can sort out (signed out, quota, model, policy, or it keeps exiting).
  // Attention doesn't diagnose it: the tool explains itself in the secretary's terminal, so the banner leads there.
  function renderTrouble() {
    const trouble = status?.service?.trouble, root = $("trouble");
    root.hidden = !trouble;
    if(!trouble) { root.dataset.key = ""; return; }
    const key = JSON.stringify([lang, trouble.since, trouble.other_tool]);
    if(root.dataset.key === key) return;
    root.dataset.key = key; root.replaceChildren();
    const text = node("span", t("{name}遇到了点问题，需要你看一眼。", {name: office?.secretary_name || t("秘书")}));
    if(trouble.other_tool) text.append(document.createTextNode(" " + t("也可以在设置里换成 {tool}。", {tool: trouble.other_tool})));
    const look = node("button", t("去看看"), "primary"); look.type = "button";
    look.addEventListener("click", () => openTerminal("secretary"));
    root.append(text, look);
  }
  // The service's own state shares the notice with short confirmations (导出、删除、跳转): a refresh replaces or clears
  // only what it put there itself, so a confirmation stays its few seconds.
  let serviceNotice = "";
  function renderServiceNotice() {
    renderTrouble();
    // Work paused (an explicit stop, or an update that paused it) says so; it isn't a model problem.
    const text = status.service.work_stopped ? t("工作已暂停。重新打开 Attention 就会继续。")
      : status.service.model_state === "unconfigured" ? t("秘书还没连上 AI 工具，暂时收不到消息。")
      : status.service.model_state === "disabled" ? t("秘书还没开始工作。重新打开 Attention 试试。")
      : status.service.model_state === "error" ? t("秘书上一轮没做完，你发的消息和记录都还在。看看「需要你拍板」里有没有要处理的。") : "";
    // A click's own success or error keeps its few seconds; the state shows on the refresh after it's gone.
    const clickNotice = !$("notice").hidden && $("notice").className !== "notice-state";
    if(text && $("notice").dataset.text !== text && !clickNotice) announce(text, "state");
    else if(serviceNotice && $("notice").dataset.text === serviceNotice) announce("");
    serviceNotice = text;
  }
  async function refresh() {
    if(refreshing) return;
    refreshing = true;
    try {
      [status,office] = await Promise.all([json("/v1/status"),json("/v1/secretary")]);
      fresh = true;
      if(status.service.language && status.service.language !== lang) applyLanguage(status.service.language);  // changed elsewhere
      render();
      // The secretary may have marked something done meanwhile; a failed load here isn't the service being offline.
      if(selectedPage === "done") loadDone().catch(error => announce(error.message));
      refreshTerminals();
      renderServiceNotice();
    } catch(error) {
      fresh = false; $("service-state").textContent = t("秘书离线 · 显示上次记录"); $("service-state").dataset.state = "offline";
      document.querySelectorAll("[data-write]").forEach(el => el.disabled = true); announce(error.message);
    } finally { refreshing = false; }
  }
  // ---- Done items: the 已完成 page, grouped by the day they were done ------------------------------------------
  const DONE_GROUPS = localized({today:"今天", yesterday:"昨天", week:"本周更早", earlier:"更早"});
  const startOfDay = value => { const day = new Date(value); day.setHours(0,0,0,0); return day; };
  function startOfWeek(now) { const monday = startOfDay(now); monday.setDate(monday.getDate() - (monday.getDay() + 6) % 7); return monday; }
  function doneGroup(when, now) {
    const days = Math.round((startOfDay(now) - startOfDay(when)) / 86400000);
    if(days <= 0) return "today";
    if(days === 1) return "yesterday";
    return when >= startOfWeek(now) ? "week" : "earlier";
  }
  async function loadDone() {
    const data = await json("/v1/items/done?limit=200");
    renderDone(data.items, new Date());
  }
  function renderDone(items, now) {
    const thisWeek = items.filter(item => new Date(item.completed_at) >= startOfWeek(now)).length;
    $("done-summary").textContent = thisWeek ? t("本周做完 {n} 件",{n: thisWeek}) : "";
    // The window refreshes every few seconds: redraw only when the list (or the day) changed.
    renderOnce("done-list",{items, day: startOfDay(now).getTime(), lang},(root) => {
      if(!items.length) { empty(root,t("做完的事会出现在这里。")); return; }
      const groups = new Map(Object.keys(DONE_GROUPS).map(key => [key, []]));
      items.forEach(item => groups.get(doneGroup(new Date(item.completed_at), now)).push(item));
      groups.forEach((values, key) => {
        if(!values.length) return;
        // Older days fold away so the page doesn't grow without end.
        const folded = key === "earlier";
        const group = node(folded ? "details" : "section","","done-group");
        if(folded) group.dataset.keep = "done-earlier";
        group.append(node(folded ? "summary" : "h2",t("{label} · {n} 件",{label: DONE_GROUPS[key], n: values.length})));
        values.forEach(item => group.append(doneRow(item, key)));
        root.append(group);
      });
    });
  }
  function doneRow(item, group) {
    const row = node("div","","done-row"), title = node("button","","done-title"); title.type = "button";
    title.append(node("span","✓","done-mark"),node("span",item.title));
    title.addEventListener("click",() => openItem(item.id));
    const when = new Date(item.completed_at);
    const time = group === "today" || group === "yesterday"
      ? when.toLocaleTimeString(locale(),{hour:"2-digit",minute:"2-digit"})
      : when.toLocaleDateString(locale(),{month:"numeric",day:"numeric"});
    const more = moreMenu([[t("说说结果 →"),() => tellResult(item.title)],[t("移回全部事项"),() => restoreItem(item)],[t("彻底删除"),() => deleteItem(item),"danger"]]);
    more.dataset.keep = "menu:" + item.id;
    row.append(title,node("span",time,"done-time"),more);
    return row;
  }
  // A "⋯" button with a short menu: [label, action, class] entries.
  function moreMenu(entries) {
    const more = node("details","","detail-more"), toggle = node("summary","⋯"), menu = node("div","","detail-menu");
    toggle.setAttribute("aria-label",t("更多"));
    entries.forEach(([label, action, cls]) => {
      const entry = button(label,async () => { more.open = false; await action(); });
      if(cls) entry.classList.add(cls);
      menu.append(entry);
    });
    more.append(toggle,menu);
    return more;
  }
  // A short confirmation in the floating notice that clears itself (a newer notice replaces it).
  function flashNotice(text) { announce(text, "success"); }
  async function afterItemsChanged() {
    signatures.delete("item-list"); await refresh();
    if(selectedPage === "done") await loadDone();
  }
  async function restoreItem(item) {
    await json(`/v1/items/${encodeURIComponent(item.id)}/restore`,{expected_revision:item.revision});
    await afterItemsChanged();
  }
  // Deleting can't be undone, so it always asks first, in the same words wherever it starts.
  // asked: the secretary asked for this delete (on the user's word); the dialog says so above the question.
  function confirmDelete(title, {asked = false} = {}) {
    const dialog = $("confirm-dialog");
    $("confirm-ask").hidden = !asked;
    $("confirm-title").textContent = t("彻底删除「{title}」？",{title});
    $("confirm-text").textContent = t("删除后找不回来。项目文件夹里的文件会保留。");
    const keep = node("button",t("保留")), remove = node("button",t("彻底删除"),"danger-solid");
    keep.type = remove.type = "button";
    keep.addEventListener("click",() => dialog.close("keep"));
    remove.addEventListener("click",() => dialog.close("delete"));
    $("confirm-actions").replaceChildren(keep,remove);
    dialog.returnValue = "";
    return new Promise(resolve => {
      dialog.addEventListener("close",() => resolve(dialog.returnValue === "delete"),{once:true});
      dialog.showModal(); keep.focus();
    });
  }
  // The secretary asked to delete an item: confirm right where the user is, one request at a time. In the secretary's
  // chat that's a bar docked under the terminal, in its own look; on other pages, the same dialog as their own 删除.
  // The card in 需要你拍板 stays as the fallback: answered there, the bar here goes away.
  const deletePrompted = new Set();
  let terminalConfirm = null;  // {id, close}: the request the bar under the terminal is asking about
  async function promptRequestedDeletes(decisions) {
    const pending = decisions.filter(d => d.proposal?.kind === "delete_item");
    if(terminalConfirm && !pending.some(d => d.decision_id === terminalConfirm.id)) terminalConfirm.close(null);
    if($("confirm-dialog").open || terminalConfirm) return;
    const request = pending.find(d => !deletePrompted.has(d.decision_id));
    if(!request) return;
    deletePrompted.add(request.decision_id);
    const inChat = selectedPage === "terminal" && term.key === "secretary";
    const approved = inChat ? await confirmInTerminal(request.decision_id, request.proposal.title)
                            : await confirmDelete(request.proposal.title, {asked: true});
    if(approved === null) return;   // answered elsewhere meanwhile
    await json(`/v1/decisions/${encodeURIComponent(request.decision_id)}/resolve`,{answer:{approved},payload_hash:request.payload_hash});
    await afterItemsChanged();
    if(!approved) return;
    // Deleted: say so where the user answered.
    const said = t("已删除「{title}」。",{title: request.proposal.title});
    if(inChat) flashTerminalBar(said); else flashNotice(said);
  }
  // Resolves true (彻底删除), false (保留) or null (closed because the request was answered elsewhere). It doesn't take
  // the keyboard: the user can keep typing to the secretary while it's up.
  function confirmInTerminal(id, title) {
    const bar = $("terminal-confirm"), stage = bar.parentElement;
    const text = node("span","","terminal-confirm-text");
    text.append(node("span","⚠ " + t("秘书请你确认"),"terminal-confirm-ask"), document.createTextNode(" " + t("彻底删除「{title}」？",{title}) + " "),
                node("span",t("删除后找不回来。项目文件夹里的文件会保留。"),"terminal-confirm-note"));
    const keep = node("button",t("保留"),"terminal-key"), remove = node("button",t("彻底删除"),"terminal-key terminal-key-danger");
    keep.type = remove.type = "button";
    clearTimeout(terminalBarFade);
    bar.replaceChildren(text, keep, remove); bar.hidden = false; stage.classList.add("confirming"); refitTerminal();
    return new Promise(resolve => {
      const close = answer => { terminalConfirm = null; bar.hidden = true; bar.replaceChildren(); stage.classList.remove("confirming"); refitTerminal(); resolve(answer); };
      keep.addEventListener("click", () => close(false)); remove.addEventListener("click", () => close(true));
      terminalConfirm = {id, close};
    });
  }
  // The bar under the terminal says the delete went through, then folds away (a new confirmation replaces it).
  let terminalBarFade = null;
  function flashTerminalBar(text) {
    const bar = $("terminal-confirm"), stage = bar.parentElement;
    bar.replaceChildren(node("span","✓ " + text,"terminal-confirm-text terminal-confirm-done"));
    bar.hidden = false; stage.classList.add("confirming"); refitTerminal();
    clearTimeout(terminalBarFade);
    terminalBarFade = setTimeout(() => {
      if(terminalConfirm) return;
      bar.hidden = true; bar.replaceChildren(); stage.classList.remove("confirming"); refitTerminal();
    }, 3000);
  }
  function refitTerminal() { if(term.fit) requestAnimationFrame(() => { try { term.fit.fit(); } catch {} }); }
  async function deleteItem(item) {
    if(!await confirmDelete(item.title)) return;
    await json(`/v1/items/${encodeURIComponent(item.id)}/delete`,{expected_revision:item.revision});
    if($("detail-dialog").open) $("detail-dialog").close();
    await afterItemsChanged();
    flashNotice(t("已删除「{title}」。",{title: item.title}));
  }
  // Done: the details close (the item leaves the list) and a notice says where it went, so it doesn't look lost.
  async function completeItem(item) {
    await json(`/v1/items/${encodeURIComponent(item.id)}`,{fields:{stage:"completed"},expected_revision:item.revision});
    window.webkit?.messageHandlers?.itemCompleted?.postMessage(item.id);
    if($("detail-dialog").open) $("detail-dialog").close();
    await afterItemsChanged();
    flashNotice(t("已完成，移到「已完成」里了。"));
  }
  // A task's project folder: one line in its details. Choosing (Finder can make a new folder) or removing saves at once.
  let taskWorkspacePicker=null;
  window.ddSetTaskWorkspacePath=(token,path)=>{
    if(!taskWorkspacePicker || taskWorkspacePicker.token!==token || typeof path!=='string')return;
    const {save}=taskWorkspacePicker; taskWorkspacePicker=null; save(path);
  };
  // editable: an open task's folder can be chosen, changed or removed; a done one's is only shown.
  function renderTaskWorkspace(root,item,workspace,editable=true) {
    taskWorkspacePicker=null;  // a picker opened for an earlier view of the task must not save into this one
    const row=node("div","","detail-folder");
    row.append(node("span","","detail-folder-icon"));
    const save=async path=>{
      try{
        await json(`/v1/items/${encodeURIComponent(item.id)}/workspace`,{choice:path?'existing':'none',path:path||null,expected_revision:item.revision});
        await openItem(item.id); await refresh();
      }catch(error){announce(error.message);}
    };
    const choose=()=>{
      const picker=window.webkit?.messageHandlers?.selectTaskWorkspace;
      if(picker){const token=crypto.randomUUID();taskWorkspacePicker={token,save};picker.postMessage({mode:'existing',token});return;}
      const path=window.prompt(t("项目文件夹的完整路径"),item.project_dir||"");
      if(path && path.trim())save(path.trim());
    };
    const controls=node("span","","detail-folder-actions");
    if(item.project_dir){
      // Shown short (~/code/shop-app); a click copies the full path.
      const path=node("code","\u200e"+item.project_dir.replace(/^\/Users\/[^/]+(?=\/|$)/,"~")+"\u200e","copyable");  // keep slashes in place when the start is cut
      path.title=item.project_dir; path.addEventListener("click",()=>copyText(item.project_dir)); row.append(path);
      if(editable) controls.append(button(t("更改"),choose),button(t("移除"),()=>save(null)));
    }else if(workspace){
      // No project folder, but the task's session keeps its files (a research document, notes) in its own folder.
      row.append(node("span",t("在 Attention 工作区"),"subtle"));
      const reveal=window.webkit?.messageHandlers?.revealWorkspace;
      if(reveal) controls.append(button(t("在访达中打开"),()=>reveal.postMessage(workspace)));
      else { const path=node("code","\u200e"+workspace.replace(/^\/Users\/[^/]+(?=\/|$)/,"~")+"\u200e","copyable"); path.title=workspace; path.addEventListener("click",()=>copyText(workspace)); row.append(path); }
      if(editable) controls.append(button(t("选择文件夹"),choose));
    }else{
      row.append(node("span",t("还没有项目文件夹"),"subtle"));
      controls.append(button(t("选择文件夹"),choose));
    }
    row.append(controls); root.append(row);
  }
  // How far away a deadline is, in words; the exact date stays in the tooltip.
  function deadlineDistance(deadline) {
    if(!deadline.date) return deadline.text;
    const today = new Date(); today.setHours(0,0,0,0);
    const days = Math.round((new Date(deadline.date + "T00:00:00") - today) / 86400000);
    return days > 1 ? t("还有 {n} 天",{n: days}) : days === 1 ? t("明天截止") : days === 0 ? t("今天截止") : t("已过 {n} 天",{n: -days});
  }
  // Task details answer three things only: what it is, what's next, and how to move it. Everything else lives with
  // the secretary (ask it for history) or in the task's session.
  async function openItem(ident) {
    const data = await json(`/v1/items/${encodeURIComponent(ident)}`), item = data.item;
    $("detail-title").textContent = item.title;
    const root = $("detail-body"); root.replaceChildren();
    const open = !CLOSED.includes(item.stage);
    const meta = node("div","","detail-meta");
    const initiative = data.execution_entry?.initiative;
    meta.append(statusTag(item, initiative) || node("span",stages[item.stage] || "","tag"));
    const deadline = deadlineOf(item);
    if(deadline) { const due = node("span",deadlineDistance(deadline),"deadline"); due.title = deadline.text; meta.append(due); }
    // Less used actions behind "…": marking done is the user's call, deleting is rare.
    const more = node("details","","detail-more"); const toggle = node("summary","⋯"); toggle.setAttribute("aria-label",t("更多"));
    const menu = node("div","","detail-menu"); more.append(toggle,menu);
    if(open) menu.append(button(t("标记完成"),() => completeItem(item)));
    // Move the task's session to the other tool, with its progress (shown once it has a session).
    const TOOL_NAME = {claude:"Claude Code", codex:"Codex"};
    const current = data.task_session?.tool, other = current === "codex" ? "claude" : "codex";
    if(open && current && office?.tools?.[other]) menu.append(button(t("改用 {tool} 继续",{tool:TOOL_NAME[other]}),async () => {
      const moved = await json(`/v1/items/${encodeURIComponent(ident)}/tool`,{tool:other});
      await showExecutionTab(moved.terminal);
    }));
    if(!open) menu.append(button(t("说说结果 →"),() => { $("detail-dialog").close(); tellResult(item.title); }),
                          button(t("移回全部事项"),async () => { await restoreItem(item); await openItem(ident); }));
    const remove = button(t("彻底删除"),() => deleteItem(item));
    remove.classList.add("danger"); menu.append(remove);
    if(data.task_session?.tool === "codex") meta.append(node("span","Codex","tag tool-tag"));
    meta.append(more); root.append(meta);
    // The next step, where the secretary also puts a conclusion and links the document that matters.
    // A done item's next_action is its result: what came of it, in the secretary's words or the user's.
    if(item.next_action) {
      const next = node("div","","detail-next-box"); next.append(node("span",open ? t("下一步") : t("结果"),"detail-label"));
      const text = node("p"); text.append(inlineMarkdown(item.next_action)); copyableInline(text); next.append(text); root.append(next);
    }
    // The secretary is researching this on its own (or about to): show it, and let the user step in.
    if(open && initiative) {
      const bar = node("div","","initiative-bar"), say = node("div","","initiative-text"), buttons = node("div","","initiative-actions");
      const act = async action => {
        try {
          const result = await json(`/v1/items/${encodeURIComponent(ident)}/initiative`,{action});
          if(result.terminal) { $("detail-dialog").close(); await showExecutionTab(result.terminal); }
          else { await openItem(ident); }
          signatures.delete("item-list"); await refresh();
        } catch(error) { announce(error.message); }
      };
      if(initiative.state === "queued") {
        say.append(node("strong",t("秘书准备调研这件事（排第 {n} 个）",{n: initiative.position})));
        buttons.append(button(t("我来接手"),() => act("take_over"),true),button(t("不用调研"),() => act("decline")));
      } else {
        const since = initiative.started_at ? new Date(initiative.started_at) : null;
        const time = since ? `${String(since.getHours()).padStart(2,"0")}:${String(since.getMinutes()).padStart(2,"0")}` : "";
        say.append(node("strong",time ? t("秘书正在自己调研这件事（{time} 开始）",{time}) : t("秘书正在自己调研这件事")),
                   node("span",t("在里面说话就算你接手。"),"subtle"));
        buttons.append(button(t("打开看看"),async () => { $("detail-dialog").close(); await showExecutionTab(initiative.execution_id); },true),
                       button(t("停下"),() => act("decline")));
      }
      bar.append(say,buttons); root.append(bar);
    }
    const actions = node("div","","actions detail-actions");
    if(open && !initiative) actions.append(button(t("去推进"),async()=>{
      const opened = await json(`/v1/items/${encodeURIComponent(ident)}/session`,{});
      if(opened.tool_unavailable) {
        // The task's tool is gone: say so, and offer the other one (its progress goes along).
        const gone = opened.tool_unavailable, other = {claude:"Claude Code", codex:"Codex"}[gone.other];
        if(!gone.other_available) { announce(t(gone.message) + " " + t("另一个工具也不可用，装好后再试。")); return; }
        if(!window.confirm(t(gone.message) + "\n\n" + t("要改用 {tool} 继续吗？之前的进展会带过去。",{tool: other}))) return;
        const moved = await json(`/v1/items/${encodeURIComponent(ident)}/tool`,{tool: gone.other});
        await showExecutionTab(moved.terminal);
        return;
      }
      await showExecutionTab(opened.terminal);
    },true));
    // A done item is for looking back: no more work on it from here, only 移回全部事项 or 彻底删除 in "⋯".
    if(open) actions.append(button(t("在秘书里更新"),async()=>{
      $("detail-dialog").close(); openTerminal("secretary");
      // Prefilled, not sent: the user finishes the sentence and presses Return themselves.
      inputs.append("secretary","\x1b[200~"+t("关于「{title}」：",{title: item.title})+"\x1b[201~");
    }));
    if(actions.childNodes.length) root.append(actions);
    if(open) {
      const questions = node("div");
      questions.id = "detail-decisions"; questions.dataset.item = ident; root.append(questions);
      signatures.delete("detail-decisions");
      renderOnce("detail-decisions",(status?.decisions || []).filter(d=>d.item_id === ident),renderDecisionForms);
    }
    const workspace = data.execution_entry?.workspace;
    if(open || item.project_dir || workspace) renderTaskWorkspace(root,item,workspace,open);
    if(!$("detail-dialog").open) $("detail-dialog").showModal();
  }

  // ---- Terminals: every agent is a Claude session in a Host-owned terminal --------------------------
  // Input is scoped to one terminal and serialized. Failed requests are never replayed automatically.
  function createTerminalInputQueue(send, onError) {
    const states = new Map();
    const state = key => { if(!states.has(key)) states.set(key,{pending:"",sending:false,failed:null,timer:null}); return states.get(key); };
    async function flush(key) {
      const s = state(key); clearTimeout(s.timer);
      if(s.sending || s.failed || !s.pending) return;
      // Keep requests below the character/UTF-8 input limit without splitting a surrogate pair.
      let length=Math.min(s.pending.length,16000);
      if(length<s.pending.length && /[\uD800-\uDBFF]/.test(s.pending[length-1]))length--;
      const data = s.pending.slice(0,length); s.pending = s.pending.slice(length); s.sending = true;
      try { await send(key,data); }
      catch(error) { s.failed = {data,error}; onError(key,error); }
      finally { s.sending = false; }
      if(!s.failed && s.pending) await flush(key);
    }
    return {
      append(key,data) { const s=state(key); if(s.failed) return false; s.pending+=data; clearTimeout(s.timer); s.timer=setTimeout(()=>flush(key),10); return true; },
      flush,
      blocked(key) { return !!state(key).failed; },
      busy(key) { const s=state(key); return s.sending || !!s.pending || !!s.failed; },
      retained(key) { const s=state(key); return {uncertain:s.failed?.data || "",unsent:s.pending}; },
      resume(key) { const s=state(key); clearTimeout(s.timer); s.failed=null; s.pending=""; },
    };
  }
  // Claude asks the terminal for every mouse move. Each one would be a request to the Host, and wheel scrolls (which
  // Claude handles itself in its full-screen view) queued behind them. Bare moves (no button: code 35, plus Shift,
  // Alt or Ctrl bits) are dropped; clicks, drags and the wheel still go through.
  function withoutBareMouseMoves(data) {
    return data.replace(/\x1b\[<(\d+);\d+;\d+M/g,(report,code) => (Number(code) & ~28) === 35 ? "" : report);
  }
  const term = {key:null, xterm:null, fit:null, abort:null, tabs:[]};
  const closingTerminals = new Set();
  // While a terminal has nothing worth showing yet (no tab, or Claude still drawing its first screen), a calm
  // loading view covers the black box; it lifts once the output has settled for a moment.
  const terminalLoading = {timer:null, cap:null};
  function setTerminalLoading(on) {
    clearTimeout(terminalLoading.timer); clearTimeout(terminalLoading.cap); terminalLoading.timer = null; terminalLoading.seen = 0;
    $("terminal-loading").classList.toggle("done",!on);
    if(on) terminalLoading.cap = setTimeout(() => setTerminalLoading(false),20000);
  }
  // What the secretary just did (a delete it asked to confirm, an item it changed) shows as soon as its output settles,
  // not at the next 5-second refresh.
  let replySettled = null;
  function refreshAfterReply() {
    clearTimeout(replySettled);
    replySettled = setTimeout(() => { if(capability) refresh(); }, 800);
  }
  function terminalOutputArrived(bytes) {
    // Lift as soon as real text is on screen. Waiting for the output to go quiet never ends while Claude is mid-turn
    // (its spinner redraws several times a second), so the cover would stay until its cap.
    if($("terminal-loading").classList.contains("done") || terminalLoading.timer) return;
    const visible = new TextDecoder().decode(bytes).replace(/\x1b\[[0-9;?]*[ -\/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[()=>][0-9A-Za-z]?|\s/g,"");
    terminalLoading.seen = (terminalLoading.seen || 0) + visible.length;
    if(terminalLoading.seen >= 20) terminalLoading.timer = setTimeout(() => setTerminalLoading(false),300);
  }
  const inputs = createTerminalInputQueue(async (key,data) => {
    const controller = new AbortController(), timer = setTimeout(()=>controller.abort(),10000);
    try {
      if(!capability) throw new Error(t("和 Attention 后台的连接断了，请重新打开窗口。"));
      const response = await fetch(`/v1/terminals/${encodeURIComponent(key)}/input`,{method:"POST",cache:"no-store",
        headers:{Authorization:`Bearer ${capability}`,"Content-Type":"application/json"},body:JSON.stringify({data}),signal:controller.signal});
      if(!response.ok) throw new Error(String(response.status));
      await response.json();
    } finally { clearTimeout(timer); }
  }, key => renderInputProblem(key));
  function renderInputProblem(key) {
    const root=$("terminal-input-status");
    if(term.key!==key) return;
    root.replaceChildren(); root.hidden=!inputs.blocked(key);
    if(root.hidden) return;
    root.append(node("span",t("不确定刚才的消息有没有发出去，先看一眼终端，避免发两遍。")));
    root.append(button(t("复制保留的输入"),async()=>{
      const value=inputs.retained(key); await navigator.clipboard.writeText(value.uncertain+value.unsent);
    }));
    root.append(button(t("已核对，继续输入"),async()=>{ inputs.resume(key); root.hidden=true; term.xterm?.focus(); }));
  }
  const tabLabel = tab => `${tab.key === "secretary" ? (office?.secretary_name || t("秘书")) : tab.title}${tab.tool === "codex" ? " · Codex" : ""}${tab.open ? (tab.idle ? "" : " ●") : t("（已结束）")}`;
  // The secretary listens to the user first: while something typed to it is unsent, it takes in nothing new. When that
  // holds back changes the user just made, a notice stays (on every page) until they have reached the secretary:
  // first 秘书在等你发出那条消息, then, once the words are sent or deleted, 正在把你刚才的改动交给秘书… until delivered.
  var draftNoticeActive = false, draftNoticeTabs = [];
  function renderDraftNotice(tabs = draftNoticeTabs) {
    draftNoticeTabs = tabs || [];
    const secretary = draftNoticeTabs.find(tab => tab.key === "secretary");
    const waiting = (office?.pending_inputs || 0) > 0, drafting = !!secretary?.user_typing;   // words in the box, not the moment after Enter
    if(drafting && waiting) draftNoticeActive = true;
    if(!waiting) draftNoticeActive = false;
    const state = !draftNoticeActive ? "" : drafting ? "draft" : "handing";
    const root = $("draft-notice"), key = [state, state === "draft" && selectedPage !== "terminal", lang].join("|");
    if(root.dataset.key === key) return;
    root.dataset.key = key; root.hidden = !state;
    if(!state) { root.replaceChildren(); return; }
    if(state === "handing") { root.replaceChildren(node("span",t("正在把你刚才的改动交给秘书…"),"draft-notice-text")); return; }
    const tip = node("span","","help-tip"), help = node("button","?","help-button"); help.type = "button";
    help.setAttribute("aria-label",t("说明")); help.setAttribute("aria-describedby","draft-help");
    const text = node("span",t("秘书优先听你说话：你打了字还没发出时，它先等你。发出或删掉，它就接着处理你刚才的改动。"),"help-text help-wide");
    text.id = "draft-help"; text.setAttribute("role","tooltip"); tip.append(help,text);
    root.replaceChildren(node("span",t("秘书在等你发出那条消息"),"draft-notice-text"), tip);
    if(selectedPage !== "terminal") {   // on the secretary's page the words are right there
      const go = node("button",t("回到草稿 →"),"draft-notice-go"); go.type = "button";
      go.addEventListener("click",() => { showPage("terminal"); openTerminal("secretary"); });
      root.append(go);
    }
  }
  async function refreshTerminals() {
    try {
      const data = await json("/v1/terminals");
      renderDraftNotice(data.terminals);
      // The secretary first; finished executor tabs are hidden (the secretary reopens them on the same session).
      term.tabs = data.terminals.filter(tab => tab.open || tab.key === term.key)
        .sort((a,b) => (a.key === "secretary" ? -1 : b.key === "secretary" ? 1 : 0));
      renderOnce("terminal-tabs",{tabs:term.tabs,key:term.key},(root,value) => {
        value.tabs.forEach(tab => {
          const tabButton = node("button",tabLabel(tab),"terminal-tab"); tabButton.type = "button";
          if(tab.key === value.key) tabButton.setAttribute("aria-current","true");
          tabButton.title = `${tab.key === "secretary" ? (office?.secretary_name || t("秘书")) : tab.title}${tab.session_id ? `\nSession ID：${tab.session_id}` : ""}`;
          tabButton.addEventListener("click",() => openTerminal(tab.key));
          if(tab.key === "secretary" || !tab.open) { root.append(tabButton); return; }
          // Executors and sessions you opened can be closed; the session is kept and can be reopened from its task.
          const wrap = node("span","","terminal-tab-wrap");
          const close = node("button","×","tab-close"); close.type = "button";
          close.title = t("关闭这个终端（会话保留，可从任务里重新打开）");
          close.addEventListener("click",async event => {
            event.stopPropagation();
            await inputs.flush(tab.key);
            if(inputs.busy(tab.key)) { announce(t("输入尚未确认，请核对终端后再关闭。")); return; }
            closingTerminals.add(tab.key);  // focus reports from the closing tab must not reach a closed session
            try { await json(`/v1/terminals/${encodeURIComponent(tab.key)}/close`,{}); }
            catch(error) { closingTerminals.delete(tab.key); announce(error.message); return; }
            if(term.key === tab.key) { if(term.abort) term.abort.abort(); if(term.xterm) { term.xterm.dispose(); term.xterm = null; } term.key = null; }
            inputs.resume(tab.key); closingTerminals.delete(tab.key);  // reopening the same session starts clean
            signatures.delete("terminal-tabs"); await refreshTerminals();
          });
          wrap.append(tabButton,close); root.append(wrap);
        });
        if(!value.tabs.length) empty(root,data.available ? t("秘书终端正在启动……") : t("秘书还没准备好，稍等一下。"));
        if(!value.tabs.length && !data.available) setTerminalLoading(false);  // nothing is starting: don't pretend
      });
      if(selectedPage === "terminal" && !term.key && term.tabs.length) openTerminal(term.tabs[0].key);
      const current = term.tabs.find(tab => tab.key === term.key);
      $("terminal-note").textContent = current?.session_id ? `Session ID：${current.session_id}` : "";
    } catch(error) { /* the status refresh reports connection problems */ }
  }
  async function openExecutionTerminal(ident) {
    // A task keeps its execution session: reopen it if the secretary closed it, then show its tab.
    await json(`/v1/executions/${encodeURIComponent(ident)}/terminal`,{});
    await showExecutionTab(ident);
  }
  async function showExecutionTab(ident) {
    $("detail-dialog").close(); signatures.delete("terminal-tabs");
    if(term.key) inputs.flush(term.key);
    term.key = null; if(term.abort) term.abort.abort(); if(term.xterm) { term.xterm.dispose(); term.xterm = null; }
    await refreshTerminals(); openTerminal(ident);
  }
  function openTerminal(key) {
    showPage("terminal");
    if(term.key === key && term.xterm) { term.xterm.focus(); return; }
    if(term.abort) term.abort.abort();
    if(term.xterm) term.xterm.dispose();
    if(term.key) inputs.flush(term.key);
    term.key = key; renderInputProblem(key);
    const xterm = new window.Terminal({cursorBlink:true, fontSize:13, scrollback:5000,
      fontFamily:"ui-monospace, SFMono-Regular, Menlo, monospace", theme:{background:"#1e1f1c", foreground:"#e8e6df"}});
    const fit = new window.FitAddon.FitAddon();
    xterm.loadAddon(fit); xterm.open($("terminal-host"));
    term.xterm = xterm; term.fit = fit;
    xterm.onData(data => {
      if(closingTerminals.has(key)) return;
      // Colour reports are answered by the Host (a session may run with no window open); drop this window's copy.
      data = withoutBareMouseMoves(data.replace(/\x1b\](?:10|11);rgb:[0-9a-fA-F\/]+(?:\x07|\x1b\\)/g,""));
      if(!data) return;
      if(!inputs.append(key,data)) renderInputProblem(key);
    });
    xterm.onResize(size => { json(`/v1/terminals/${encodeURIComponent(key)}/resize`,{cols:size.cols,rows:size.rows}).catch(() => {}); });
    requestAnimationFrame(() => { try { fit.fit(); } catch {} xterm.focus(); });
    signatures.delete("terminal-tabs"); refreshTerminals();
    setTerminalLoading(true);
    streamTerminal(key, xterm);
  }
  async function secretaryReopened(key, controller) {
    while(term.key === key && capability && !controller.signal.aborted) {
      await new Promise(resolve => setTimeout(resolve,2000));
      try {
        const data = await json("/v1/terminals");
        if(term.key !== key || controller.signal.aborted) return false;
        if(data.terminals.some(tab => tab.key === key && tab.open)) return true;
      } catch {}
    }
    return false;
  }
  async function streamTerminal(key, xterm) {
    let offset = 0;
    const controller = new AbortController(); term.abort = controller;
    while(term.key === key && capability) {
      try {
        const response = await fetch(`/v1/terminals/${encodeURIComponent(key)}/stream?after=${offset}&max_seconds=25`,
          {headers:{Authorization:`Bearer ${capability}`}, cache:"no-store", signal:controller.signal});
        if(!response.ok) throw new Error(String(response.status));
        const reader = response.body.getReader(), decoder = new TextDecoder();
        let buffer = "";
        read: for(;;) {
          const {value, done} = await reader.read();
          if(done) break;
          buffer += decoder.decode(value,{stream:true});
          const frames = buffer.split("\n\n"); buffer = frames.pop();
          for(const frame of frames) {
            const line = frame.split("\n").find(entry => entry.startsWith("data: "));
            if(!line) continue;
            const chunk = JSON.parse(line.slice(6));
            if(chunk.truncated || chunk.start > offset) xterm.write("\r\n["+t("更早的内容太长，已经不显示了。")+"]\r\n");
            if(chunk.data) { const bytes = Uint8Array.from(atob(chunk.data),c => c.charCodeAt(0)); xterm.write(bytes); terminalOutputArrived(bytes);
              if(key === "secretary") refreshAfterReply(); }
            offset = chunk.offset;
            if(chunk.open === false) {
              setTerminalLoading(false);
              if(key !== "secretary") { xterm.write("\r\n\x1b[2m[" + t("会话已结束。秘书会在需要时从同一个会话重新打开。") + "]\x1b[0m\r\n"); return; }
              // The secretary restarts on the same session (a Skill added, the language changed): wait and rejoin it.
              xterm.write("\r\n\x1b[2m[" + t("秘书正在重新打开……") + "]\x1b[0m\r\n");
              if(!await secretaryReopened(key, controller)) return;
              xterm.reset(); offset = 0; setTerminalLoading(true);
              break read;
            }
          }
        }
      } catch(error) {
        if(controller.signal.aborted) return;
        await new Promise(resolve => setTimeout(resolve,1500));
      }
    }
  }
  window.addEventListener("resize",() => { if(term.fit && selectedPage === "terminal") { try { term.fit.fit(); } catch {} } });
  function form(id, action) {
    $(id).addEventListener("submit",async event => {
      event.preventDefault(); if(!fresh) return;
      const submit = event.submitter; if(submit) submit.disabled = true;
      try { await action(); } catch(error) { announce(error instanceof SyntaxError ? t("JSON 格式不正确，输入已保留。") : error.message); }
      finally { if(submit) submit.disabled = !fresh; }
    });
  }
  // Settings tabs: 通用 / 秘书能力 / 秘书人格.
  document.querySelectorAll("[data-tab]").forEach(tab => tab.addEventListener("click",() => {
    document.querySelectorAll("[data-tab]").forEach(other => other.setAttribute("aria-selected", other === tab ? "true" : "false"));
    document.querySelectorAll("[data-panel]").forEach(panel => panel.hidden = panel.dataset.panel !== tab.dataset.tab);
    if(tab.dataset.tab !== "basic") loadKit();
  }));
  const KIT_SOURCE = localized({claude:"来自你的 Claude", codex:"来自你的 Codex", attention:"秘书帮你装的", builtin:"Attention 自带"});
  let kitTool = "claude";  // the Skills listed are from the secretary's tool
  // One list per tab: everything the secretary could use, ticked when it does. Ticking adds, unticking removes.
  function kitRow(item, used, kind) {
    const row = node("label","","kit-row");
    const builtin = item.source === "builtin";   // Attention's own Skills are always on
    const box = document.createElement("input"); box.type = "checkbox"; box.checked = used; box.dataset.write = ""; box.disabled = !fresh || builtin;
    if(builtin) box.dataset.builtin = "";
    box.addEventListener("change",async () => {
      box.disabled = true;
      try { renderKit(await json("/v1/secretary/kit",{action: box.checked ? "add" : "remove", kind, id: item.id})); }
      catch(error) { box.checked = !box.checked; announce(error.message); box.disabled = false; }
    });
    const text = node("div","","kit-text");
    text.append(node("strong",item.name || item.id));
    const meta = [item.kind === "plugin" ? t("插件") : null, KIT_SOURCE[item.source]].filter(Boolean).join(" · ");
    if(meta) text.append(node("span",meta,"kit-meta"));
    if(item.description) text.append(node("p",item.description,"kit-desc"));
    row.append(box, text);
    return row;
  }
  function renderKit(kit) {
    kitTool = kit.tool || "claude";
    const fill = (id, used, addable, kindOf) => {
      const root = $(id); root.replaceChildren();
      const all = [...used.map(item => [item, true]), ...addable.map(item => [item, false])]
        .sort((a,b) => (a[0].name || a[0].id).localeCompare(b[0].name || b[0].id));
      if(!all.length) root.append(node("p",kitTool === "codex" && id === "kit-skills" ? t("你的 Codex 里还没有可用的。可以直接跟秘书说要加什么。") : t("你的 Claude 里还没有可用的。可以直接跟秘书说要加什么。"),"subtle"));
      all.forEach(([item, on]) => root.append(kitRow(item, on, kindOf(item))));
      return [used.length, all.length];
    };
    const [skillsOn, skillsAll] = fill("kit-skills", kit.skills, kit.addable.skills, item => item.kind || "skill");
    const [mcpOn, mcpAll] = fill("kit-mcp", kit.mcp, kit.addable.mcp, () => "mcp");
    $("kit-skills-count").textContent = t("已选 {on} / {all}",{on: skillsOn, all: skillsAll});
    $("kit-mcp-count").textContent = t("已选 {on} / {all}",{on: mcpOn, all: mcpAll});
    if(!$("persona-text").dataset.edited) $("persona-text").value = kit.persona || "";
    document.querySelectorAll("[data-write]").forEach(el => el.disabled = !fresh || el.hasAttribute("data-builtin"));
  }
  async function loadKit() {
    try { renderKit(await (await api("/v1/secretary/kit")).json()); } catch(error) { announce(error.message); }
  }
  let communityConfig = null, communityLoading = false;
  function communityURL(value) {
    if(typeof value !== "string" || !/^https:\/\/discord\.gg\/[A-Za-z0-9_-]{2,100}$/.test(value)) return null;
    try {
      const url = new URL(value);
      if(url.protocol !== "https:" || url.hostname !== "discord.gg" || url.port || url.username || url.password || url.search || url.hash || !/^\/[A-Za-z0-9_-]{2,100}$/.test(url.pathname)) return null;
      return url.href;
    } catch { return null; }
  }
  function renderCommunity() {
    const link = $("community-link"), href = communityURL(communityConfig?.invite_url);
    if(href) { link.href = href; link.removeAttribute("aria-disabled"); }
    else { link.removeAttribute("href"); link.setAttribute("aria-disabled","true"); }
  }
  async function loadCommunity() {
    if(!capability || communityLoading || communityConfig) return;
    communityLoading = true;
    try { communityConfig = await json("/v1/community"); }
    catch { communityConfig = null; }
    finally { communityLoading = false; renderCommunity(); }
  }
  async function saveDownload(route,filename) {
    const response=await api(route),blob=await response.blob(),url=URL.createObjectURL(blob);
    const link=document.createElement("a");link.href=url;link.download=filename;link.click();setTimeout(()=>URL.revokeObjectURL(url),30000);
  }
  // Exported: say where it went, in place of the row's "Markdown 文件", for a few seconds.
  window.ddExported = path => {
    const sub = $("export-sub"), shown = String(path).replace(/^\/Users\/[^/]+(?=\/|$)/,"~");
    sub.textContent = t("已导出到 {path}",{path: shown}); sub.title = String(path); sub.classList.add("done");
    clearTimeout(sub.fade);
    sub.fade = setTimeout(() => { sub.textContent = t("Markdown 文件"); sub.title = ""; sub.classList.remove("done"); }, 8000);
  };
  $("export-readable").addEventListener("click",()=>{
    if(window.webkit?.messageHandlers?.exportLedger)window.webkit.messageHandlers.exportLedger.postMessage({});
    else saveDownload("/v1/ledger/export","secretary-ledger.md").then(()=>window.ddExported("secretary-ledger.md")).catch(error=>announce(error.message));
  });
  // Settings save themselves: shortly after you stop typing, and when you leave the field.
  function autosave(field, statusId, delay, save) {
    const statusEl = $(statusId); let timer = null, running = null, composing = false, lastSaved;
    const show = (text, fade) => { statusEl.textContent = text; clearTimeout(statusEl.fade); if(fade) statusEl.fade = setTimeout(() => { statusEl.textContent = ""; }, 2000); };
    const flush = () => {
      clearTimeout(timer); timer = null;
      if(composing || !field.dataset.edited) return running || Promise.resolve();
      if(running) return running;
      running = (async()=>{
        while(!composing && field.dataset.edited) {
          const value=field.value;
          if(value===lastSaved) { delete field.dataset.edited; break; }
          try {
            const message=await save(value); lastSaved=value;
            if(field.value===value) { delete field.dataset.edited; show(message || t("已保存"),true); }
          } catch(error) { show(error.message || t("没保存上，稍后会再试"),false); break; }
        }
      })().finally(()=>{running=null;});
      return running;
    };
    const schedule=()=>{ field.dataset.edited="1"; show("",false); clearTimeout(timer); if(!composing)timer=setTimeout(flush,delay); };
    field.addEventListener("compositionstart",()=>{composing=true;clearTimeout(timer);});
    field.addEventListener("compositionend",()=>{composing=false;schedule();});
    field.addEventListener("input",event=>{if(event.isComposing)composing=true;schedule();});
    field.addEventListener("blur",flush);
    field.form?.addEventListener("submit",event=>{event.preventDefault();flush();});
    window.addEventListener("online",flush);
    return {flush};
  }
  autosave($("persona-text"), "persona-status", 1200, async text => {
    await json("/v1/secretary/persona",{text});
    return t("已保存，秘书忙完这一轮后生效");
  });
  autosave($("secretary-name"), "name-status", 700, async value => {
    const name = value.trim();
    if(!name) throw new Error(t("名字不能为空"));
    await json("/v1/secretary/name",{name});
    signatures.delete("terminal-tabs"); await refresh();
    return t("已保存");
  });
  let itemPage = {query:"",items:[],total:0,request:0,snapshot:null,loading:false};
  function renderItemPage() {
    renderOnce("item-list",{items:itemPage.items,query:itemPage.query,structure:[office?.workstreams,office?.events]},(root,value)=>renderItems(root,value.items));
    $("load-more-items").hidden=itemPage.items.length>=itemPage.total;
    $("load-more-items").disabled=itemPage.loading;
    $("item-page-count").textContent=t("已加载 {shown} / {total} 项",{shown:itemPage.items.length,total:itemPage.total});
  }
  function syncItemPage(first) {
    if(itemPage.loading) return;
    const query=$("item-search").value.trim();
    if(itemPage.snapshot && itemPage.snapshot!==first.snapshot) {
      itemPage={...itemPage,request:itemPage.request+1};
      if(query) { loadItems(true).catch(error=>announce(error.message)); return; }
      // Rebase to the current prefix: never retain obsolete rows from a prior snapshot.
      itemPage={...itemPage,query:"",items:first.items,total:first.total,snapshot:first.snapshot};
    } else if(!query && itemPage.items.length<=200) {
      itemPage={...itemPage,query:"",items:first.items,total:first.total,snapshot:first.snapshot};
    }
    if(itemPage.query===query)renderItemPage();
  }
  async function loadItems(reset=true) {
    if(!reset && itemPage.loading) return;
    const query=$("item-search").value.trim(),request=itemPage.request+1;
    const offset=reset || itemPage.query!==query ? 0 : itemPage.items.length;
    const snapshot=offset ? itemPage.snapshot : null;
    itemPage={...itemPage,request,loading:true};renderItemPage();
    try {
      const data=await json(`/v1/items?query=${encodeURIComponent(query)}&open_only=true&limit=200&offset=${offset}${snapshot ? `&snapshot=${snapshot}` : ""}`);
      if(request!==itemPage.request || query!==$("item-search").value.trim())return;
      if(offset && data.snapshot!==snapshot) { await loadItems(true); return; }
      const items=offset ? [...itemPage.items,...data.items] : data.items;
      itemPage={query,items:[...new Map(items.map(item=>[item.id,item])).values()],total:data.total,request,snapshot:data.snapshot,loading:false};
      renderItemPage();
    } catch(error) {
      if(request!==itemPage.request)return;
      if(offset && error.status===409) { await loadItems(true); return; }
      throw error;
    } finally {
      if(request===itemPage.request) {itemPage.loading=false;renderItemPage();}
    }
  }
  $("load-more-items").addEventListener("click",()=>loadItems(false).catch(error=>announce(error.message)));
  $("item-search").addEventListener("input",() => {
    clearTimeout(searchTimer);searchTimer=setTimeout(()=>loadItems(true).catch(error=>announce(error.message)),220);
  });
  $("close-detail").addEventListener("click",() => $("detail-dialog").close());
  // Clicking anywhere outside an open dialog (its backdrop) closes it.
  for(const id of ["detail-dialog","artifact-dialog"]) {
    $(id).addEventListener("click",event => {
      const box = $(id).getBoundingClientRect();
      const outside = event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom;
      if(event.target === $(id) && outside) $(id).close();
    });
  }
  $("close-artifact").addEventListener("click",() => $("artifact-dialog").close());
  document.querySelectorAll("[data-page]").forEach(link => link.addEventListener("click",event => { event.preventDefault(); showPage(link.dataset.page); }));
  window.ddSetCapability = value => { if(typeof value === "string" && value.length >= 32) { capability = value; refresh(); loadCommunity(); } };
  document.addEventListener("visibilitychange",() => { if(!document.hidden && capability) refresh(); });
  setInterval(() => { if(!document.hidden && capability) refresh(); },5000);
  recordStatic(); translateStatic();
  const languageNames = {zh:"中文", en:"English"};
  function renderLanguagePicker() {
    $("language").textContent = languageNames[lang];
    for(const option of $("language-popup").children) {
      const selected = option.dataset.language === lang;
      option.setAttribute("aria-pressed",String(selected));
      option.lastElementChild.textContent = selected ? "✓" : "";
    }
  }
  for(const [code,name] of Object.entries(languageNames)) {
    const option = node("button","","tool-option");
    option.type = "button"; option.dataset.language = code;
    option.append(node("span",name),node("span","","tool-symbol"));
    option.onclick = async () => {
      closeLanguage(true);
      if(code === lang) return;
      $("language").disabled = true;
      try { await json("/v1/settings/language",{language:code}); applyLanguage(code); }
      catch(error) { announce(error.message); }
      finally { $("language").disabled = false; }
    };
    $("language-popup").append(option);
  }
  renderLanguagePicker();
  const toolNames = {claude:"Claude Code", codex:"Codex"};
  let guideTool = null, detecting = false;
  function bindPicker(trigger, popup, onOpen, onClose) {
    const container = trigger.parentElement;
    function close(focus = false) {
      popup.hidden = true;
      trigger.setAttribute("aria-expanded","false");
      if(onClose) onClose();
      if(focus) trigger.focus();
    }
    trigger.onclick = () => {
      if(!popup.hidden) return close();
      popup.hidden = false;
      trigger.setAttribute("aria-expanded","true");
      onOpen();
    };
    document.addEventListener("click",event => {
      if(!popup.hidden && !container.contains(event.target)) close();
    });
    container.addEventListener("focusout",event => {
      if(event.relatedTarget && !container.contains(event.relatedTarget)) close();
    });
    container.addEventListener("keydown",event => {
      if(event.key === "Escape" && !popup.hidden) { event.preventDefault(); close(true); }
    });
    return close;
  }
  const closeLanguage = bindPicker($("language"),$("language-popup"),() => {
    $("language-popup").querySelector('[aria-pressed="true"]').focus();
  });
  const closePicker = bindPicker($("task-tool"),$("tool-popup"),() => {
    renderTaskTool();
    $("tool-options").querySelector("button:not(:disabled)")?.focus();
  },() => { guideTool = null; });
  function renderTaskTool() {
    const tools = office?.tools || {}, current = office?.task_tool || "claude";
    $("task-tool").textContent = toolNames[current];
    $("task-tool").disabled = !office || toolChecking;
    $("kit-codex-note").hidden = current !== "codex";
    const note = $("task-tool-status");
    note.hidden = !office?.secretary_busy;
    note.textContent = note.hidden ? "" : office.secretary_draft_pending
      ? t("秘书对话里有未发送的消息。发出或清空后就可以切换。")
      : t("秘书还在忙，为了不打断它手上的事，等它空闲了再换。");
    if(!$("tool-popup").hidden) {
      $("tool-guide").hidden = !guideTool;
      $("tool-options").hidden = !!guideTool;
      if(!guideTool) renderOnce("tool-options",[lang,current,tools,office?.secretary_busy],root => {
        for(const [id,name] of Object.entries(toolNames)) {
          const option = node("button","","tool-option"); option.type = "button";
          const label = node("span",name);
          if(!tools[id]) label.append(node("small",t("在这台 Mac 上设置")));
          option.append(label,node("span",tools[id] ? (current === id ? "✓" : "") : "›","tool-symbol"));
          option.disabled = !!(tools[id] && current !== id && office?.secretary_busy);
          option.onclick = () => {
            if(!tools[id]) {
              guideTool = id;
              $("tool-guide-name").textContent = t("设置 {tool}",{tool:name});
              $("tool-guide-status").textContent = t("未检测到 {tool}。如果刚装好，可以重新检测。",{tool:name});
              $("tool-install-guide").href = id === "codex" ? "https://developers.openai.com/codex/cli/" : "https://code.claude.com/docs/en/setup";
              renderTaskTool(); $("tool-back").focus();
            } else {
              closePicker(true);
              if(current !== id) confirmTool(id);
            }
          };
          root.append(option);
        }
      });
    }
    // Tasks whose tool can't be used now: offer to continue them all in the other one.
    const NAMES = {claude:"Claude Code", codex:"Codex"}, stranded = office?.stranded || {};
    const gone = ["claude","codex"].find(tool => stranded[tool] > 0 && tools[tool === "claude" ? "codex" : "claude"]);
    $("stranded-row").hidden = !gone;
    if(gone) {
      const other = gone === "claude" ? "codex" : "claude";
      $("stranded-text").textContent = t("还有 {n} 个任务在用 {tool}，但 {tool} 现在用不了",{n: stranded[gone], tool: NAMES[gone]});
      $("stranded-move").textContent = t("一起改用 {tool}",{tool: NAMES[other]});
      $("stranded-move").dataset.tool = other;
    }

  }
  $("stranded-move").addEventListener("click",async () => {
    const button = $("stranded-move"); button.disabled = true;
    try { const result = await json("/v1/tools/move-stranded",{tool: button.dataset.tool}); announce(t("已改用，{n} 个任务会带着进展继续",{n: result.moved.length}), "success"); await refresh(); }
    catch(error) { announce(error.message); }
    finally { button.disabled = false; }
  });
  // Switching tools: confirm, check that it starts, then say how it went — all in one small dialog.
  function toolDialog(state, title, text, actions = []) {
    const dialog = $("tool-dialog");
    dialog.dataset.state = state;
    $("tool-dialog-title").textContent = title;
    $("tool-dialog-text").textContent = text;
    $("tool-dialog-actions").replaceChildren(...actions.map(([label, handler, primary]) => {
      const button = node("button", label, primary ? "primary-dark" : "");
      button.type = "button"; button.addEventListener("click", handler);
      return button;
    }));
    if(!dialog.open) dialog.showModal();
    $("tool-dialog-actions").querySelector(".primary-dark")?.focus();
  }
  function closeToolDialog() {
    toolChecking = false;
    renderTaskTool();
    if($("tool-dialog").open) $("tool-dialog").close();
  }
  async function switchTool(chosen) {
    const name = chosen === "codex" ? "Codex" : "Claude Code";
    toolChecking = true; $("task-tool").disabled = true;
    toolDialog("checking", t("换成 {tool}？",{tool: name}), t("正在检查 {tool} 能不能启动…",{tool: name}));
    try {
      office.task_tool = (await json("/v1/settings/task-tool",{tool: chosen})).task_tool;
      toolDialog("done", t("换成 {tool}？",{tool: name}), t("已换到 {tool}",{tool: name}));
      setTimeout(closeToolDialog, 1200);
    } catch(error) {
      toolDialog("error", t("没能换成 {tool}",{tool: name}), error.detail || error.message,
        [[t("知道了"), closeToolDialog], [t("重新检查"), () => switchTool(chosen), true]]);
    }
  }
  function confirmTool(chosen) {
    const name = toolNames[chosen];
    if(chosen === (office?.task_tool || "claude")) return;
    toolChecking = true;
    toolDialog("confirm", t("换成 {tool}？",{tool: name}),
      t("秘书会在 {tool} 上新开一个会话。事项、待办和你的偏好都存在 Attention 里，不会丢。已有任务继续用原来的工具。",{tool: name}),
      [[t("取消"), closeToolDialog], [t("换"), () => switchTool(chosen), true]]);
  }
  $("tool-back").onclick = () => {
    guideTool = null; renderTaskTool(); $("tool-options").querySelector("button:not(:disabled)")?.focus();
  };
  $("tool-recheck").onclick = async () => {
    if(detecting || !guideTool) return;
    const id = guideTool, button = $("tool-recheck");
    detecting = true; button.disabled = true; button.textContent = t("正在检测…");
    try {
      office.tools = (await json("/v1/tools/recheck",{})).available;
      if(guideTool !== id) return;
      if(office.tools[id]) {
        $("tool-back").click();
        announce(t("已检测到 {tool}",{tool:toolNames[id]}),"success");
      } else $("tool-guide-status").textContent = t("仍未检测到 {tool}。请按安装指引设置后再试。",{tool:toolNames[id]});
    } catch(error) { announce(error.message); }
    finally { detecting = false; button.disabled = false; button.textContent = t("重新检测"); }
  };
  // Esc closes the dialog only when it isn't checking.
  $("tool-dialog").addEventListener("cancel", event => {
    event.preventDefault();
    if($("tool-dialog").dataset.state !== "checking") closeToolDialog();
  });
  showPage(location.hash.slice(1));
})();
