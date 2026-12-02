// MultiGPT – Songs an Antworten (M11, chat/_music.html, api_music.py).
//
// Laufende Songs (data-music-status pending/running) fragt die Seite alle 5 s ab
// (GET /api/music/<id>/); ist einer fertig, fehlgeschlagen oder abgebrochen, lädt sie den Verlauf
// ab dieser Antwort neu (Player, Werte). Die Wartezeit zählt sichtbar mit. Knöpfe: Abbrechen,
// Neu erzeugen (gleiche Werte und Seed), Weitere Variante (Seed + 1). Kein Inline-JS.
"use strict";

(() => {
  const POLL_MS = 5000;
  const OPEN = new Set(["pending", "running"]);

  function articleOf(card) {
    return card.closest(".chat-message");
  }

  function say(text, bad = false) {
    window.MultiGPT?.chatView?.setStatus?.(text, bad);
  }

  async function refresh(card) {
    const view = window.MultiGPT?.chatView;
    if (view?.refreshMessages) {
      await view.refreshMessages(articleOf(card));
    } else {
      window.location.reload();
    }
  }

  async function post(url, payload) {
    const response = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-CSRFToken": window.MultiGPT.csrfToken(),
      },
      body: JSON.stringify(payload || {}),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.error || `Fehler ${response.status}`);
    }
    return data;
  }

  function clock(seconds) {
    const total = Math.max(0, Math.round(seconds));
    return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
  }

  function tickElapsed() {
    for (const span of document.querySelectorAll(".music-card-elapsed[data-started]")) {
      const started = Date.parse(span.dataset.started);
      if (!Number.isNaN(started)) {
        span.textContent = `(seit ${clock((Date.now() - started) / 1000)} min)`;
      }
    }
  }

  let polling = false;
  async function poll() {
    if (polling) {
      return;
    }
    polling = true;
    try {
      const cards = Array.from(document.querySelectorAll(".music-card")).filter((c) =>
        OPEN.has(c.dataset.musicStatus),
      );
      for (const card of cards) {
        let data;
        try {
          const response = await fetch(card.dataset.apiStatus, {
            credentials: "same-origin",
            headers: { Accept: "application/json" },
          });
          if (!response.ok) {
            continue;
          }
          data = await response.json();
        } catch {
          continue;
        }
        if (data.status === card.dataset.musicStatus) {
          continue;
        }
        if (!data.open) {
          say(
            data.status === "done"
              ? "Der Song ist fertig."
              : data.status === "failed"
                ? `Der Song ist fehlgeschlagen: ${data.error || ""}`
                : "Der Song wurde abgebrochen.",
            data.status === "failed",
          );
        }
        await refresh(card);
        break; // nach dem Neuladen sind die Karten neu
      }
    } finally {
      polling = false;
    }
  }

  document.addEventListener("click", async (event) => {
    const button = event.target.closest(
      "[data-music-cancel], [data-music-again], [data-music-variant], [data-music-seed]",
    );
    const card = button?.closest(".music-card");
    if (!card) {
      return;
    }
    button.disabled = true;
    try {
      if (button.hasAttribute("data-music-cancel")) {
        await post(card.dataset.apiCancel);
        say("Der Song wird abgebrochen.");
      } else if (button.hasAttribute("data-music-seed")) {
        const raw = card.querySelector("[data-music-seed-input]")?.value.trim() || "";
        const seed = Number(raw);
        if (!/^\d+$/.test(raw) || seed > 2147483647) {
          throw new Error("Der Seed muss eine ganze Zahl von 0 bis 2147483647 sein.");
        }
        await post(card.dataset.apiAgain, { variant: false, seed });
        say(`Eine neue Version mit Seed ${seed} wird erzeugt.`);
      } else {
        const variant = button.hasAttribute("data-music-variant");
        await post(card.dataset.apiAgain, { variant });
        say(variant ? "Eine weitere Variante wird erzeugt." : "Der Song wird neu erzeugt.");
      }
      await refresh(card);
    } catch (error) {
      say(error.message, true);
      button.disabled = false;
    }
  });

  window.setInterval(poll, POLL_MS);
  window.setInterval(tickElapsed, 1000);
  document.addEventListener("DOMContentLoaded", tickElapsed);
})();
