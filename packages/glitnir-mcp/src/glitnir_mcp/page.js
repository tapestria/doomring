// Follows the fight. It asks every 3 seconds whether there is anything new, more seldom the
// longer nothing happens, and not at all while nobody looks at the page.
"use strict";

const [LEAST, MOST, AFTER_TROUBLE] = [3000, 10000, 15000];
const now = document.getElementById("now");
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

// Only what changed is replaced, so that a button keeps the keyboard's focus, the switch under
// the map stays as it is and a scrolled map stays where it is. Returns whether anything did.
function put(old, next) {
  const parts = [...next.children];
  const before = old.children.length;
  let news = parts.length !== before;
  parts.forEach((part, n) => {
    const there = old.children[n];
    if (n >= before) {
      old.append(part);
    } else if (!part.isEqualNode(there)) {
      if (part.hasAttribute("data-keep") && there.hasAttribute("data-keep")) {
        news = put(there, part) || news;
      } else {
        there.replaceWith(part);
        news = true;
      }
    }
  });
  while (old.children.length > parts.length) old.lastElementChild.remove();
  return news;
}

function parsed(text) {
  const next = document.createElement("main");
  next.innerHTML = text;
  return next;
}

// A map that is wider than a narrow window starts at whoever has the turn and goes along with
// the turns. A reader who scrolls it is left alone until the first turn after they have stopped
// for a while.
const REST = 8000;
let mapBox = null;
let placed = null;
let followed = "";
let touched = 0;

function follow() {
  const box = now.querySelector(".map-box");
  // Another fight has another box, which nobody has scrolled yet.
  if (box !== mapBox) [mapBox, placed, followed, touched] = [box, null, "", 0];
  const acting = box?.querySelector(".acting");
  if (acting && acting.dataset.at !== followed) {
    if (Date.now() - touched > REST) {
      const at = acting.getBoundingClientRect();
      box.scrollLeft += at.left + at.width / 2 - box.getBoundingClientRect().left - box.clientWidth / 2;
      placed = box.scrollLeft;
    }
    followed = acting.dataset.at;
  }
  pin();
}

// The numbers of the rows stay at the left edge of what is seen.
function pin() {
  const map = now.querySelector("svg.map");
  if (!map) return;
  const units = map.viewBox.baseVal.width / map.getBoundingClientRect().width;
  const past = map.parentElement.parentElement.scrollLeft * units;
  map.querySelector(".rows").setAttribute("transform", `translate(${past} 0)`);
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
// Scrolling doesn't bubble. What isn't where the script put it was scrolled by the reader.
document.addEventListener("scroll", (event) => {
  if (event.target === mapBox && Math.abs(mapBox.scrollLeft - placed) >= 2) touched = Date.now();
  pin();
}, true);
// A telephone resizes the window when its address bar comes and goes: only another width starts
// the map afresh.
let width = innerWidth;
addEventListener("resize", () => {
  if (innerWidth !== width) mapBox = null;
  width = innerWidth;
  follow();
});
follow();
later(LEAST);
