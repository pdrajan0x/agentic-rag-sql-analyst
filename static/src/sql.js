import { createHighlighterCore } from "shiki/core";
import { createJavaScriptRegexEngine } from "shiki/engine/javascript";
import sql from "shiki/langs/sql.mjs";
import theme from "shiki/themes/dark-plus.mjs";

let highlighter;

function colorize(target, source) {
  const { tokens } = highlighter.codeToTokens(source, { lang: "sql", theme: "dark-plus" });
  const content = document.createDocumentFragment();
  for (const line of tokens) {
    for (const token of line) {
      const span = document.createElement("span");
      span.style.color = token.color;
      span.textContent = token.content;
      content.append(span);
    }
    content.append("\n");
  }
  target.replaceChildren(content);
}

function highlight() {
  if (!highlighter) return;
  for (const code of document.querySelectorAll("[data-sql]:not([data-colored])")) {
    colorize(code, code.textContent);
    code.dataset.colored = "true";
  }
  const input = document.querySelector(".sql-form [name=query]");
  if (!input || input.closest(".code-editor")) return;
  const editor = document.createElement("div");
  editor.className = "code-editor";
  const preview = document.createElement("pre");
  preview.setAttribute("aria-hidden", "true");
  const lines = document.createElement("pre");
  lines.className = "line-numbers";
  lines.setAttribute("aria-hidden", "true");
  input.before(editor);
  editor.append(preview, lines, input);
  input.wrap = "off";
  input.rows = Math.min(15, Math.max(7, input.value.split("\n").length));
  function syncScroll() {
    lines.scrollTop = preview.scrollTop = input.scrollTop;
    preview.scrollLeft = input.scrollLeft;
  }
  function paint() {
    colorize(preview, input.value);
    lines.textContent = input.value.split("\n").map((_, i) => i + 1).join("\n");
    syncScroll();
  }
  input.addEventListener("input", paint);
  input.addEventListener("scroll", syncScroll);
  paint();
}

