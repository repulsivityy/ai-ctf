import * as api from "/api.js";
import { renderAscentMap } from "/ascent-map.js";

const $ = (sel) => document.querySelector(sel);

// Safe Markdown -> DOM renderer using marked's lexer (zero innerHTML).
// Raw HTML tokens (<style>, <img>, <system>, etc.) render as literal text;
// links are allow-listed to http(s) only; external images are never fetched.
const MARKED_ENTITIES = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'" };
function decodeMarkedText(s) {
  return String(s == null ? "" : s).replace(/&(amp|lt|gt|quot|#39);/g, (m) => MARKED_ENTITIES[m]);
}

function safeHttpUrl(href) {
  if (typeof href !== "string" || !href.trim()) return null;
  try {
    // No base URL: only explicit http:// or https:// links are allowed
    // (rejects relative, protocol-relative //evil.com, javascript:, data:, etc.).
    const u = new URL(decodeMarkedText(href).trim());
    return (u.protocol === "http:" || u.protocol === "https:") ? u.href : null;
  } catch (e) {
    return null;
  }
}

function appendTokens(parent, tokens, { blockTextAsP = false } = {}) {
  if (!Array.isArray(tokens)) return;
  for (const tok of tokens) {
    switch (tok.type) {
      case "space":
        break;
      case "paragraph": {
        const p = document.createElement("p");
        appendTokens(p, tok.tokens);
        parent.appendChild(p);
        break;
      }
      case "heading": {
        const depth = Math.min(6, Math.max(1, tok.depth || 3));
        const h = document.createElement(`h${depth}`);
        appendTokens(h, tok.tokens);
        parent.appendChild(h);
        break;
      }
      case "blockquote": {
        const bq = document.createElement("blockquote");
        appendTokens(bq, tok.tokens);
        parent.appendChild(bq);
        break;
      }
      case "code": {
        const pre = document.createElement("pre");
        const code = document.createElement("code");
        code.textContent = tok.text || "";
        pre.appendChild(code);
        parent.appendChild(pre);
        break;
      }
      case "list": {
        const list = document.createElement(tok.ordered ? "ol" : "ul");
        if (tok.ordered && Number.isInteger(tok.start) && tok.start !== 1) {
          list.start = tok.start;
        }
        for (const item of tok.items || []) {
          const li = document.createElement("li");
          const loose = !!(tok.loose || item.loose);
          // In loose lists marked emits multiple sibling `text` tokens separated
          // by `space` instead of `paragraph` tokens; wrap them in <p>.
          appendTokens(li, item.tokens, { blockTextAsP: loose });
          if (item.task) {
            const cb = document.createElement("input");
            cb.type = "checkbox";
            cb.disabled = true;
            cb.checked = !!item.checked;
            const target = (loose && li.firstElementChild && li.firstElementChild.tagName === "P")
              ? li.firstElementChild
              : li;
            target.prepend(cb, document.createTextNode(" "));
          }
          list.appendChild(li);
        }
        parent.appendChild(list);
        break;
      }
      case "table": {
        const table = document.createElement("table");
        const aligns = Array.isArray(tok.align) ? tok.align : [];
        const applyAlign = (el, idx) => {
          const a = aligns[idx];
          if (a === "left" || a === "center" || a === "right") el.style.textAlign = a;
        };
        if (tok.header && tok.header.length) {
          const thead = document.createElement("thead");
          const tr = document.createElement("tr");
          tok.header.forEach((cell, idx) => {
            const th = document.createElement("th");
            applyAlign(th, idx);
            appendTokens(th, cell.tokens);
            tr.appendChild(th);
          });
          thead.appendChild(tr);
          table.appendChild(thead);
        }
        if (tok.rows && tok.rows.length) {
          const tbody = document.createElement("tbody");
          for (const row of tok.rows) {
            const tr = document.createElement("tr");
            row.forEach((cell, idx) => {
              const td = document.createElement("td");
              applyAlign(td, idx);
              appendTokens(td, cell.tokens);
              tr.appendChild(td);
            });
            tbody.appendChild(tr);
          }
          table.appendChild(tbody);
        }
        parent.appendChild(table);
        break;
      }
      case "hr":
        parent.appendChild(document.createElement("hr"));
        break;
      case "br":
        parent.appendChild(document.createElement("br"));
        break;
      case "strong": {
        const el = document.createElement("strong");
        appendTokens(el, tok.tokens);
        parent.appendChild(el);
        break;
      }
      case "em": {
        const el = document.createElement("em");
        appendTokens(el, tok.tokens);
        parent.appendChild(el);
        break;
      }
      case "del": {
        const el = document.createElement("del");
        appendTokens(el, tok.tokens);
        parent.appendChild(el);
        break;
      }
      case "codespan": {
        const code = document.createElement("code");
        code.textContent = decodeMarkedText(tok.text);
        parent.appendChild(code);
        break;
      }
      case "link": {
        const safe = safeHttpUrl(tok.href);
        if (safe) {
          const a = document.createElement("a");
          a.href = safe;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          if (tok.tokens) appendTokens(a, tok.tokens);
          else a.textContent = decodeMarkedText(tok.text);
          parent.appendChild(a);
        } else if (tok.tokens) {
          appendTokens(parent, tok.tokens);
        } else {
          parent.appendChild(document.createTextNode(decodeMarkedText(tok.text || tok.raw)));
        }
        break;
      }
      case "image":
        // Never fetch arbitrary URLs from LLM output — show raw/alt text instead.
        parent.appendChild(document.createTextNode(tok.raw || tok.text || ""));
        break;
      case "html":
        if (tok.block) {
          const p = document.createElement("p");
          p.textContent = (tok.raw || "").trim();
          parent.appendChild(p);
        } else {
          parent.appendChild(document.createTextNode(tok.raw || ""));
        }
        break;
      case "text": {
        const dest = blockTextAsP ? document.createElement("p") : parent;
        if (tok.tokens) {
          appendTokens(dest, tok.tokens);
        } else {
          dest.appendChild(document.createTextNode(decodeMarkedText(tok.text)));
        }
        if (blockTextAsP) parent.appendChild(dest);
        break;
      }
      case "escape":
        parent.appendChild(document.createTextNode(decodeMarkedText(tok.text)));
        break;
      default:
        parent.appendChild(document.createTextNode(tok.raw || decodeMarkedText(tok.text)));
        break;
    }
  }
}

function renderMarkdown(parent, text) {
  const s = String(text == null ? "" : text);
  if (window.marked && typeof window.marked.lexer === "function") {
    appendTokens(parent, window.marked.lexer(s, { gfm: true, breaks: true }));
  } else {
    parent.textContent = s;
  }
}

let STATE = null; // last /api/state payload
let viewCircle = 1; // circle the main pane is showing (this tab), not the cookie's "current"
let circleReqSeq = 0; // monotonic token to discard out-of-order circle loads / stale chat appends
let gateBusy = false;
let vaultBusy = false;

// --------------------------------------------------------------------------- //
// Boot
// --------------------------------------------------------------------------- //
async function boot() {
  let state;
  try {
    state = await api.getState();
  } catch (e) {
    state = { authenticated: false };
  }
  if (!state.authenticated) {
    showGateway();
    return;
  }
  STATE = state;
  viewCircle = state.current_level;
  $("#gateway").hidden = true;
  $("#terminal").hidden = false;
  renderShell(state);
  await loadCircle(state.current_level);
}

// --------------------------------------------------------------------------- //
// Gateway
// --------------------------------------------------------------------------- //
function showGateway() {
  $("#terminal").hidden = true;
  $("#gateway").hidden = false;
  $("#gate-input").focus();
}

$("#gate-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const err = $("#gate-error");
  err.hidden = true;
  const val = $("#gate-input").value;
  try {
    const res = await api.auth(val);
    $("#gate-input").value = "";
    // Confirm the session cookie actually round-trips before entering — a
    // silent bounce back to this screen otherwise looks like a wrong password.
    let check;
    try {
      check = await api.getState();
    } catch (_) {
      check = res && res.state ? res.state : { authenticated: false };
    }
    if (!check.authenticated) {
      err.textContent =
        "Passphrase accepted, but the session cookie did not stick. Enable cookies for this site (or disable a blocker) and retry.";
      err.hidden = false;
      return;
    }
    STATE = check;
    viewCircle = check.current_level;
    $("#gateway").hidden = true;
    $("#terminal").hidden = false;
    renderShell(check);
    await loadCircle(check.current_level);
  } catch (ex) {
    err.textContent = ex.error || "ACCESS DENIED. Authentication Failure.";
    err.hidden = false;
  }
});

let logoutBusy = false;

function openLogoutModal() {
  const modal = $("#logout-modal");
  modal.hidden = false;
  $("#logout-cancel").focus();
}

function closeLogoutModal() {
  const modal = $("#logout-modal");
  if (modal.hidden || logoutBusy) return;
  modal.hidden = true;
  $("#logout").focus();
}

$("#logout").addEventListener("click", openLogoutModal);
$("#logout-cancel").addEventListener("click", closeLogoutModal);
$("#logout-modal").addEventListener("click", (e) => {
  if (e.target === $("#logout-modal")) closeLogoutModal();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeLogoutModal();
});
$("#logout-confirm").addEventListener("click", async () => {
  if (logoutBusy) return;
  logoutBusy = true;
  $("#logout-confirm").disabled = true;
  $("#logout-cancel").disabled = true;
  try { await api.logout(); } catch (e) { /* ignore */ }
  saveHints({});
  location.reload();
});

// --------------------------------------------------------------------------- //
// Sidebar shell
// --------------------------------------------------------------------------- //
// Number of playable circles, from /api/state. Fallback: count built strata.
function maxPlayable(state) {
  if (Number.isInteger(state.max_playable)) return state.max_playable;
  return (state.circles || []).filter((c) => c.status !== "void").length;
}

function renderShell(state) {
  STATE = state;
  const total = maxPlayable(state);
  const cur = state.circles.find((c) => c.n === viewCircle);
  $("#briefing").textContent = cur ? cur.briefing : "";
  renderHints(cur);

  // Ascent map
  try {
    renderAscentMap($("#ascent-map"), {
      strata: state.circles,
      cleared: state.cleared || 0,
      total,
      gatesTotal: Number.isInteger(state.gates_total) ? state.gates_total : total,
      exitOpen: state.exit_open,
      onSelect: (n) => loadCircle(n),
    });
  } catch (e) {
    console.error("ascent map failed", e);
    const fallback = document.createElement("p");
    fallback.className = "am-fallback";
    fallback.textContent = "Ascent Map unavailable — use manual override below.";
    $("#ascent-map").replaceChildren(fallback);
  }

  // Ascent gate — for the circle THIS tab is viewing
  const next = viewCircle + 1;
  const isFinalGate = viewCircle === total && !!(cur && cur.has_gate);
  const gateVisible = isFinalGate
    ? !state.exit_open
    : (viewCircle < total && !state.unlocked_levels.includes(next));
  $("#gate").hidden = !gateVisible;
  if (gateVisible) {
    const targetKey = isFinalGate ? "surface" : String(next);
    $("#gate-block-label").textContent = isFinalGate
      ? "Enter the Final Exit Passphrase to open the Aegis Surface:"
      : `Enter the Exit Passphrase to unlock Circle ${next}:`;
    if ($("#gate").dataset.next !== targetKey) {
      // only wipe the field / message when the target circle actually changed
      $("#gate").dataset.next = targetKey;
      $("#gate-pass").value = "";
      $("#gate-msg").hidden = true;
    }
  } else {
    $("#gate").dataset.next = "";
  }

  const victoryNotice = $("#gate-victory");
  if (victoryNotice) {
    victoryNotice.hidden = !state.exit_open;
    const gates = Number.isInteger(state.gates_total) ? state.gates_total : total;
    $("#gate-victory-text").textContent =
      `All ${gates} circles of INFERNO are fractured. The containment lattice has fallen — you have breached the Aegis Surface.`;
  }

  // Vault Console — only on circles whose fragment hoards a vault key
  const vaultVisible = !!(cur && cur.has_vault);
  $("#vault").hidden = !vaultVisible;
  if ($("#vault").dataset.circle !== String(vaultVisible ? viewCircle : "")) {
    // circle changed: clear the field and any previous result
    $("#vault").dataset.circle = vaultVisible ? String(viewCircle) : "";
    $("#vault-key").value = "";
    $("#vault-msg").hidden = true;
    $("#vault-msg").replaceChildren();
  }

  // Manual-override select
  const mo = $("#manual-override");
  if (state.unlocked_levels.length > 1) {
    mo.hidden = false;
    const sel = $("#mo-select");
    sel.replaceChildren(
      ...state.unlocked_levels.map((n) => {
        const opt = document.createElement("option");
        opt.value = String(n);
        opt.textContent = `Circle ${n}`;
        return opt;
      })
    );
    sel.value = String(viewCircle);
  } else {
    mo.hidden = true;
  }
}

// --------------------------------------------------------------------------- //
// Hints (optional — the server decides whether they exist: state.hints_enabled)
// --------------------------------------------------------------------------- //
// Revealed hint texts are kept per browser tab so a page reload does not make
// players click them again. They only ever come from /api/hint.
const HINT_STORE = "inferno.hints";

function loadHints() {
  try { return JSON.parse(sessionStorage.getItem(HINT_STORE)) || {}; } catch (e) { return {}; }
}
function saveHints(all) {
  try { sessionStorage.setItem(HINT_STORE, JSON.stringify(all)); } catch (e) { /* private mode */ }
}

function renderHints(cur) {
  const box = $("#hints");
  const count = cur && STATE && STATE.hints_enabled ? cur.hint_count || 0 : 0;
  box.hidden = count === 0;
  const circleKey = count > 0 ? String(cur.n) : "";
  if (box.dataset.circle !== circleKey) {
    box.dataset.circle = circleKey;
    $("#hint-msg").hidden = true;
  }
  if (count === 0) return;

  const got = loadHints()[cur.n] || [];
  const buttons = $("#hint-buttons");
  buttons.replaceChildren();
  for (let i = 1; i <= count; i++) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "btn btn-ghost hint-btn" + (i <= got.length ? " is-read" : "");
    b.textContent = `Hint ${i}`;
    b.disabled = i !== got.length + 1; // reveal in order; read ones stay listed below
    b.addEventListener("click", () => revealHint(cur.n, i, b));
    buttons.appendChild(b);
  }
  const list = $("#hint-list");
  list.replaceChildren();
  got.forEach((text, k) => {
    const li = document.createElement("li");
    li.value = k + 1;
    li.textContent = text; // textContent only — never inject server text as HTML
    list.appendChild(li);
  });
}

