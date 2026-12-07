// "Save to KB" panel in the viewer. Pick an entry (Nettle) and its whole page is loaded into
// the text box, "# Tea" lines and all, to edit as on the entry's own page. s (or Add selected
// text) puts the text selected in the book where the cursor is, with its first word linked
// to this page; Save saves the whole page. A new entry starts empty, in the book's topic.
// The sub-headings offered are the entry's topic's, or for a new entry the book's topic's.
// The panel stays open from page to page (and book to book), keeping the entry and any
// unsaved changes, until it's closed. Its width can be dragged.
(function () {
  const $ = (id) => document.getElementById(id);
  const panel = $("kb-panel");
  const openButton = $("kb-open");
  if (!panel || !openButton) return;

  const fileId = Number(panel.dataset.fileId);
  const seq = Number(panel.dataset.seq);
  const topic = panel.dataset.topic || ""; // the book's topic: a new entry goes in it
  const form = $("kb-form");
  const entryInput = $("kb-entry");
  const entryState = $("kb-entry-state");
  const text = $("kb-text");
  const ghost = $("kb-ghost");
  const status = $("kb-status");
  const saveButton = $("kb-save");
  const HEADERS = { "Content-Type": "application/json", "X-Book-Searchie": "1" };
  let entry = null; // the entry the title goes to, or null for a new one
  // The entry whose page is in the text box: { id, title, text } as loaded (or last saved),
  // or null when the box holds text for a new entry.
  let page = null;
  let pendingTags = []; // tags for a new entry, given to it once it's saved
  let headings = []; // the sub-headings of the entry's topic (or the book's), in order
  const changed = () => (page ? text.value !== page.text : text.value.trim() !== "");

  function say(message, kind) {
    status.textContent = message;
    status.className = "kb-status" + (kind ? " " + kind : "");
  }

  async function call(url, options) {
    let res;
    try {
      res = await fetch(url, options);
    } catch (e) {
      throw new Error("Couldn't reach Book-Searchie. Is it still running?");
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Something went wrong (${res.status}).`);
    return data;
  }
  const el = (tag, props) => Object.assign(document.createElement(tag), props);
  const fill = (list, values) => list.replaceChildren(...values.map((value) => el("option", { value })));
  const same = (a, b) => a.toLowerCase() === b.toLowerCase();

  async function loadHeadings() {
    try {
      headings = (await call(`/api/headings?${new URLSearchParams({ topic })}`)).headings.map((h) => h.name);
      showHelp();
    } catch (err) { /* suggestions only */ }
  }

  // Under the text: how sub-headings work, and where text with none goes. A topic with no
  // sub-headings yet needs one typed, so that's said instead.
  const help = $("kb-text-help");
  const kbd = (key) => el("kbd", { textContent: key });
  function showHelp() {
    const where = entry ? entry.topic : topic;
    if (page) {
      help.replaceChildren(`This is ${page.title}'s whole page: change anything, then Save. `, kbd("s"),
        " puts the text you've selected in the book where the cursor is, linked to this page. Start a line with ",
        kbd("#"), " for a sub-heading.");
    } else if (headings.length) {
      help.replaceChildren("Start a line with ", kbd("#"), " for a sub-heading: pick from the list, or type and ",
        kbd("Tab"), " to complete. Text before one goes under ", el("strong", { textContent: headings[0] }), ".");
    } else {
      help.replaceChildren(where ? `${where} has` : "Entries with no topic have",
        " no sub-headings yet. Start the text with a ", kbd("#"), " line for one, e.g. ",
        el("code", { textContent: "# Overview" }), ". It becomes the first on the list.");
    }
    help.classList.toggle("kb-help-empty", !headings.length);
  }

  // --- Remembering the panel from page to page -----------------------------------------
  // In this tab's session storage: whether it's open, the entry, the unsaved text and tags
  // for a new entry. The width is kept for good, in local storage. Storage can be blocked
  // (a private window), so everything still works without it.
  const STATE_KEY = "bs-kb-panel";
  const WIDTH_KEY = "bs-kb-width";
  function readStore(store, key) {
    try {
      return JSON.parse(store.getItem(key) || "null");
    } catch (e) {
      return null;
    }
  }
  function writeStore(store, key, value) {
    try {
      store.setItem(key, JSON.stringify(value));
      return true;
    } catch (e) {
      return false;
    }
  }
  let remembered = true; // whether the unsaved text will survive turning the page
  function remember() {
    remembered = writeStore(sessionStorage, STATE_KEY, {
      open: !panel.hidden,
      entry: entryInput.value,
      text: text.value,
      page,
      tags: pendingTags,
    });
  }

  // --- Opening and closing -----------------------------------------------------
  function open(restoring) {
    panel.hidden = false;
    document.body.classList.add("kb-open");
    openButton.setAttribute("aria-expanded", "true");
    if (lastSelection) useSelection();
    // Not when arriving on a new page, so n, p and s still work straight away; and not on
    // touch screens, where focusing would cover the panel with the keyboard.
    if (!restoring && matchMedia("(pointer: fine)").matches) {
      (entryInput.value ? text : entryInput).focus({ preventScroll: true });
    }
    loadSaved();
    entryInput.value.trim() ? useEntry() : loadHeadings();
    remember();
  }
  function close() {
    panel.hidden = true;
    document.body.classList.remove("kb-open");
    openButton.setAttribute("aria-expanded", "false");
    openButton.focus({ preventScroll: true });
    remember();
  }
  openButton.setAttribute("aria-controls", "kb-panel");
  openButton.setAttribute("aria-expanded", "false");
  openButton.addEventListener("click", () => (panel.hidden ? open() : close()));
  $("kb-close").addEventListener("click", close);

  // --- The divider: drag the panel's edge to change its width ---------------------------
  const DEFAULT_WIDTH = 420;
  const handle = $("kb-resize");
  function setWidth(px) {
    const width = Math.round(Math.max(300, Math.min(px, window.innerWidth * 0.7, 1100)));
    document.documentElement.style.setProperty("--kb-width", width + "px");
    handle.setAttribute("aria-valuenow", String(width));
    return width;
  }
  let width = setWidth(Number(readStore(localStorage, WIDTH_KEY)) || DEFAULT_WIDTH);
  const keepWidth = () => writeStore(localStorage, WIDTH_KEY, width);
  handle.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    handle.setPointerCapture(e.pointerId);
    document.body.classList.add("kb-resizing");
  });
  handle.addEventListener("pointermove", (e) => {
    if (handle.hasPointerCapture(e.pointerId)) width = setWidth(window.innerWidth - e.clientX);
  });
  const endDrag = (e) => {
    if (!handle.hasPointerCapture(e.pointerId)) return;
    handle.releasePointerCapture(e.pointerId);
    document.body.classList.remove("kb-resizing");
    keepWidth();
  };
  handle.addEventListener("pointerup", endDrag);
  handle.addEventListener("pointercancel", endDrag);
  handle.addEventListener("dblclick", () => {
    width = setWidth(DEFAULT_WIDTH);
    keepWidth();
  });
  handle.addEventListener("keydown", (e) => {
    const step = { ArrowLeft: 20, ArrowRight: -20 }[e.key];
    if (step) {
      e.preventDefault();
      width = setWidth(width + step);
      keepWidth();
    } else if (e.key === "Home") {
      e.preventDefault();
      width = setWidth(DEFAULT_WIDTH);
      keepWidth();
    }
  });
  window.addEventListener("resize", () => (width = setWidth(width)));

  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "Escape" && !panel.hidden) {
      e.preventDefault();
      close();
    } else if (e.key === "s" && !e.target.closest("input, select, textarea")) {
      // Opens the panel with the selected text, or adds the selected text to it.
      e.preventDefault();
      if (panel.hidden) open();
      else {
        if (lastSelection) useSelection(); // puts the cursor after it
        else (entryInput.value ? text : entryInput).focus();
      }
    }
  });

  // --- The selected text ---------------------------------------------------------
  // Remember the last text selected in the chapter (EPUB) or the page's text (PDF), as
  // clicking in the panel clears the selection. It's used once, so pressing s again
  // doesn't add it twice.
  let lastSelection = "";
  const selectable = document.querySelectorAll("#chapter, #kb-page-text");
  document.addEventListener("selectionchange", () => {
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount) return;
    const node = sel.getRangeAt(0).commonAncestorContainer;
    if (Array.from(selectable).some((box) => box.contains(node))) {
      lastSelection = sel.toString().replace(/[ \t]+/g, " ").replace(/\s*\n\s*/g, "\n").trim();
    }
  });
  // Where the cursor was in the text box when it was last left, so selected text goes there
  // after clicking in the book; at the end until the box has been used.
  let cursor = null;
  text.addEventListener("blur", () => (cursor = text.selectionStart));
  text.addEventListener("input", () => (cursor = text.selectionStart));

  async function useSelection() {
    if (!lastSelection) {
      say(selectable.length ? "Select some text in the book first." : "There's no text here to select; type instead.");
      return;
    }
    // A PDF's text has a line break at the end of every printed line: join them back up.
    const words = lastSelection.replace(/-\n(?=\p{Ll})/gu, "").replace(/\n(?!\n)/g, " ");
    lastSelection = "";
    let linked;
    try {
      // The first word becomes a link to this page.
      linked = (await call("/api/entries/link-text", {
        method: "POST", headers: HEADERS, body: JSON.stringify({ text: words, file_id: fileId, seq }),
      })).text;
    } catch (err) {
      say(err.message, "error");
      return;
    }
    // As a paragraph of its own where the cursor is: straight after a "# Tea" line it goes on
    // the next line; otherwise after a blank line.
    const at = cursor === null ? text.value.length : Math.min(cursor, text.value.length);
    const before = text.value.slice(0, at).replace(/\s+$/, "");
    const after = text.value.slice(at).replace(/^\s+/, "");
    const join = !before ? "" : /(^|\n)[ \t]*#[^\n]*$/.test(before) ? "\n" : "\n\n";
    text.value = before + join + linked + (after ? "\n\n" + after : "");
    cursor = (before + join + linked).length;
    text.focus();
    text.setSelectionRange(cursor, cursor);
    fit();
    say("");
    remember();
    headingText.refresh();
  }
  $("kb-use-selection").addEventListener("click", () => useSelection());

  // Copying text from the book remembers where it's from, so pasting it into KB text (here,
  // or Edit page on an entry's page) links its first word to this page, as s does.
  document.addEventListener("copy", () => {
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount) return;
    const node = sel.getRangeAt(0).commonAncestorContainer;
    if (Array.from(selectable).some((box) => box.contains(node))) KbBookCopy.remember(sel.toString(), fileId, seq);
  });
  KbBookCopy.onPaste(text, () => {
    cursor = text.selectionStart;
    fit();
    remember();
  });

  // The text box grows with the page, up to most of the panel's height.
  function fit() {
    text.style.height = "auto";
    text.style.height = Math.min(Math.max(text.scrollHeight + 4, 200), window.innerHeight * 0.6) + "px";
  }
  text.addEventListener("input", fit);

  // --- Sub-headings typed in the text (kb_text.js) ------------------------------------
  const headingText = KbHeadingText(text, ghost, $("kb-heading-menu"), () => headings);

  // --- The entry: existing or new, and its page ----------------------------------------
  // Typing a title says whether it's an existing entry; its page is loaded once the title is
  // finished with (Enter, or leaving the box), or when the panel opens with one.
  let lookupTimer, lookupSeq = 0;
  async function lookup() {
    const title = entryInput.value.trim();
    const mine = ++lookupSeq;
    if (!title) {
      entry = null;
      showEntry();
      loadHeadings();
      return entry;
    }
    try {
      const [found, titles] = await Promise.all([
        call(`/api/entries/lookup?${new URLSearchParams({ title, topic })}`),
        call(`/api/entries/titles?${new URLSearchParams({ q: title })}`),
      ]);
      if (mine !== lookupSeq) return undefined; // the title has changed since
      entry = found.entry;
      headings = found.headings;
      fill($("kb-entry-list"), titles.titles);
      showEntry();
      showHelp();
    } catch (err) {
      say(err.message, "error");
      return undefined;
    }
    return entry;
  }
  entryInput.addEventListener("input", () => {
    clearTimeout(lookupTimer);
    lookupTimer = setTimeout(lookup, 150);
  });
  entryInput.addEventListener("change", () => useEntry());

  async function loadPage(id) {
    const data = await call(`/api/entries/${id}`);
    page = { id: data.id, title: data.title, text: data.text };
    return page;
  }

  // Put the titled entry's page in the text box. Text typed or added before an entry was
  // picked goes at the end of it; unsaved changes to another entry's page are only dropped
  // if you say so.
  let using = Promise.resolve();
  function useEntry() {
    using = using.then(switchEntry, switchEntry);
    return using;
  }
  async function switchEntry() {
    const found = entryInput.value.trim() ? await lookup() : null;
    if (found === undefined) return; // couldn't look it up, or it's being typed
    const id = found ? found.id : null;
    if (page && page.id === id) return;
    if (page && changed() && !confirm(`Discard your changes to ${page.title}?`)) {
      entryInput.value = page.title;
      await lookup();
      return;
    }
    const pending = page ? "" : text.value.trim(); // text not yet in any entry
    if (found) {
      try {
        await loadPage(found.id);
      } catch (err) {
        say(err.message, "error");
        return;
      }
      text.value = page.text + (pending ? (page.text ? "\n\n" : "") + pending : "");
      cursor = pending ? text.value.length : null;
      say(pending ? `Your text is at the end of ${page.title}'s page: move it where it belongs, then Save.` : "");
    } else {
      page = null;
      text.value = pending;
      cursor = null;
    }
    fit();
    showHelp();
    remember();
    headingText.refresh();
  }

  function showEntry() {
    const title = entryInput.value.trim();
    if (!title) entryState.textContent = "";
    else if (entry && !same(entry.title, title)) entryState.textContent = `goes to ${entry.title}`;
    else entryState.textContent = entry ? "existing entry" : "new entry";
    // Say the topic when it isn't the book's, or for a new entry, which goes in the book's.
    const entryTopic = entry ? entry.topic : topic;
    if (title && entryTopic && (!entry || !same(entryTopic, topic))) entryState.textContent += ` in ${entryTopic}`;
    entryState.className = "kb-entry-state " + (entry || !title ? "dim" : "new");
    showTags();
  }

  const tagList = $("kb-tag-list");
  const tagInput = $("kb-tag-input");
  const tagAdd = $("kb-tag-add");
  function showTags() {
    const tags = entry ? entry.tags : pendingTags;
    const title = entry ? entry.title : entryInput.value.trim();
    $("kb-tags-label").textContent = title ? `Tags for ${title}:` : "Tags:";
    tagList.replaceChildren(
      ...tags.map((name) => {
        const chip = el("button", { type: "button", className: "kb-chip", textContent: name, title: `Remove ${name}` });
        chip.addEventListener("click", () => setTags(tags.filter((t) => t !== name)));
        return chip;
      })
    );
    if (!tags.length) tagList.append(el("span", { className: "dim", textContent: "none" }));
  }
  async function setTags(tags) {
    if (!entry) {
      pendingTags = tags;
      showTags();
      remember();
      return;
    }
    try {
      entry.tags = (await call(`/api/entries/${entry.id}/tags`, {
        method: "PUT", headers: HEADERS, body: JSON.stringify({ tags }),
      })).tags;
      showTags();
    } catch (err) {
      say(err.message, "error");
    }
  }
  tagAdd.addEventListener("click", () => {
    tagAdd.hidden = true;
    tagInput.hidden = false;
    tagInput.focus();
  });
  function closeTagInput() {
    tagInput.value = "";
    tagInput.hidden = true;
    tagAdd.hidden = false;
  }
  tagInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault(); // not a save
      const name = tagInput.value.trim();
      const tags = entry ? entry.tags : pendingTags;
      if (name && !tags.some((t) => same(t, name))) setTags([...tags, name]);
      tagInput.value = "";
    } else if (e.key === "Escape") {
      e.stopPropagation();
      closeTagInput();
    }
  });
  tagInput.addEventListener("blur", () => !tagInput.value.trim() && closeTagInput());
  tagInput.addEventListener("input", async () => {
    try {
      const found = await call(`/api/entries/tags?${new URLSearchParams({ q: tagInput.value })}`);
      fill($("kb-tag-options"), found.tags.map((t) => t.name));
    } catch (err) { /* suggestions only */ }
  });

  // --- Saving ------------------------------------------------------------------

  form.addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
      form.requestSubmit();
    } else if (e.target === entryInput) {
      // Enter moves on to the text rather than saving half-filled.
      e.preventDefault();
      text.focus();
    }
  });


  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const title = entryInput.value.trim();
    if (!title) {
      say("Type the entry this goes under, e.g. Nettle.", "error");
      entryInput.focus();
      return;
    }
    saveButton.disabled = true;
    try {
      await useEntry(); // the title may have been changed without leaving its box
      if (!text.value.trim() && !page) {
        say("There's no text to save. Select some in the book and press s, or type.", "error");
        text.focus();
        return;
      }
      if (!text.value.trim() && page.text.trim() && !confirm(`Clear the whole of ${page.title}'s page?`)) return;
      let saved;
      try {
        saved = await call("/api/entries/page", {
          method: "PUT", headers: HEADERS,
          // What it was loaded as: if it's been changed since, it isn't overwritten.
          body: JSON.stringify({ title: page ? page.title : title, text: text.value, topic,
                                 based_on: page ? page.text : null }),
        });
      } catch (err) {
        if (!/changed somewhere else/.test(err.message)) throw err;
        if (confirm(`${page.title} was changed somewhere else since you opened it here. Load it again? `
                    + "Your changes in this box will be lost.")) {
          await loadPage(page.id);
          text.value = page.text;
          fit();
          say("Loaded again.");
        } else {
          say("Not saved: it was changed somewhere else. Copy your changes, then load it again.", "error");
        }
        return;
      }
      if (saved.new_entry && pendingTags.length) {
        await call(`/api/entries/${saved.id}/tags`, {
          method: "PUT", headers: HEADERS, body: JSON.stringify({ tags: pendingTags }),
        });
      }
      page = { id: saved.id, title: saved.title, text: saved.text };
      text.value = saved.text; // as saved: sub-headings in their topic's order
      cursor = null;
      pendingTags = [];
      entryInput.value = saved.title;
      fit();
      say(`Saved ${saved.title}${saved.new_entry ? " (new entry)" : ""}.`, "ok");
      remember();
      // The text box lets go of the keyboard, so n goes straight to the next match and s
      // adds the next text.
      text.blur();
      await Promise.all([lookup(), loadSaved()]);
      showHelp();
    } catch (err) {
      say(err.message, "error");
    } finally {
      saveButton.disabled = false;
    }
  });

  // Unsaved text goes with you to the next page. Only warn when it can't: when the browser
  // won't store it.
  for (const box of [entryInput, text]) box.addEventListener("input", remember);
  window.addEventListener("pagehide", remember);
  window.addEventListener("beforeunload", (e) => {
    remember();
    if (changed() && !remembered) e.preventDefault();
  });

  // --- Text already saved from this page ---------------------------------------------
  const existing = $("kb-existing");
  const existingList = $("kb-existing-list");

  async function loadSaved() {
    let saved;
    try {
      saved = (await call(`/api/saved?${new URLSearchParams({ file_id: fileId, seq })}`)).saved;
    } catch (err) {
      say(err.message, "error");
      return;
    }
    existing.hidden = !saved.length;
    $("kb-existing-count").textContent = `(${saved.length})`;
    existingList.replaceChildren(...saved.map(savedItem));
  }

  // Text saved from this page, with a link to it on its entry's page, where it's edited.
  function savedItem(item) {
    const li = el("li");
    const where = el("a", { className: "kb-piece-where", href: item.url, textContent: `${item.entry_title} › ${item.heading}` });
    where.title = "Open the entry, to change or delete this text";
    li.append(where);
    const words = item.text.replace(/\s+/g, " ");
    li.append(el("div", { className: "kb-piece-text", textContent: words.length > 140 ? words.slice(0, 140) + "…" : words }));
    return li;
  }

  // Carry on where the last page left off: with unsaved changes as they were, or else the
  // entry's page as it is now (it may have been changed on another page).
  const carried = readStore(sessionStorage, STATE_KEY);
  if (carried) {
    entryInput.value = carried.entry || "";
    text.value = carried.text || "";
    page = carried.page && typeof carried.page.id === "number" ? carried.page : null;
    pendingTags = Array.isArray(carried.tags) ? carried.tags : [];
    if (page && !changed()) page = { ...page, text: null }; // load it again
  }
  showEntry();
  async function restore() {
    if (page && page.text === null) {
      try {
        await loadPage(page.id);
        text.value = page.text;
      } catch (err) {
        page = null; // deleted since: start again from the title
        text.value = "";
      }
    }
    fit();
    // open() loads the entry's page (or the book's topic's sub-headings) itself.
    if (carried && carried.open) open(true);
    else if (entryInput.value.trim()) useEntry();
    else loadHeadings();
  }
  restore();
})();
