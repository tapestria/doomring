
// The card in the chat. It talks to the app around it as MCP Apps (2026-01-26) has it, and asks
// the server through the app for what to show. It opens by itself when a hero's turn has ended
// and wherever the whole table was asked for. After anything smaller, and in an old chat, it is
// one line that opens when it is pressed.
const line = document.getElementById("open");
const waiting = new Map();
let requests = 0;
let campaign = "";
let version = null;
let chosen = 0;
let isOpen = false;
let isOver = false;
let loading = false;

function send(message) {
  parent.postMessage({ jsonrpc: "2.0", ...message }, "*");
}

function request(method, params) {
  const id = ++requests;
  send({ id, method, params });
  return new Promise((resolve, reject) => waiting.set(id, { resolve, reject }));
}

// ── what the table shows ─────────────────────────────────────────────────────

// Only the map and the sheets of one campaign share a channel's messages, and only the cards of
// one chat are at one address. Where an app gives each card an address of its own, an open card
// stays as it is until it is loaded again.
let others = null;
try {
  others = new BroadcastChannel("glitnir");
  others.onmessage = ({ data }) => {
    if (data.campaign !== campaign || !isOpen || isOver) return;
    // A newer card is open: this one stays as it was.
    if (data.opened) isOver = true;
    else show();
  };
} catch {}

function choose(tab) {
  const tabs = [...now.querySelectorAll('[role="tab"]')];
  chosen = Math.min(tab, tabs.length - 1);
  tabs.forEach((button, n) => {
    button.setAttribute("aria-selected", n === chosen);
    button.tabIndex = n === chosen ? 0 : -1;
  });
  now.querySelectorAll('[role="tabpanel"]').forEach((panel, n) => (panel.hidden = n !== chosen));
  follow();
}

async function show() {
  if (loading || !campaign) return;
  loading = true;
  line.textContent = "Loading…";
  try {
    const reply = await request("tools/call", { name: "show_table", arguments: { campaign } });
    if (reply.isError || !reply.structuredContent) throw new Error("refused");
    const { html, version: latest } = reply.structuredContent;
    // An old chat: more has happened since, and the card of that shows it.
    if (isOpen || version === null || version === latest) {
      put(now, parsed(html));
      if (!isOpen) others?.postMessage({ campaign, opened: true });
      isOpen = true;
      now.hidden = false;
      line.hidden = true;
      choose(chosen);
    }
    line.textContent = "Show the map and the sheets";
  } catch {
    line.textContent = "That didn't load. Try again";
  }
  loading = false;
}

line.addEventListener("click", () => {
  version = null;
  show();
});
now.addEventListener("click", ({ target }) => {
  const tab = target.closest('[role="tab"]');
  if (tab) choose([...tab.parentElement.children].indexOf(tab));
});
now.addEventListener("keydown", ({ key, target }) => {
  const step = { ArrowLeft: -1, ArrowRight: 1 }[key];
  if (!step || target.getAttribute("role") !== "tab") return;
  const tabs = target.parentElement.children;
  choose((chosen + step + tabs.length) % tabs.length);
  tabs[chosen].focus();
});

// ── what the app tells ───────────────────────────────────────────────────────

// A long chat has many cards. Each asks the server once somebody gets to see it.
function onceSeen(then) {
  new IntersectionObserver((seen, observer) => {
    if (!seen.some((one) => one.isIntersecting)) return;
    observer.disconnect();
    then();
  }).observe(document.body);
}

let given = {};
const told = {
  "ui/notifications/tool-input": (params) => {
    given = params.arguments || {};
    campaign = given.campaign || "";
  },
  "ui/notifications/tool-result": (result) => {
    if (result.isError || !campaign) return;
    version = result._meta?.["glitnir/version"] ?? null;
    if (version === null) return;
    if (!given.action || given.action === "end_turn") onceSeen(show);
    else others?.postMessage({ campaign });
  },
  "ui/notifications/host-context-changed": dress,
};

// The app's own theme, which can be another than the device's.
function dress({ theme }) {
  if (!theme) return;
  document.documentElement.style.colorScheme = theme;
  for (const rule of document.styleSheets[0].cssRules) {
    if (rule.media && rule.cssText.includes("--paper")) {
      rule.media.mediaText = theme === "dark" ? "all" : "not all";
    }
  }
}

addEventListener("message", ({ source, data }) => {
  if (source !== parent || data?.jsonrpc !== "2.0") return;
  if (!data.method) {
    const { resolve, reject } = waiting.get(data.id) || {};
    waiting.delete(data.id);
    if (data.error) reject?.(new Error(data.error.message));
    else resolve?.(data.result);
  } else if (data.id === undefined) {
    told[data.method]?.(data.params || {});
  } else if (data.method === "ping" || data.method === "ui/resource-teardown") {
    send({ id: data.id, result: {} });
  } else {
    send({ id: data.id, error: { code: -32601, message: "Method not found" } });
  }
});

request("ui/initialize", {
  protocolVersion: "2026-01-26",
  appInfo: { name: "glitnir", version: "1" },
  appCapabilities: { availableDisplayModes: ["inline"] },
}).then(({ hostContext }) => {
  dress(hostContext || {});
  send({ method: "ui/notifications/initialized" });
  let last = 0;
  new ResizeObserver(() => {
    const height = Math.ceil(document.body.getBoundingClientRect().height);
    if (height === last) return;
    last = height;
    send({ method: "ui/notifications/size-changed", params: { width: innerWidth, height } });
  }).observe(document.body);
});