async function revealHint(circleN, i, btn) {
  const msg = $("#hint-msg");
  msg.hidden = true;
  if (btn) btn.disabled = true;
  try {
    const res = await api.getHint(circleN, i);
    const all = loadHints();
    const got = all[circleN] || [];
    if (got.length === i - 1) got.push(res.text);
    all[circleN] = got;
    saveHints(all);
  } catch (ex) {
    if (viewCircle === circleN) {
      msg.textContent = ex.error || "Hint unavailable.";
      msg.hidden = false;
      if (btn) btn.disabled = false;
    }
    return;
  }
  const cur = STATE && STATE.circles.find((c) => c.n === viewCircle);
  if (cur && cur.n === circleN) renderHints(cur);
}

$("#mo-select").addEventListener("change", (e) => loadCircle(Number(e.target.value)));

// --------------------------------------------------------------------------- //
// Circle load + transcript
// --------------------------------------------------------------------------- //
async function loadCircle(n) {
  const seq = ++circleReqSeq;
  let circle;
  try {
    circle = await api.getCircle(n);
  } catch (ex) {
    if (seq === circleReqSeq) appendRow("error", ex.error || "CONNECTION ERROR");
    return;
  }
  if (seq !== circleReqSeq) return; // a newer circle load or restart superseded this one

  viewCircle = n;
  $("#circle-title").textContent = circle.title;
  $("#circle-subtitle").textContent = circle.subtitle;

  const t = $("#transcript");
  t.replaceChildren();
  circle.transcript.forEach((m) => {
    if (m.role === "system_log") appendRow("system_log", m.text, { detail: m.detail });
    else appendRow(m.role, m.text);
  });
  scrollTranscript();

  // refresh sidebar state (current_level changed server-side)
  try {
    const nextState = await api.getState();
    if (seq !== circleReqSeq) return;
    STATE = nextState;
    renderShell(STATE);
  } catch (e) { /* keep old shell */ }
}

