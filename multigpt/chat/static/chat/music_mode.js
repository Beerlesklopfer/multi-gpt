// MultiGPT – Modus „Musik“ im Eingabefeld (M11, chat/music.py, api_music.py).
//
// Schalter „Musik erzeugen“: Die Nachricht beschreibt den Song (Stil, Stimme, Instrumente,
// Tempo) und geht mit ``"music": {model, lyrics, instrumental, duration_sec, seed}`` an
// POST /api/conversations/<id>/messages/. Der Server reiht den Song im Worker ein; music.js
// zeigt den Stand an der Antwort. „Liedtext erfinden“ lässt das gewählte Chatmodell einen Text
// schreiben (POST /api/music/lyrics/), der zum Ändern im Feld landet. Schließt den Modus „Bild“
// aus und umgekehrt. Länge, Instrumental und Sprache merkt sich der Browser.
// MultiGPT.musicMode {isActive, beforeSend, extend, label}. Kein Inline-JS.
"use strict";

(() => {
  const STORAGE_KEY = "multigpt.musicMode";

  function load() {
    try {
      return JSON.parse(window.localStorage.getItem(STORAGE_KEY) || "{}") || {};
    } catch {
      return {};
    }
  }

  function save(value) {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(value));
    } catch {
      // ohne Speicher gelten die Vorgaben
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const box = document.getElementById("music-mode");
    const textarea = document.getElementById("message-input");
    if (!box || !textarea) {
      return;
    }
    const toggle = document.getElementById("music-mode-toggle");
    const options = document.getElementById("music-mode-options");
    const modelSelect = document.getElementById("music-mode-model");
    const duration = document.getElementById("music-mode-duration");
    const instrumental = document.getElementById("music-mode-instrumental");
    const seed = document.getElementById("music-mode-seed");
    const lyrics = document.getElementById("music-mode-lyrics");
    const lyricsBox = document.getElementById("music-mode-lyrics-box");
    const language = document.getElementById("music-mode-language");
    const invent = document.getElementById("music-mode-invent");
    const placeholder = textarea.placeholder;
    const say = (text, bad = false) => MultiGPT.chatView?.setStatus?.(text, bad);
    const saved = load();

    if (saved.duration && duration.querySelector(`option[value="${CSS.escape(String(saved.duration))}"]`)) {
      duration.value = String(saved.duration);
    }
    if (saved.language && language.querySelector(`option[value="${CSS.escape(saved.language)}"]`)) {
      language.value = saved.language;
    }
    instrumental.checked = saved.instrumental === true;

    function remember() {
      save({ duration: duration.value, language: language.value, instrumental: instrumental.checked });
    }

    function updateLyricsBox() {
      lyrics.disabled = instrumental.checked;
      invent.disabled = instrumental.checked;
      lyricsBox.classList.toggle("is-disabled", instrumental.checked);
    }

    function setActive(on) {
      toggle.checked = on;
      options.hidden = !on;
      box.classList.toggle("is-active", on);
      textarea.placeholder = on ? "Song beschreiben: Stil, Stimme, Instrumente, Tempo …" : placeholder;
      if (on && MultiGPT.imageMode?.isActive?.()) {
        // Bild und Musik schließen sich aus.
        const imageToggle = document.getElementById("image-mode-toggle");
        if (imageToggle) {
          imageToggle.checked = false;
          imageToggle.dispatchEvent(new Event("change"));
        }
      }
      document.dispatchEvent(new CustomEvent("multigpt:music-mode"));
      if (typeof updateHint === "function") {
        updateHint();
      }
    }

    toggle.addEventListener("change", () => setActive(toggle.checked));
    document.getElementById("image-mode-toggle")?.addEventListener("change", (event) => {
      if (event.target.checked && toggle.checked) {
        setActive(false);
      }
    });
    instrumental.addEventListener("change", () => {
      updateLyricsBox();
      remember();
    });
    duration.addEventListener("change", remember);
    language.addEventListener("change", remember);

    invent.addEventListener("click", async () => {
      const description = textarea.value.trim();
      if (!description) {
        say("Bitte zuerst im Eingabefeld beschreiben, worum es im Song gehen soll.", true);
        textarea.focus();
        return;
      }
      const chatModel = MultiGPT.chatView?.selectedModel?.();
      if (!chatModel) {
        say("Bitte oben ein Chatmodell wählen; es schreibt den Liedtext.", true);
        return;
      }
      if (lyrics.value.trim() && !window.confirm("Den vorhandenen Liedtext ersetzen?")) {
        return;
      }
      invent.disabled = true;
      say(`Liedtext wird von ${chatModel.name} geschrieben …`);
      try {
        const response = await MultiGPT.chatView.postJson(box.dataset.apiLyrics, {
          description,
          language: language.value,
          duration_sec: Number(duration.value),
          model: chatModel.id,
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          throw new Error(data.error || "Der Liedtext konnte nicht erzeugt werden.");
        }
        lyrics.value = String(data.lyrics || "");
        lyrics.focus();
        say("Liedtext eingesetzt. Bitte prüfen und bei Bedarf ändern, dann senden.");
      } catch (error) {
        say(error?.message || "Der Liedtext konnte nicht erzeugt werden.", true);
      } finally {
        invent.disabled = instrumental.checked;
      }
    });

    // --- Hinweis bei Songwünschen an ein Chatmodell und Knopf unter Ablehnungen ---------------
    // Muster vom Server (music.REQUEST_PATTERNS, REFUSAL_PATTERN; in Python getestet).
    const patterns = (() => {
      try {
        const data = JSON.parse(document.getElementById("music-request-patterns")?.textContent || "{}");
        const compile = (source) => {
          try {
            return new RegExp(source, "i");
          } catch {
            return null;
          }
        };
        return {
          request: (data.request || []).map(compile).filter(Boolean),
          refusal: typeof data.refusal === "string" ? compile(data.refusal) : null,
          refusalMusic: typeof data.refusalMusic === "string" ? compile(data.refusalMusic) : null,
          refusalHead: Number.isInteger(data.refusalHead) ? data.refusalHead : 400,
        };
      } catch {
        return { request: [], refusal: null, refusalMusic: null, refusalHead: 400 };
      }
    })();
    const chatSelect = document.getElementById("model-select");
    const field = document.querySelector("#chat-form .chat-input-field");
    const musicName = () => {
      if (modelSelect) {
        return modelSelect.selectedOptions[0]?.textContent || "Musikmodell";
      }
      const fixed = box.querySelector(".image-mode-model")?.textContent || "";
      return fixed.replace(/^mit\s+/, "") || "Musikmodell";
    };
    let dismissedFor = null;
    const hint = document.createElement("div");
    hint.className = "image-request-hint music-request-hint";
    hint.setAttribute("role", "status");
    hint.hidden = true;
    const hintText = document.createElement("p");
    const useButton = document.createElement("button");
    useButton.type = "button";
    useButton.className = "button button-small button-primary";
    useButton.textContent = "Mit Musikmodell erzeugen";
    const ignoreButton = document.createElement("button");
    ignoreButton.type = "button";
    ignoreButton.className = "button button-small";
    ignoreButton.textContent = "Trotzdem an das Chatmodell";
    const hintActions = document.createElement("div");
    hintActions.className = "image-request-hint-actions";
    hintActions.append(useButton, ignoreButton);
    hint.append(hintText, hintActions);
    field?.before(hint);

    const looksLikeSong = (text) => patterns.request.some((re) => re.test(text));
    const chatHasTools = () => chatSelect?.selectedOptions?.[0]?.dataset.tools === "true";

    function updateHint() {
      const text = textarea.value.trim();
      hint.hidden = toggle.checked || !text || text === dismissedFor || !looksLikeSong(text);
      if (!hint.hidden) {
        hintText.textContent = chatHasTools()
          ? `Das gewählte Modell bestellt Songs nur über ein Werkzeug und tut das nicht immer. Mit dem Musikmodell ${musicName()} entsteht sicher ein echter Song.`
          : `Das gewählte Modell kann keine Musik machen und schreibt höchstens Text oder Akkorde. Mit dem Musikmodell ${musicName()} entsteht ein echter Song.`;
      }
    }

    function startFromRequest(text) {
      setActive(true);
      if (text !== undefined) {
        textarea.value = text;
        textarea.dispatchEvent(new Event("input", { bubbles: true }));
      }
      hint.hidden = true;
      if (!instrumental.checked && !lyrics.value.trim()) {
        lyrics.focus({ preventScroll: true });
      } else {
        textarea.focus({ preventScroll: true });
      }
      say(
        "Modus „Musik“ ist an. Im Eingabefeld Stil, Stimme und Instrumente beschreiben, den Liedtext " +
          "eintragen oder „Liedtext erfinden“ wählen, dann senden.",
      );
    }

    textarea.addEventListener("input", updateHint);
    chatSelect?.addEventListener("change", updateHint);
    useButton.addEventListener("click", () => startFromRequest());
    ignoreButton.addEventListener("click", () => {
      dismissedFor = textarea.value.trim();
      hint.hidden = true;
      textarea.focus();
    });

    function questionOf(article) {
      for (let el = article.previousElementSibling; el; el = el.previousElementSibling) {
        if (el.dataset?.role === "user") {
          return el.querySelector(".chat-message-content")?.textContent?.trim() || "";
        }
      }
      return "";
    }

    function refusedSong(text) {
      if (!patterns.refusal || !patterns.refusalMusic) {
        return false;
      }
      const head = String(text || "").slice(0, patterns.refusalHead);
      return patterns.refusal.test(head) && patterns.refusalMusic.test(head);
    }

    // Knopf unter einer Antwort, die einen Songwunsch ablehnt (oder nur Akkorde liefert): belegt
    // den Modus vor, die Frage kommt als Wert ins Eingabefeld; gesendet wird erst durch den Nutzer.
    function addRefusalHint(article) {
      if (article.dataset.musicRefusal || article.dataset.role !== "assistant") {
        return;
      }
      if (article.dataset.status !== "complete" || article.querySelector(".music-list")) {
        return;
      }
      const content = article.querySelector(".chat-message-content");
      const question = questionOf(article);
      if (!content || !question || question.length > 2000) {
        return;
      }
      article.dataset.musicRefusal = "checked";
      if (!refusedSong(content.textContent)) {
        return;
      }
      const note = document.createElement("p");
      note.className = "image-refusal-hint music-refusal-hint";
      const label = document.createElement("span");
      label.textContent = "Dieses Modell macht keine Musik.";
      const button = document.createElement("button");
      button.type = "button";
      button.className = "button button-small button-primary";
      button.textContent = "Mit Musikmodell erzeugen";
      button.addEventListener("click", () => {
        if (textarea.value.trim() && textarea.value.trim() !== question) {
          say("Im Eingabefeld steht schon Text. Bitte zuerst leeren, dann erneut klicken.", true);
          return;
        }
        startFromRequest(question);
      });
      note.append(label, " ", button);
      content.after(note);
    }

    const log = document.getElementById("chat-log");
    if (log) {
      let pending = 0;
      const scan = () => {
        pending = 0;
        for (const article of log.querySelectorAll(".chat-message-assistant")) {
          addRefusalHint(article);
        }
      };
      scan();
      new MutationObserver(() => {
        if (!pending) {
          pending = window.setTimeout(scan, 300);
        }
      }).observe(log, { childList: true, subtree: true, attributes: true, attributeFilter: ["data-status"] });
    }

    MultiGPT.musicMode = {
      isActive: () => toggle.checked,
      label: () => (modelSelect ? modelSelect.selectedOptions[0]?.textContent || "Musik" : "Musik"),
      // false = nicht senden (fehlender Liedtext usw.).
      beforeSend(text) {
        if (!toggle.checked) {
          // Songwunsch an ein Chatmodell: erst den Hinweis zeigen (wie bei Bildern).
          updateHint();
          if (!hint.hidden) {
            say("Songwunsch erkannt: Bitte wählen, ob das Musikmodell den Song erzeugen soll.");
            useButton.focus();
            return false;
          }
          return true;
        }
        if (!text.trim()) {
          say("Bitte den Song im Eingabefeld beschreiben (Stil, Stimme, Instrumente, Tempo).", true);
          return false;
        }
        if ((MultiGPT.attachments?.count() ?? 0) > 0) {
          say("Im Modus „Musik“ lassen sich keine Dateien anhängen.", true);
          return false;
        }
        // Leerer Liedtext: der Server übernimmt Text und Seed des letzten Songs im Chat.
        const hasSong = Boolean(document.querySelector("#chat-log .music-card"));
        if (!instrumental.checked && !lyrics.value.trim() && !hasSong) {
          say("Bitte einen Liedtext eintragen, „Liedtext erfinden“ wählen oder „Instrumental“ ankreuzen.", true);
          lyrics.focus();
          return false;
        }
        return true;
      },
      extend(payload) {
        if (!toggle.checked) {
          return payload;
        }
        const result = { content: payload.content, model: payload.model };
        if (payload.leaf) {
          result.leaf = payload.leaf;
        }
        result.music = {
          duration_sec: Number(duration.value),
          instrumental: instrumental.checked,
        };
        if (!instrumental.checked) {
          result.music.lyrics = lyrics.value;
        }
        if (seed.value.trim()) {
          result.music.seed = Number(seed.value);
        }
        if (modelSelect?.value) {
          result.music.model = Number(modelSelect.value);
        }
        return result;
      },
      // Nach dem Senden: nur den Seed leeren (der Liedtext bleibt für Abwandlungen stehen).
      sent() {
        seed.value = "";
      },
    };
    updateLyricsBox();
    setActive(false);
  });
})();
