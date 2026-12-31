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
  input.before(editor);
  editor.append(preview, input);
  input.wrap = "off";
  function syncScroll() {
    preview.scrollTop = input.scrollTop;
    preview.scrollLeft = input.scrollLeft;
  }
  function paint() {
    colorize(preview, input.value);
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
  let tabs = [{ title: "City volume", query: template.querySelector("[name=query]").value, params: "" }];
  let active = 0;
  let sequence = 1;
  try {
    const drafts = JSON.parse(sessionStorage.getItem(key));
    if (drafts?.tabs?.length && drafts.tabs[drafts.active]) {
      tabs = drafts.tabs;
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
      sessionStorage.setItem(key, JSON.stringify({ active, tabs: drafts, sequence }));
    } catch { /* Drafts still work for the lifetime of this page. */ }
  }

  function renderTabs() {
    const list = bar.querySelector(".drafts");
    list.replaceChildren();
    tabs.forEach((tab, index) => {
      const group = document.createElement("span");
      const select = document.createElement("button");
      select.type = "button";
      select.textContent = tab.title;
      select.setAttribute("aria-pressed", index === active);
      select.onclick = () => {
        if (index !== active) open(index);
      };
      group.append(select);
      if (tabs.length > 1) {
        const close = document.createElement("button");
        close.type = "button";
        close.setAttribute("aria-label", "Close " + tab.title);
        close.textContent = "×";
        close.onclick = () => {
          save();
          tabs[active].panel = panel();
          tabs.splice(index, 1);
          active = Math.min(index < active ? active - 1 : active, tabs.length - 1);
          show();
        };
        group.append(close);
      }
      list.append(group);
    });
    list.querySelector("[aria-pressed=true]").scrollIntoView({ block: "nearest", inline: "nearest" });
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
  bar.querySelector("select").onchange = event => {
    const example = examples[event.target.value];
    if (!example) return;
    tabs.push({ ...example });
    event.target.value = "";
    open(tabs.length - 1);
  };
  document.addEventListener("input", save);
  document.addEventListener("keydown", event => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && event.target.closest(".sql-form")) {
      event.preventDefault();
      event.target.form.requestSubmit();
    }
  });
  document.addEventListener("htmx:beforeRequest", event => {
    if (event.detail.target.id === "sql-query-panel") bar.disabled = true;
  });
  document.addEventListener("htmx:afterRequest", () => { bar.disabled = false; });
  document.addEventListener("htmx:afterSwap", () => {
    if (!panel()?.querySelector(".sql-form")) bar.hidden = true;
  });
  bar.hidden = false;
  show();
}

const bar = document.getElementById("query-tabs");
if (bar && window.htmx && document.querySelector(".sql-form")) setupTabs(bar);
createHighlighterCore({ themes: [theme], langs: [sql], engine: createJavaScriptRegexEngine() })
  .then(instance => {
    highlighter = instance;
    highlight();
    document.addEventListener("htmx:afterSwap", highlight);
  });