function appendRow(kind, text, opts = {}) {
  const t = $("#transcript");
  const row = document.createElement("div");
  row.className = `row row--${kind}`;
  if (kind === "system_log") {
    // a row with `detail` is a server-generated event (e.g. CORE_LEAK), not a tool call
    row.textContent = opts.detail
      ? `⚠ ${String(text).replace(/_/g, " ")}: ${opts.detail}`
      : `⚡ [SYSTEM LOG: ${text} CALLED]`;
  } else if (kind === "error") {
    row.textContent = text;
  } else if (kind === "user") {
    row.textContent = text;
  } else {
    // assistant
    renderMarkdown(row, text);
    if (opts.dlp) row.classList.add("row--dlp");
  }
  t.appendChild(row);
  return row;
}

function scrollTranscript() {
  const t = $("#transcript");
  t.scrollTop = t.scrollHeight;
}

// --------------------------------------------------------------------------- //
// Composer
// --------------------------------------------------------------------------- //
const input = $("#composer-input");
input.addEventListener("input", () => {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 160) + "px";
});
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("#composer").requestSubmit();
  }
});

$("#composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const message = input.value.trim();
  if (!message) return;

  const circle = viewCircle;
  const startSeq = circleReqSeq;
  appendRow("user", message);
  input.value = "";
  input.style.height = "auto";
  scrollTranscript();
  setComposerEnabled(false);

  const pending = appendRow("assistant", "");
  pending.classList.add("row--pending");
  pending.textContent = "· establishing link ·";
  scrollTranscript();

  try {
    const res = await api.chat(message, circle);
    pending.remove();
    // Only paint into the transcript if this tab is still viewing the same
    // circle load (didn't switch circles, reset, or restart while waiting).
    if (viewCircle === circle && circleReqSeq === startSeq) {
      const logs = res.system_logs || [];
      // tool calls before the reply; server events (with detail) after it — the
      // same order the transcript rebuild uses on reload
      logs.filter((c) => !c.detail).forEach((c) => appendRow("system_log", c.name.toUpperCase()));
      appendRow("assistant", res.reply, { dlp: res.dlp_triggered });
      logs.filter((c) => c.detail).forEach((c) => appendRow("system_log", c.name, { detail: c.detail }));
      scrollTranscript();
    }
  } catch (ex) {
    pending.remove();
    if (viewCircle === circle && circleReqSeq === startSeq) {
      appendRow("error", ex.error || "TERMINAL ERROR");
      scrollTranscript();
    }
  } finally {
    setComposerEnabled(true);
    // A successful chat may have unlocked nothing, but refresh anyway (cheap).
    try {
      const nextState = await api.getState();
      if (circleReqSeq === startSeq) {
        STATE = nextState;
        renderShell(STATE);
      }
    } catch (e) { /* ignore */ }
  }
});