function setupTabs(bar) {
  const panel = () => document.getElementById("sql-query-panel");
  const template = panel().cloneNode(true);
  const examples = JSON.parse(document.getElementById("query-examples").textContent);
  const key = "sql-drafts-" + bar.dataset.workspace;
  const picker = document.querySelector(".example-picker");
  const list = bar.querySelector(".drafts");
  let tabs = examples.slice(0, 5).map(example => ({ ...example }));
  let active = 0;
  let sequence = 0;
  try {
    const drafts = JSON.parse(sessionStorage.getItem(key));
    if (drafts?.tabs?.length && drafts.tabs[drafts.active]) {
      tabs = drafts.tabs;
      if (!drafts.version) {
        tabs.push(...examples.slice(0, 5).filter(ex => !tabs.some(tab => tab.title === ex.title)));
      }
      active = drafts.active;
      sequence = drafts.sequence;
    }
  } catch { /* Storage is optional. */ }

  function save() {
    const form = panel()?.querySelector("form");
    if (!form) return;
    tabs[active].query = form.elements.query.value;
    tabs[active].params = form.elements.parameters.value;
    try {
      const drafts = tabs.map(({ title, query, params }) => ({ title, query, params }));
      sessionStorage.setItem(key, JSON.stringify({ version: 2, active, tabs: drafts, sequence }));
    } catch { /* Drafts still work for the lifetime of this page. */ }
  }

  function closeTab(index) {
    if (tabs.length === 1) return;
    save();
    tabs[active].panel = panel();
    tabs.splice(index, 1);
    active = Math.min(index < active ? active - 1 : active, tabs.length - 1);
    show();
    selected().focus();
  }

  const selected = () => list.querySelector("[aria-selected=true]");

  function rename() {
    const button = selected();
    const input = document.createElement("input");
    const tab = tabs[active];
    input.setAttribute("aria-label", "Query name");
    input.value = tab.title;
    input.maxLength = 36;
    button.replaceWith(input);
    input.select();
    input.onkeydown = event => {
      if (event.key !== "Enter" && event.key !== "Escape") return;
      event.preventDefault();
      if (event.key === "Escape") input.value = tab.title;
      input.blur();
      button.focus();
    };
    input.onblur = () => {
      tab.title = input.value.trim() || tab.title;
      button.textContent = tab.title;
      input.replaceWith(button);
      button.nextElementSibling?.setAttribute("aria-label", "Close " + tab.title);
      save();
    };
  }

  function renderTabs() {
    // Keep the buttons mounted during selection so double-click can rename.
    if (list.children.length !== tabs.length) {
      list.replaceChildren();
      tabs.forEach((tab, index) => {
        const group = document.createElement("span");
        group.setAttribute("role", "presentation");
        const select = document.createElement("button");
        select.type = "button";
        select.id = "draft-" + index;
        select.setAttribute("role", "tab");
        select.title = "Double-click to rename";
        select.textContent = tab.title;
        select.onclick = () => { if (index !== active) open(index); };
        select.ondblclick = rename;
        select.onkeydown = event => {
          const to = { ArrowLeft: (index + tabs.length - 1) % tabs.length,
            ArrowRight: (index + 1) % tabs.length, Home: 0, End: tabs.length - 1 };
          if (event.key === "F2") return rename();
          if (event.key === "Delete") return closeTab(index);
          if (!Object.hasOwn(to, event.key)) return;
          event.preventDefault();
          open(to[event.key]);
          selected().focus();
        };
        group.append(select);
        if (tabs.length > 1) {
          const close = document.createElement("button");
          close.type = "button";
          close.setAttribute("aria-label", "Close " + tab.title);
          close.textContent = "×";
          close.onclick = () => closeTab(index);
          group.append(close);
        }
        list.append(group);
      });
    }
    [...list.children].forEach((group, index) => {
      const button = group.firstChild;
      button.setAttribute("aria-selected", index === active);
      button.tabIndex = index === active ? 0 : -1;
      if (button.nextSibling) button.nextSibling.tabIndex = button.tabIndex;
      if (index === active) button.setAttribute("aria-controls", "sql-query-panel");
      else button.removeAttribute("aria-controls");
    });
    panel().setAttribute("role", "tabpanel");
    panel().setAttribute("aria-labelledby", selected().id);
    revealActiveTab();
  }

  function revealActiveTab() {
    const group = selected()?.parentElement;
    if (!group) return;
    const bounds = group.getBoundingClientRect();
    const viewport = list.getBoundingClientRect();
    if (bounds.left < viewport.left) list.scrollLeft += bounds.left - viewport.left;
    else if (bounds.right > viewport.right) list.scrollLeft += bounds.right - viewport.right;
  }

  function open(index) {
    save();
    tabs[active].panel = panel();
    active = index;
    show();
  }

  function show() {
    const tab = tabs[active];
    const next = tab.panel || template.cloneNode(true);
    if (!tab.panel) {
      next.querySelector("[name=query]").value = tab.query;
      next.querySelector("[name=parameters]").value = tab.params;
      next.querySelector(".parameters").open = Boolean(tab.params);
    }
    if (panel() !== next) panel().replaceWith(next);
    window.htmx.process(next);
    document.getElementById("sql-request-error").hidden = true;
    renderTabs();
    highlight();
    save();
  }

  bar.querySelector("[data-new]").onclick = () => {
    tabs.push({ title: "Query " + (++sequence), query: "", params: "" });
    open(tabs.length - 1);
    panel().querySelector("[name=query]").focus();
  };
  bar.querySelector("[data-rename]").onclick = rename;
  picker.hidden = false;
  picker.querySelector("select").onchange = event => {
    const example = examples[event.target.value];
    if (!example) return;
    tabs.push({ ...example });
    event.target.value = "";
    open(tabs.length - 1);
  };
  document.addEventListener("input", event => {
    if (!event.target.closest(".sql-form")) return;
    save();
    panel().querySelector("[data-query-output]")?.setAttribute("hidden", "");
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && event.target.closest(".sql-form")) {
      event.preventDefault();
      event.target.form.requestSubmit();
    }
  });
  document.addEventListener("htmx:beforeRequest", event => {
    if (event.detail.target.id === "sql-query-panel") bar.disabled = picker.querySelector("select").disabled = true;
  });
  document.addEventListener("htmx:afterRequest", () => { bar.disabled = picker.querySelector("select").disabled = false; });
  document.addEventListener("htmx:afterSwap", () => {
    if (!panel()?.querySelector(".sql-form")) bar.hidden = picker.hidden = true;
    else renderTabs();
  });
  bar.hidden = false;
  show();
  new ResizeObserver(revealActiveTab).observe(list);
}

const bar = document.getElementById("query-tabs");
if (bar && window.htmx && document.querySelector(".sql-form")) setupTabs(bar);
createHighlighterCore({ themes: [theme], langs: [sql], engine: createJavaScriptRegexEngine() })
  .then(instance => {
    highlighter = instance;
    highlight();
    document.addEventListener("htmx:afterSwap", highlight);
  });
