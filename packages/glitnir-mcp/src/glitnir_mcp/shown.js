// What the page of a fight and the card in the chat share: `now` changes in place, and its map
// follows the turns. Each puts its own script after this one.
"use strict";

const now = document.getElementById("now");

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
  const wide = map?.getBoundingClientRect().width;
  if (!wide) return; // no map, or in a tab that isn't open
  const units = map.viewBox.baseVal.width / wide;
  const past = map.parentElement.parentElement.scrollLeft * units;
  map.querySelector(".rows").setAttribute("transform", `translate(${past} 0)`);
}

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