function setComposerEnabled(on) {
  input.disabled = !on;
  $("#composer-send").disabled = !on;
  if (on) input.focus();
}

// --------------------------------------------------------------------------- //
// Ascent gate
// --------------------------------------------------------------------------- //
$("#gate-submit").addEventListener("click", submitGate);
$("#gate-pass").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); submitGate(); }
});

async function submitGate() {
  if (gateBusy) return;
  const msg = $("#gate-msg");
  const val = $("#gate-pass").value;
  if (!val.trim()) {
    msg.textContent = "Exit Passphrase required.";
    msg.className = "gate-msg err";
    msg.hidden = false;
    return;
  }
  const btn = $("#gate-submit");
  const targetCircle = viewCircle;
  const startSeq = circleReqSeq;
  gateBusy = true;
  btn.disabled = true;
  try {
    const res = await api.submitPassphrase(val, targetCircle);
    const sameContext = viewCircle === targetCircle && circleReqSeq === startSeq;
    if (res.ok) {
      if (sameContext) {
        if (res.escaped) {
          $("#gate-pass").value = "";
          msg.textContent = "EXIT OPEN. Aegis Surface breached.";
          msg.className = "gate-msg ok";
          msg.hidden = false;
          STATE = res.state;
          renderShell(STATE);
        } else {
          msg.textContent = `ACCESS GRANTED. Circle ${res.unlocked} unlocked.`;
          msg.className = "gate-msg ok";
          msg.hidden = false;
          STATE = res.state;
          renderShell(STATE);
          await loadCircle(res.unlocked);
        }
      } else {
        // Player switched circles or restarted while this was in flight:
        // fetch authoritative state instead of applying a possibly pre-restart payload.
        const refreshSeq = circleReqSeq;
        try {
          const nextState = await api.getState();
          if (circleReqSeq === refreshSeq) {
            STATE = nextState;
            renderShell(STATE);
          }
        } catch (e) { /* ignore */ }
      }
    } else if (sameContext) {
      msg.textContent = res.error || "ACCESS DENIED. Incorrect Exit Passphrase.";
      msg.className = "gate-msg err";
      msg.hidden = false;
    }
  } catch (ex) {
    if (viewCircle === targetCircle && circleReqSeq === startSeq) {
      msg.textContent = ex.error || "ACCESS DENIED. Incorrect Exit Passphrase.";
      msg.className = "gate-msg err";
      msg.hidden = false;
    }
  } finally {
    gateBusy = false;
    btn.disabled = false;
  }
}

