"use strict";

// Jump to the original recording. The public page never contacts the desktop app.
const player = document.getElementById("recording");
const chapters = document.getElementById("chapters");
const buttons = Array.from(chapters.querySelectorAll("button"));
const watch = document.getElementById("watch");
const demo = document.getElementById("demo");

function playFrom(seconds) {
  player.currentTime = seconds;
  player.play().catch(() => {
    // A paused player still offers its native controls if playback was blocked.
    player.focus({preventScroll: true});
  });
}

for (const jump of [watch, ...document.querySelectorAll("[data-time]")]) {
  jump.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    if (jump.tagName === "A") {
      event.preventDefault();
      history.replaceState(null, "", "#demo");
      demo.scrollIntoView();
      player.focus({preventScroll: true});
    } else if (player.getBoundingClientRect().top < 0) {
      player.scrollIntoView({block: "center"});
    }
    playFrom(Number(jump.dataset.time || 0));
  });
}

player.addEventListener("timeupdate", () => {
  const time = player.currentTime;
  buttons.forEach((button, index) => {
    const next = buttons[index + 1];
    if (time >= Number(button.dataset.time) && (!next || time < Number(next.dataset.time))) {
      button.setAttribute("aria-current", "true");
    } else {
      button.removeAttribute("aria-current");
    }
  });
});
chapters.hidden = false;
