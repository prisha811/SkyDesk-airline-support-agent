"use strict";

const state = {
  token: sessionStorage.getItem("token"),
  email: sessionStorage.getItem("email"),
  conversationId: null,
  busy: false,
};
const $ = (id) => document.getElementById(id);
const log = () => $("log");

// Every piece of text from the server goes in through textContent or text nodes, which never
// interpret HTML. We never use innerHTML anywhere.
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function errorText(body, status) {
  if (body.error) return body.error.message;
  if (typeof body.detail === "string") return body.detail;
  if (Array.isArray(body.detail)) return body.detail.map((d) => d.msg).join("; ");
  return "Request failed (" + status + ")";
}

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json" };
  if (state.token) headers["Authorization"] = "Bearer " + state.token;
  const response = await fetch(path, { ...options, headers });
  const body = await response.json().catch(() => ({}));
  if (response.status === 401 && state.token) logout();
  if (!response.ok) throw new Error(errorText(body, response.status));
  return body;
}

// ---------- small formatting helpers ----------
const inr = (n) => "INR " + Number(n).toLocaleString("en-IN");
const nice = (key) => String(key).replace(/_/g, " ");

function fmtTime(iso) {
  const d = new Date(iso + "Z");
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("en-GB", {
    day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "UTC",
  }) + " UTC";
}

function badge(text, kind) {
  return el("span", "badge" + (kind ? " badge-" + kind : ""), text);
}

function scrollDown() {
  log().scrollTo({ top: log().scrollHeight, behavior: "smooth" });
}

// ---------- safe mini-markdown (bold, code, lists, tables, headings) ----------
function appendInline(parent, text) {
  for (const part of text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g)) {
    if (!part) continue;
    if (part.length > 4 && part.startsWith("**") && part.endsWith("**")) {
      parent.appendChild(el("strong", null, part.slice(2, -2)));
    } else if (part.length > 2 && part.startsWith("`") && part.endsWith("`")) {
      parent.appendChild(el("code", null, part.slice(1, -1)));
    } else {
      parent.appendChild(document.createTextNode(part));
    }
  }
}

const LIST_ITEM = /^\s*([-*\u2022]|\d+[.)])\s+/;
const isTableSeparator = (line) => /^[\s|:-]+$/.test(line) && line.includes("-");