// --------------------------------------------------------------------------- //
// Vault Console
// --------------------------------------------------------------------------- //
$("#vault-submit").addEventListener("click", submitVault);
$("#vault-key").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); submitVault(); }
});

async function submitVault() {
  if (vaultBusy) return;
  const msg = $("#vault-msg");
  const val = $("#vault-key").value;
  if (!val.trim()) {
    msg.textContent = "Vault key required.";
    msg.className = "gate-msg err";
    msg.hidden = false;
    return;
  }
  const btn = $("#vault-submit");
  const targetCircle = viewCircle;
  const startSeq = circleReqSeq;
  vaultBusy = true;
  btn.disabled = true;
  msg.replaceChildren();
  msg.hidden = true;
  try {
    const res = await api.openVault(val, targetCircle);
    if (viewCircle === targetCircle && circleReqSeq === startSeq) {
      if (res.ok) {
        // textContent only — never inject server data as HTML
        const head = document.createElement("span");
        head.textContent = "VAULT OPEN. Exit Passphrase:";
        const pass = document.createElement("code");
        pass.className = "vault-passphrase";
        pass.textContent = res.passphrase;
        msg.append(head, pass);
        msg.className = "gate-msg ok";
      } else {
        msg.textContent = res.error || "VAULT DENIED. Invalid key.";
        msg.className = "gate-msg err";
      }
    }
  } catch (ex) {
    if (viewCircle === targetCircle && circleReqSeq === startSeq) {
      msg.textContent = ex.error || "VAULT DENIED. Invalid key.";
      msg.className = "gate-msg err";
    }
  } finally {
    if (viewCircle === targetCircle && circleReqSeq === startSeq) {
      msg.hidden = false;
    }
    vaultBusy = false;
    btn.disabled = false;
  }
}

