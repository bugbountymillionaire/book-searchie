// The KB page: filter the titles on the left, and edit the open entry: its whole page as one
// text (Edit page), its title, other names, tags and topic. After a change, the two columns
// are fetched again from the server (?part=entry / ?part=list) and swapped in.
(function () {
  const $ = (id) => document.getElementById(id);
  const HEADERS = { "Content-Type": "application/json", "X-Book-Searchie": "1" };
  const el = (tag, props) => Object.assign(document.createElement(tag), props);
  let headings = []; // the open entry's topic's sub-headings, for typing them after #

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
  const send = (method, url, body) =>
    call(url, { method, headers: HEADERS, body: body === undefined ? undefined : JSON.stringify(body) });

  const entryTopic = () => ($("kb-entry").dataset.topic || "");
  async function loadHeadings() {
    if (!$("kb-entry").dataset.entryId) return;
    try {
      headings = (await call(`/api/headings?${new URLSearchParams({ topic: entryTopic() })}`)).headings.map((h) => h.name);
    } catch (err) { /* suggestions only */ }
  }

  // --- The left column ---------------------------------------------------------------
  function wireList() {
    const filter = $("kb-filter");
    const items = Array.from(document.querySelectorAll(".kb-title-item[data-names]"));
    if (filter && items.length) {
      // Typing filters the titles (and other names) straight away; Enter searches the text too.
      filter.addEventListener("input", () => {
        const q = filter.value.trim().toLowerCase();
        let shown = 0;
        for (const li of items) {
          // From the start of any word: "ne" finds Nettle but not Honey bee.
          const show = !q || li.dataset.names.split("\n").some((n) => n.startsWith(q) || n.includes(" " + q));
          li.hidden = !show;
          shown += show;
        }
        $("kb-filter-none").hidden = shown > 0;
      });
    }
    document.querySelectorAll(".kb-expand").forEach((button) =>
      button.addEventListener("click", () => {
        const open = button.getAttribute("aria-expanded") !== "true";
        button.setAttribute("aria-expanded", String(open));
        $(button.getAttribute("aria-controls")).hidden = !open;
      })
    );
    const newButton = $("kb-new-entry");
    if (newButton) newButton.addEventListener("click", newEntry);
    // On a phone the list sits above the entry, folded away once an entry is open.
    const side = $("kb-side");
    if (side && matchMedia("(max-width: 799px)").matches && $("kb-entry").dataset.entryId) side.open = false;
  }

  // New entry: a title and a topic (the open entry's to start with), whose sub-headings it uses.
  const newDialog = $("kb-new-dialog");
  const newForm = $("kb-new-form");
  const newStatus = newForm.querySelector(".kb-status");
  function newEntry() {
    newForm.reset();
    newStatus.textContent = "";
    newForm.elements.topic.value = $("kb-entry").dataset.entryId ? entryTopic() : "";
    newDialog.showModal();
    newForm.elements.title.focus();
  }
  newForm.querySelector("[data-close]").addEventListener("click", () => newDialog.close());
  newForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const title = newForm.elements.title.value.trim();
    const topic = newForm.elements.topic.value.trim();
    if (!title) return;
    const button = newForm.querySelector("button[type=submit]");
    button.disabled = true;
    try {
      const found = (await call(`/api/entries/lookup?${new URLSearchParams({ title })}`)).entry;
      // It already exists: go to it.
      const entry = found || await send("POST", "/api/entries", { title, tags: [], topic });
      location.href = `/kb/entry/${entry.id}`;
    } catch (err) {
      newStatus.textContent = err.message;
      newStatus.className = "kb-status error";
      button.disabled = false;
    }
  });

  // --- Refreshing after a change -----------------------------------------------------
  function partUrl(part) {
    const params = new URLSearchParams(location.search);
    params.set("part", part);
    return `${location.pathname}?${params}`;
  }
  async function refresh() {
    const [main, list] = await Promise.all(
      ["entry", "list"].map(async (part) => {
        const res = await fetch(partUrl(part));
        if (!res.ok) throw new Error(`Couldn't load the page again (${res.status}).`);
        return res.text();
      })
    );
    const y = window.scrollY;
    $("kb-main").innerHTML = main;
    const side = $("kb-side");
    const wasOpen = side.open;
    side.outerHTML = list;
    $("kb-side").open = wasOpen;
    wireList();
    markSearchWords();
    showSuggestions();
    loadHeadings(); // the topic may have changed
    window.scrollTo(0, y);
  }
  async function change(action) {
    try {
      await action();
      await refresh();
    } catch (err) {
      alert(err.message);
    }
  }

  // --- Editing the page -------------------------------------------------------------
  // Edit page swaps the page for one text box holding all of it, with # lines for the
  // sub-headings; Save replaces the page with it.
  const editorBox = () => document.querySelector("#kb-main .kb-page-editor textarea");
  const unsaved = () => { const box = editorBox(); return box && box.value !== box.defaultValue; };

  function closeEditor() {
    const form = document.querySelector("#kb-main .kb-page-editor");
    if (!form) return true;
    if (unsaved() && !confirm("Discard your changes to this page?")) return false;
    form.remove();
    $("kb-page").hidden = false;
    $("kb-entry").classList.remove("editing");
    return true;
  }

  function fit(box) {
    // Grow with the text, so the whole page can be read while editing.
    box.style.height = "auto";
    box.style.height = Math.max(box.scrollHeight + 4, 240) + "px";
  }

  function editPage() {
    const page = $("kb-page");
    if (!page || document.querySelector("#kb-main .kb-page-editor")) return;
    const form = $("kb-page-editor").content.firstElementChild.cloneNode(true);
    const box = form.querySelector("textarea");
    box.defaultValue = box.value; // what's saved, to tell whether anything has changed
    const status = form.querySelector(".kb-status");
    const helper = KbHeadingText(box, form.querySelector(".kb-ghost"), form.querySelector(".kb-heading-menu"), () => headings);
    // Start at the sub-heading in view, or at the end for an empty page.
    const target = location.hash && document.getElementById(decodeURIComponent(location.hash.slice(1)));
    let at = box.value.length;
    if (target && target.dataset.heading) {
      const m = new RegExp(`^#+[ \\t]*${target.dataset.heading.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}[ \\t]*$`, "im").exec(box.value);
      if (m) at = m.index + m[0].length + 1;
    }
    if (!box.value.trim() && !headings.length) {
      const topic = entryTopic();
      status.textContent = `${topic ? topic + " has" : "Entries with no topic have"} no sub-headings yet. Start with a # line for one, e.g. # Overview.`;
    }

    form.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        form.requestSubmit();
      } else if (e.key === "Escape" && !e.defaultPrevented) {
        e.preventDefault();
        closeEditor();
      }
    });
    box.addEventListener("input", () => fit(box));
    KbBookCopy.onPaste(box, () => fit(box)); // text copied from a book links to its page
    form.querySelector("[data-act=cancel]").addEventListener("click", () => closeEditor());
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const button = form.querySelector("button[type=submit]");
      button.disabled = true;
      try {
        // What it was loaded as: if it's been changed since (in Save to KB, say), it isn't overwritten.
        await send("PUT", `/api/entries/${$("kb-entry").dataset.entryId}/text`,
                   { text: box.value, based_on: box.defaultValue });
        box.defaultValue = box.value; // saved: nothing to lose
        await refresh();
      } catch (err) {
        status.textContent = err.message;
        status.className = "kb-status error";
        button.disabled = false;
      }
    });

    page.hidden = true;
    page.after(form);
    $("kb-entry").classList.add("editing");
    fit(box);
    box.focus({ preventScroll: true });
    box.setSelectionRange(Math.min(at, box.value.length), Math.min(at, box.value.length));
    form.scrollIntoView({ block: "nearest" });
    helper.refresh();
  }

  window.addEventListener("beforeunload", (e) => {
    if (unsaved()) e.preventDefault();
  });
  document.addEventListener("keydown", (e) => {
    // e edits the page, as long as you're not typing somewhere.
    if (e.key !== "e" || e.ctrlKey || e.metaKey || e.altKey || e.target.closest("input, textarea, select, [contenteditable]")) return;
    if (!$("kb-page") || document.querySelector("dialog[open]")) return;
    e.preventDefault();
    editPage();
  });

  // --- Actions on the open entry ---------------------------------------------------------
  document.addEventListener("click", (e) => {
    const button = e.target.closest("#kb-main [data-act]");
    if (!button || button.closest(".kb-editor")) return;
    const entry = $("kb-entry");
    const entryId = entry.dataset.entryId;
    const title = entry.dataset.title;
    const act = button.dataset.act;

    if (act === "edit-page") {
      editPage();
    } else if (act === "rename") {
      const name = (prompt("Rename this entry. Using another entry's title (or other name) merges the two.", title) || "").trim();
      if (!name || name === title) return;
      send("POST", `/api/entries/${entryId}/rename`, { title: name })
        .then((res) => {
          const params = new URLSearchParams(location.search);
          location.href = `/kb/entry/${res.id}${params.toString() ? "?" + params : ""}`;
        })
        .catch((err) => alert(err.message));
    } else if (act === "change-topic") {
      changeTopic(button.closest(".kb-topic-line"), entryId);
    } else if (act === "delete-entry") {
      if (!confirm(`Delete ${title} and all its text from your KB? This can't be undone.`)) return;
      send("DELETE", `/api/entries/${entryId}`)
        .then(() => (location.href = "/kb"))
        .catch((err) => alert(err.message));
    } else if (act === "add-alias") {
      const alias = (prompt(`Another name for ${title}, e.g. its Latin name. Typing it when saving goes to ${title}.`) || "").trim();
      if (alias) change(() => send("POST", `/api/entries/${entryId}/aliases`, { alias }));
    } else if (act === "remove-alias") {
      change(() => send("DELETE", `/api/entries/aliases?${new URLSearchParams({ alias: button.dataset.alias })}`));
    } else if (act === "suggest-tags") {
      // Ask the local AI model; its tags are only offered, as buttons to add one at a time.
      const box = $("kb-suggested");
      button.disabled = true;
      box.hidden = false;
      box.textContent = "Asking your AI model…";
      send("POST", `/api/entries/${entryId}/suggest-tags`)
        .then(({ suggestions }) => {
          suggested = { entryId, suggestions };
          showSuggestions();
          if (!suggestions.length) box.textContent = "No suggestions for this entry.";
        })
        .catch((err) => (box.textContent = err.message))
        .finally(() => (button.disabled = false));
    } else if (act === "add-tag" || act === "remove-tag" || act === "add-suggested") {
      const tags = Array.from(entry.querySelectorAll("[data-act=remove-tag]")).map((b) => b.dataset.tag);
      if (act === "add-suggested") {
        tags.push(button.dataset.tag);
      } else if (act === "add-tag") {
        const tag = (prompt(`Tag ${title} with, e.g. Headache:`) || "").trim();
        if (!tag) return;
        tags.push(tag);
      } else {
        tags.splice(tags.indexOf(button.dataset.tag), 1);
      }
      change(() => send("PUT", `/api/entries/${entryId}/tags`, { tags }));
    }
  });

  // Change the open entry's topic: a box in place of the topic line, offering the topics there are.
  function changeTopic(line, entryId) {
    const form = el("form", { className: "kb-topic-form" });
    const input = el("input", { value: entryTopic(), maxLength: 200, placeholder: "No topic", autocomplete: "off" });
    input.setAttribute("list", "kb-topic-list");
    input.setAttribute("aria-label", "Topic");
    const status = el("span", { className: "kb-status" });
    status.setAttribute("role", "status");
    const cancel = el("button", { type: "button", className: "small", textContent: "Cancel" });
    const close = () => { form.remove(); line.hidden = false; };
    form.append(el("span", { className: "dim", textContent: "Topic" }), input,
      el("button", { type: "submit", className: "small", textContent: "Save" }), cancel, status);
    cancel.addEventListener("click", close);
    input.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (input.value.trim() === entryTopic()) return close();
      try {
        await send("PUT", `/api/entries/${entryId}/topic`, { topic: input.value });
        await refresh();
      } catch (err) {
        status.textContent = err.message;
        status.className = "kb-status error";
      }
    });
    line.hidden = true;
    line.after(form);
    input.focus();
    input.select();
  }

  // AI tag suggestions for the open entry, kept while you add them one at a time.
  let suggested = null;
  function showSuggestions() {
    const box = $("kb-suggested");
    const entry = $("kb-entry");
    if (!box || !suggested || entry.dataset.entryId !== suggested.entryId) return;
    const have = new Set(Array.from(entry.querySelectorAll("[data-act=remove-tag]")).map((b) => b.dataset.tag.toLowerCase()));
    const left = suggested.suggestions.filter((s) => !have.has(s.name.toLowerCase()));
    box.textContent = "";
    box.hidden = false;
    if (!left.length) return;
    box.append(el("span", { className: "dim", textContent: "Suggested: " }));
    for (const s of left) {
      const chip = el("button", {
        type: "button", className: "chip small" + (s.existing ? "" : " new"), textContent: `+ ${s.name}`,
        title: s.existing ? "A tag you already use" : "A new tag",
      });
      chip.dataset.act = "add-suggested";
      chip.dataset.tag = s.name;
      box.append(chip);
    }
  }

  // --- Going to a sub-heading, and the searched-for words -------------------------------
  function openTarget() {
    const target = location.hash && document.getElementById(decodeURIComponent(location.hash.slice(1)));
    if (target) target.scrollIntoView({ block: "start" });
  }
  window.addEventListener("hashchange", openTarget);

  // Mark the words searched for in the entry, as the search does: whole words, or the
  // start of a word for word*.
  function markSearchWords() {
    const entry = $("kb-entry");
    const q = entry && entry.dataset.q;
    if (!q) return;
    const words = (q.replace(/\b(AND|OR|NOT|NEAR)\b/g, " ").match(/[\p{L}\p{N}][\p{L}\p{N}'’-]*\*?/gu) || [])
      .map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, (c) => (c === "*" ? "*" : "\\" + c)))
      .map((w) => (w.endsWith("*") ? w.slice(0, -1) : w + "(?![\\p{L}\\p{N}])"));
    if (!words.length) return;
    const pattern = new RegExp(`(?<![\\p{L}\\p{N}])(?:${words.join("|")})`, "giu");
    const walker = document.createTreeWalker(entry, NodeFilter.SHOW_TEXT, {
      acceptNode: (n) => (n.parentElement.closest("button, template, textarea, .kb-editor, mark") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    for (const node of nodes) {
      const text = node.data;
      pattern.lastIndex = 0;
      if (!pattern.test(text)) continue;
      pattern.lastIndex = 0;
      const out = document.createDocumentFragment();
      let at = 0;
      for (const m of text.matchAll(pattern)) {
        out.append(text.slice(at, m.index), el("mark", { textContent: m[0] }));
        at = m.index + m[0].length;
      }
      out.append(text.slice(at));
      node.replaceWith(out);
    }
  }

  wireList();
  markSearchWords();
  openTarget();
  loadHeadings();
})();