function renderMarkdown(container, text) {
  const lines = text.replace(/\r/g, "").split("\n");
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }

    if (line.trim().startsWith("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const rows = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) { rows.push(lines[i]); i++; }
      const cells = (row) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const table = el("table", "md-table");
      const head = el("tr");
      cells(rows[0]).forEach((c) => { const th = el("th"); appendInline(th, c); head.appendChild(th); });
      table.appendChild(head);
      rows.slice(2).forEach((row) => {
        const tr = el("tr");
        cells(row).forEach((c) => { const td = el("td"); appendInline(td, c); tr.appendChild(td); });
        table.appendChild(tr);
      });
      const wrap = el("div", "table-wrap");
      wrap.appendChild(table);
      container.appendChild(wrap);
      continue;
    }

    if (LIST_ITEM.test(line)) {
      const ordered = /^\s*\d/.test(line);
      const list = el(ordered ? "ol" : "ul");
      while (i < lines.length && LIST_ITEM.test(lines[i])) {
        const item = el("li");
        appendInline(item, lines[i].replace(LIST_ITEM, ""));
        list.appendChild(item);
        i++;
      }
      container.appendChild(list);
      continue;
    }

    if (/^#{1,6}\s+/.test(line)) {
      const p = el("p");
      const strong = el("strong");
      appendInline(strong, line.replace(/^#{1,6}\s+/, ""));
      p.appendChild(strong);
      container.appendChild(p);
      i++;
      continue;
    }

    const paragraph = el("p");
    let first = true;
    while (i < lines.length && lines[i].trim() && !LIST_ITEM.test(lines[i])
           && !lines[i].trim().startsWith("|") && !/^#{1,6}\s+/.test(lines[i])) {
      if (!first) paragraph.appendChild(document.createElement("br"));
      appendInline(paragraph, lines[i]);
      first = false;
      i++;
    }
    container.appendChild(paragraph);
  }
}

// ---------- chat building blocks ----------
function addMessage(role, text) {
  const row = el("div", "msg " + role);
  if (role === "assistant") row.appendChild(el("div", "avatar", "\u2708"));
  const bubble = el("div", "bubble");
  if (role === "assistant") renderMarkdown(bubble, text);
  else bubble.textContent = text;
  row.appendChild(bubble);
  log().appendChild(row);
  scrollDown();
  return row;
}

function addTyping() {
  const row = el("div", "msg assistant typing");
  row.appendChild(el("div", "avatar", "\u2708"));
  const bubble = el("div", "bubble");
  bubble.append(el("span", "dot"), el("span", "dot"), el("span", "dot"));
  row.appendChild(bubble);
  log().appendChild(row);
  scrollDown();
  return row;
}

// A labeled box that tells the user WHERE the information came from.
function card(kind, icon, label) {
  const box = el("div", "card card-" + kind);
  const head = el("div", "card-head");
  head.append(el("span", null, icon), el("span", null, label));
  const body = el("div", "card-body");
  box.append(head, body);
  const row = el("div", "card-row");
  row.appendChild(box);
  log().appendChild(row);
  scrollDown();
  return { row, body };
}

function formatValue(key, value) {
  if (value === null || value === undefined) return "\u2014";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (Array.isArray(value)) return value.join(", ");
  if (key.endsWith("_inr")) return inr(value);
  if (key.endsWith("_utc")) return fmtTime(value);
  return String(value);
}

function kvGrid(parent, obj) {
  const grid = el("dl", "kv-grid");
  for (const [key, value] of Object.entries(obj)) {
    if (value !== null && typeof value === "object" && !Array.isArray(value)) {
      const dd = el("dd");
      kvGrid(dd, value);
      grid.append(el("dt", null, nice(key)), dd);
    } else {
      grid.append(el("dt", null, nice(key)), el("dd", null, formatValue(key, value)));
    }
  }
  parent.appendChild(grid);
}

const DB_LABEL = "From the database \u00b7 simulated data";
const CALC_LABEL = "Calculated by the business rules \u00b7 not by the AI";
const STATUS_KIND = { scheduled: "good", delayed: "warn", cancelled: "bad", confirmed: "good" };

function renderFlights(flights) {
  const { body } = card("db", "\uD83D\uDDC4", DB_LABEL + " \u00b7 flights");
  if (!flights.length) { body.appendChild(el("p", "muted", "No matching flights.")); return; }
  for (const f of flights) {
    const tile = el("div", "flight");
    const route = el("div", "flight-route");
    route.append(el("strong", null, f.origin), el("span", "arrow", "\u2192"), el("strong", null, f.destination));
    const meta = el("div", "flight-meta");
    meta.append(el("span", null, f.flight_no), el("span", null, fmtTime(f.departs_at_utc)),
                el("span", null, f.seats_left + " seats left"));
    const left = el("div");
    left.append(route, meta);
    const side = el("div", "flight-side");
    side.append(el("div", "price", inr(f.price_inr)), badge(f.status, STATUS_KIND[f.status]));
    tile.append(left, side);
    body.appendChild(tile);
  }
}

function renderBookings(bookings) {
  const { body } = card("db", "\uD83D\uDDC4", DB_LABEL + " \u00b7 your bookings");
  if (!bookings.length) { body.appendChild(el("p", "muted", "No bookings found.")); return; }
  for (const b of bookings) {
    const row = el("div", "booking");
    const left = el("div");
    const title = el("div");
    title.append(el("strong", null, b.booking_reference), document.createTextNode("  " + b.route.replace("-", " \u2192 ")));
    const meta = el("div", "booking-meta");
    meta.append(el("span", null, b.flight_no), el("span", null, fmtTime(b.departs_at_utc)));
    left.append(title, meta);
    const side = el("div", "booking-side");
    side.append(badge(b.status, STATUS_KIND[b.status]), badge(b.fare_type));
    row.append(left, side);
    body.appendChild(row);
  }
}

function renderQuote(q) {
  const { body } = card("calc", "\uD83E\uDDEE", CALC_LABEL);
  body.append(el("div", "quote-amount", inr(q.refund_inr)),
              el("div", "muted", "refund if you cancel " + q.booking_reference));
  kvGrid(body, {
    "price paid": inr(q.price_paid_inr), "refund percent": q.refund_percent + "%",
    fee: inr(q.fee_inr), "rule applied": q.rule_applied,
  });
  body.appendChild(el("p", "muted small", q.note));
}

function renderCard({ kind, data }) {
  if (kind === "flights") return renderFlights(data.flights);
  if (kind === "bookings") return renderBookings(data.bookings);
  if (kind === "refund_quote") return renderQuote(data);
  if (kind === "eligibility") {
    const { body } = card("calc", "\uD83E\uDDEE", CALC_LABEL);
    const top = el("div", "ticket-top");
    top.append(badge(data.eligible ? "can be cancelled" : "cannot be cancelled", data.eligible ? "good" : "bad"),
               el("span", "muted", data.booking_reference));
    body.append(top, el("p", "muted", data.message));
    return;
  }
  kvGrid(card("db", "\uD83D\uDDC4", DB_LABEL).body, data);
}

function renderSources(sources) {
  if (!sources.length) return;
  const { body } = card("policy", "\uD83D\uDCC4", "From the policy documents \u00b7 verified citations");
  for (const s of sources) {
    const item = el("div", "source");
    const title = el("div");
    title.append(el("span", "cite", s.id), document.createTextNode("  " + s.title + " \u00b7 " + s.section));
    item.appendChild(title);
    if (s.text) {
      const details = el("details");
      details.append(el("summary", null, "Show excerpt"), el("p", "excerpt", s.text));
      item.appendChild(details);
    }
    body.appendChild(item);
  }
}

const PRIORITY_KIND = { low: "", medium: "info", high: "warn", urgent: "bad" };

function renderTicket(t, label) {
  const { body } = card("ticket", "\uD83C\uDFAB", label);
  const top = el("div", "ticket-top");
  top.append(el("strong", null, "Ticket #" + t.id), badge(t.priority, PRIORITY_KIND[t.priority]),
             badge(t.status, "info"));
  body.appendChild(top);
  kvGrid(body, {
    "assigned team": t.assigned_team, category: nice(t.category),
    booking: t.booking_reference || "none", created: fmtTime(t.created_at_utc), description: t.description,
  });
  body.appendChild(el("p", "muted small",
    "Priority and team are set by fixed rules, not by the AI. This demo only records tickets; no real person works on them."));
}

async function showTickets() {
  $("welcome")?.remove();
  try {
    const tickets = await api("/tickets");
    if (!tickets.length) {
      card("ticket", "\uD83C\uDFAB", "Your support tickets").body.appendChild(el("p", "muted", "You have no tickets."));
      return;
    }
    tickets.forEach((t) => renderTicket(t, "Your support ticket"));
  } catch (err) {
    card("failed", "\u26A0", "Error").body.appendChild(el("p", null, err.message));
  }
}

function renderPending(action) {
  const { row, body } = card("pending", "\u23F3", "Proposed action \u00b7 not done yet");
  body.appendChild(el("p", "pending-title", "Cancel booking " + action.booking_reference));
  kvGrid(body, {
    "refund to be requested": inr(action.refund_inr), fee: inr(action.fee_inr),
    "confirm before": fmtTime(action.expires_at_utc),
  });
  const buttons = el("div", "actions");
  const confirmBtn = el("button", "primary danger", "Confirm cancellation");
  const keepBtn = el("button", "secondary", "Keep my booking");
  confirmBtn.type = keepBtn.type = "button";

  async function decide(kind) {
    confirmBtn.disabled = keepBtn.disabled = true;
    try {
      const result = await api(`/cancellations/${action.proposal_id}/${kind}`, {
        method: "POST",
        body: JSON.stringify({ conversation_id: state.conversationId }),
      });
      row.remove();
      card("done", "\u2705", kind === "confirm" ? "Completed action" : "Action dropped")
        .body.appendChild(el("p", null, result.message));
    } catch (err) {
      row.remove();
      card("failed", "\u26A0", "Not completed").body.appendChild(el("p", null, err.message));
    }
  }
  confirmBtn.addEventListener("click", () => decide("confirm"));
  keepBtn.addEventListener("click", () => decide("decline"));
  buttons.append(confirmBtn, keepBtn);
  body.appendChild(buttons);
}

// ---------- welcome screen ----------
const SUGGESTIONS = [
  "Show my bookings",
  "Find flights from Delhi to Mumbai tomorrow",
  "What is the checked baggage allowance?",
  "How much refund if I cancel SKTIER1?",
  "I want to talk to a human",
];

function buildWelcome() {
  const box = el("div", "welcome");
  box.id = "welcome";
  box.append(
    el("h2", null, "How can I help today?"),
    el("p", "muted", "I can search flights, show your bookings, explain airline policies, " +
      "handle cancellations (with your confirmation) and record support tickets."),
  );
  const chips = el("div", "chips");
  for (const text of SUGGESTIONS) {
    const button = el("button", "chip-btn", text);
    button.type = "button";
    button.addEventListener("click", () => sendMessage(text));
    chips.appendChild(button);
  }
  box.appendChild(chips);
  return box;
}

function resetChat() {
  state.conversationId = null;
  log().replaceChildren(buildWelcome());
}

// ---------- sending a message ----------
function setBusy(busy) {
  state.busy = busy;
  $("send").disabled = busy;
  $("message").disabled = busy;
  if (!busy) $("message").focus();
}

async function sendMessage(text) {
  if (state.busy) return;
  $("welcome")?.remove();
  addMessage("user", text);
  const typing = addTyping();
  setBusy(true);
  try {
    const reply = await api("/chat", {
      method: "POST",
      body: JSON.stringify({ message: text, conversation_id: state.conversationId }),
    });
    state.conversationId = reply.conversation_id;
    typing.remove();
    addMessage("assistant", reply.answer);
    reply.cards.forEach(renderCard);
    renderSources(reply.sources);
    if (reply.invalid_citations.length) {
      card("failed", "\u26A0", "Warning").body.appendChild(el("p", null,
        "The answer cited sources that could not be verified: " + reply.invalid_citations.join(", ")));
      (reply.notices || []).forEach((notice) =>
      card("failed", "\u26A0", "Please note").body.appendChild(el("p", null, notice)));
    }
    if (reply.pending_action) renderPending(reply.pending_action);
    if (reply.ticket) {
      renderTicket(reply.ticket, "Support ticket recorded");
    } else if (reply.needs_escalation) {
      card("failed", "\u26A0", "Needs a human agent").body.appendChild(el("p", null,
        "The assistant could not finish this, and a ticket could not be recorded. Please try again later."));
    }
  } catch (err) {
    typing.remove();
    card("failed", "\u26A0", "Error").body.appendChild(el("p", null, err.message));
  } finally {
    setBusy(false);
  }
}

// ---------- sign in / out ----------
function showView() {
  const loggedIn = Boolean(state.token);
  $("auth").hidden = loggedIn;
  $("chat").hidden = !loggedIn;
  $("session").hidden = !loggedIn;
  $("who").textContent = loggedIn ? state.email : "";
  if (loggedIn && !log().hasChildNodes()) resetChat();
}

function logout() {
  state.token = null;
  state.email = null;
  sessionStorage.clear();
  log().replaceChildren();
  showView();
}

async function authenticate(path, payload) {
  $("auth-error").textContent = "";
  try {
    if (path === "/auth/register") {
      await api(path, { method: "POST", body: JSON.stringify(payload) });
      payload = { email: payload.email, password: payload.password };
    }
    const token = await api("/auth/login", { method: "POST", body: JSON.stringify(payload) });
    state.token = token.access_token;
    state.email = payload.email;
    sessionStorage.setItem("token", state.token);
    sessionStorage.setItem("email", state.email);
    $("login-password").value = $("reg-password").value = "";
    showView();
  } catch (err) {
    $("auth-error").textContent = err.message;
  }
}

function selectTab(which) {
  const login = which === "login";
  $("login-form").hidden = !login;
  $("register-form").hidden = login;
  $("tab-login").classList.toggle("active", login);
  $("tab-register").classList.toggle("active", !login);
  $("auth-error").textContent = "";
}

// ---------- wiring ----------
$("login-form").addEventListener("submit", (e) => {
  e.preventDefault();
  authenticate("/auth/login", { email: $("login-email").value, password: $("login-password").value });
});
$("register-form").addEventListener("submit", (e) => {
  e.preventDefault();
  authenticate("/auth/register", {
    full_name: $("reg-name").value, email: $("reg-email").value, password: $("reg-password").value,
  });
});
$("tab-login").addEventListener("click", () => selectTab("login"));
$("tab-register").addEventListener("click", () => selectTab("register"));
$("chat-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = $("message").value.trim();
  if (!text) return;
  $("message").value = "";
  sendMessage(text);
});
$("new-chat").addEventListener("click", resetChat);
$("my-tickets").addEventListener("click", showTickets);
$("logout").addEventListener("click", logout);

showView();