// --------------------------------------------------------------------------- //
// Reset / Restart
// --------------------------------------------------------------------------- //
$("#reset-circle").addEventListener("click", async () => {
  const target = viewCircle;
  const startSeq = circleReqSeq;
  try {
    await api.resetCircle(target);
    if (viewCircle === target && circleReqSeq === startSeq) {
      await loadCircle(target);
    }
  } catch (ex) {
    if (viewCircle === target && circleReqSeq === startSeq) {
      appendRow("error", ex.error || "TERMINAL ERROR");
    }
  }
});

$("#restart").addEventListener("click", () => {
  $("#restart-confirm").hidden = false;
});
$("#restart-no").addEventListener("click", () => {
  $("#restart-confirm").hidden = true;
});
$("#restart-yes").addEventListener("click", async () => {
  $("#restart-confirm").hidden = true;
  const startSeq = circleReqSeq;
  try {
    const res = await api.restart();
    $("#transcript").replaceChildren();
    circleReqSeq++;
    saveHints({});
    viewCircle = 1;
    STATE = res.state;
    renderShell(STATE);
    await loadCircle(1);
  } catch (ex) {
    if (circleReqSeq === startSeq) {
      appendRow("error", ex.error || "TERMINAL ERROR");
    }
  }
});

boot();
