// Follows the fight. It asks every 3 seconds whether there is anything new, more seldom the
// longer nothing happens, and not at all while nobody looks at the page.
const [LEAST, MOST, AFTER_TROUBLE] = [3000, 10000, 15000];
const said = document.getElementById("said");
const trouble = document.getElementById("trouble");
let seen = now.dataset.seen;
let changed = Date.now();
let timer = 0;
let asking = false;
let over = false;

function turn() {
  return (document.getElementById("turn") || now).textContent;
}

function later(wait) {
  clearTimeout(timer);
  if (!document.hidden && !over) timer = setTimeout(ask, wait);
}

async function ask() {
  if (asking || over) return;
  asking = true;
  let wait = AFTER_TROUBLE;
  let words = "";
  try {
    const reply = await fetch(`${location.pathname}/now`, {
      headers: { "If-None-Match": seen },
      signal: AbortSignal.timeout(20000),
    });
    // Answers too: 403, the page is private, and 404, the campaign was deleted.
    if (reply.ok || reply.status === 403 || reply.status === 404) {
      const before = turn();
      if (put(now, parsed(await reply.text()))) changed = Date.now();
      follow();
      seen = reply.headers.get("ETag") || "";
      over = reply.status === 404;
      document.title = now.querySelector("h1").textContent;
      // Read out only when it is news.
      if (turn() !== before) said.textContent = turn();
    } else if (reply.status === 429) {
      words = await reply.text();
    } else if (reply.status !== 304) {
      throw new Error(reply.status);
    }
    if (!words) wait = Math.min(MOST, Math.max(LEAST, (Date.now() - changed) / 20));
  } catch {
    words = "No answer from the server. This may be old. Trying again.";
  }
  trouble.textContent = words;
  trouble.hidden = !words;
  asking = false;
  later(wait);
}

document.addEventListener("visibilitychange", () => later(0));
follow();
later(LEAST);
