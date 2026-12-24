// Loads the page again when the board has changed, and says so when it cannot.
const MINUTE = 60000;
let wanted = false;
let loading = false;

async function load() {
  wanted = true;
  if (loading || document.hidden) return;
  loading = true;
  wanted = false;
  try {
    const answer = await fetch(location.href, { cache: "no-store" });
    if (!answer.ok) throw new Error(answer.statusText);
    const next = new DOMParser().parseFromString(await answer.text(), "text/html");
    for (const part of ["header", "main"]) {
      const [now, then] = [document, next].map((page) => page.querySelector(part));
      if (now.innerHTML === then.innerHTML) continue;
      if (now.contains(document.activeElement) || now.querySelector("details[open]")) {
        if (part === "main") continue; // somebody reads or moves through it right now
      }
      now.replaceWith(document.adoptNode(then));
    }
  } catch {
    lost();
  }
  loading = false;
  if (wanted) load();
}

function lost() {
  document.querySelector("#status span").textContent = "No connection, this may be old";
}

const changes = new EventSource("/changes");
changes.addEventListener("open", load);
changes.addEventListener("message", load);
changes.addEventListener("error", lost);
document.addEventListener("visibilitychange", () => document.hidden || load());
setInterval(load, MINUTE); // for the times on the page
