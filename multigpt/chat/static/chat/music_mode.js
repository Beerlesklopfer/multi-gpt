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

    MultiGPT.musicMode = {
      isActive: () => toggle.checked,
      label: () => (modelSelect ? modelSelect.selectedOptions[0]?.textContent || "Musik" : "Musik"),
      // false = nicht senden (fehlender Liedtext usw.).
      beforeSend(text) {
        if (!toggle.checked) {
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
        if (!instrumental.checked && !lyrics.value.trim()) {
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
