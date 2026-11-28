// MultiGPT – Einstellungen › Audio: Mikrofon wählen, Pegeltest, Probeaufnahme.
//
// - Mikrofon: Liste des Browsers (Namen erst nach Freigabe); die Wahl gilt je Browser
//   (MultiGPT.audio.storeDevice) und wird sofort übernommen, ohne „Speichern“.
// - Pegeltest: Live-Pegel in dBFS über einen AnalyserNode, bis zum zweiten Druck.
// - Probeaufnahme: 5 s, dann dieselbe Stilleprüfung wie im Chat (Werte aus dem Formular, auch
//   ungespeichert) und, wenn sie besteht, die Erkennung mit den gespeicherten Einstellungen;
//   der erkannte Text wird nur angezeigt.
"use strict";

(() => {
  const box = document.getElementById("audio-test");
  const tools = window.MultiGPT?.audio;
  if (!box || !tools) {
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia || typeof window.MediaRecorder === "undefined") {
    box.hidden = false;
    box.querySelectorAll("button, select").forEach((el) => {
      el.disabled = true;
    });
    document.getElementById("audio-test-status").textContent = window.isSecureContext
      ? "Dieser Browser kann keine Aufnahmen machen."
      : "Das Mikrofon braucht eine sichere Verbindung (https).";
    return;
  }
  box.hidden = false;

  const select = document.getElementById("mic-device");
  const listButton = document.getElementById("mic-list");
  const levelButton = document.getElementById("mic-test-level");
  const recordButton = document.getElementById("mic-test-record");
  const meter = document.getElementById("mic-level");
  const levelText = document.getElementById("mic-level-text");
  const status = document.getElementById("audio-test-status");
  const result = document.getElementById("audio-test-result");
  const checkBox = document.getElementById("id_speech-silence_check");
  const levelSelect = document.getElementById("id_speech-min_level_db");
  const RECORD_SECONDS = 5;
  const TYPES = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"];

  let stream = null;
  let context = null;
  let frame = 0;

  const say = (text, bad = false) => {
    status.textContent = text;
    status.classList.toggle("is-error", bad);
  };

  const settings = () => ({
    check: checkBox ? checkBox.checked : true,
    minDb: Number(levelSelect?.value) || -45,
    minSeconds: 0.8,
  });

  function micError(error) {
    const name = error?.name;
    if (name === "NotAllowedError" || name === "SecurityError") {
      return "Der Zugriff auf das Mikrofon wurde nicht erlaubt. Bitte im Browser freigeben.";
    }
    if (name === "NotFoundError") {
      return "Es wurde kein Mikrofon gefunden.";
    }
    return "Das Mikrofon lässt sich nicht öffnen.";
  }

  async function fillDevices() {
    const chosen = tools.storedDevice();
    let mics = [];
    try {
      mics = await tools.microphones();
    } catch {
      mics = [];
    }
    select.replaceChildren(new Option("Systemstandard", ""));
    mics.forEach((mic, index) => {
      select.add(new Option(mic.label || `Mikrofon ${index + 1}`, mic.deviceId));
    });
    if (chosen && !mics.some((m) => m.deviceId === chosen)) {
      // Gewähltes Gerät gerade nicht da oder Namen noch nicht freigegeben: Wahl behalten.
      select.add(new Option("gewähltes Mikrofon (nicht verbunden)", chosen));
    }
    select.value = chosen;
    listButton.hidden = mics.some((m) => m.label);
  }

  function stopLevel() {
    window.cancelAnimationFrame(frame);
    frame = 0;
    stream?.getTracks().forEach((t) => t.stop());
    stream = null;
    context?.close().catch(() => {});
    context = null;
    levelButton.textContent = "Pegeltest starten";
    levelButton.setAttribute("aria-pressed", "false");
  }

  function showLevel(db) {
    meter.value = Math.max(-80, db);
    levelText.textContent = db <= -100 ? "Stille" : `${Math.round(db)} dB`;
    meter.low = settings().minDb;
  }

  async function startLevel() {
    try {
      const opened = await tools.openMic();
      stream = opened.stream;
    } catch (error) {
      say(micError(error), true);
      return;
    }
    await fillDevices();
    context = new AudioContext();
    const analyser = context.createAnalyser();
    analyser.fftSize = 2048;
    context.createMediaStreamSource(stream).connect(analyser);
    const buffer = new Float32Array(analyser.fftSize);
    let peak = -100;
    let lastSaid = 0;
    const loop = (now) => {
      analyser.getFloatTimeDomainData(buffer);
      const db = tools.levelDb(buffer);
      peak = Math.max(db, peak - 0.5); // langsam abfallende Spitze
      showLevel(peak);
      if (now - lastSaid > 1500) {
        lastSaid = now;
        const need = settings().minDb;
        say(
          peak >= need
            ? `Pegel reicht (${Math.round(peak)} dB, nötig ${need} dB). Zum Prüfen normal sprechen.`
            : `Zu leise (${Math.round(peak)} dB, nötig ${need} dB). Mikrofon näher oder lauter stellen.`,
          peak < need,
        );
      }
      frame = window.requestAnimationFrame(loop);
    };
    frame = window.requestAnimationFrame(loop);
    levelButton.textContent = "Pegeltest beenden";
    levelButton.setAttribute("aria-pressed", "true");
  }

  function addResult(term, value) {
    const dt = document.createElement("dt");
    dt.textContent = term;
    const dd = document.createElement("dd");
    dd.textContent = value;
    result.append(dt, dd);
  }

  async function transcribe(wav, seconds) {
    const body = new FormData();
    body.append("file", wav, "probe.wav");
    body.append("duration", seconds.toFixed(2));
    const response = await fetch(box.dataset.apiTranscribe, {
      method: "POST",
      credentials: "same-origin",
      headers: { Accept: "application/json", "X-CSRFToken": window.MultiGPT.csrfToken() },
      body,
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.error || `Die Erkennung meldet Fehler ${response.status}.`);
    }
    return data;
  }

  async function record() {
    stopLevel();
    let opened;
    try {
      opened = await tools.openMic();
    } catch (error) {
      say(micError(error), true);
      return;
    }
    await fillDevices();
    const type = TYPES.find((t) => window.MediaRecorder.isTypeSupported?.(t));
    const recorder = type ? new MediaRecorder(opened.stream, { mimeType: type }) : new MediaRecorder(opened.stream);
    const chunks = [];
    recorder.addEventListener("dataavailable", (e) => e.data?.size && chunks.push(e.data));
    const stopped = new Promise((resolve) => recorder.addEventListener("stop", resolve, { once: true }));
    recordButton.disabled = true;
    levelButton.disabled = true;
    result.hidden = true;
    result.replaceChildren();
    recorder.start();
    for (let left = RECORD_SECONDS; left > 0; left -= 1) {
      say(`Aufnahme läuft – bitte einen Satz sprechen (noch ${left} s).`);
      await new Promise((r) => window.setTimeout(r, 1000));
    }
    recorder.stop();
    await stopped;
    opened.stream.getTracks().forEach((t) => t.stop());
    try {
      const blob = new Blob(chunks, { type: recorder.mimeType || type || "audio/webm" });
      const measured = await tools.toWav(blob);
      if (!measured) {
        say("Die Aufnahme ließ sich nicht auswerten.", true);
        return;
      }
      const label = select.selectedOptions[0]?.textContent || "Systemstandard";
      addResult("Mikrofon", opened.fallback ? `Systemstandard (gewähltes fehlt)` : label);
      addResult("Länge", `${measured.seconds.toFixed(1).replace(".", ",")} s`);
      addResult("Lautestes Stück", `${Math.round(measured.loudestDb)} dB (nötig ${settings().minDb} dB)`);
      showLevel(measured.loudestDb);
      result.hidden = false;
      const problem = tools.silenceProblem(measured, { ...settings(), check: true });
      if (problem) {
        addResult("Erkannt", "– (nicht gesendet)");
        say(problem, true);
        return;
      }
      say("Text wird erkannt …");
      const data = await transcribe(measured.blob, measured.seconds);
      addResult("Erkannt", String(data.text || "").trim() || "(nichts)");
      if (data.model) {
        addResult("Modell", String(data.model));
      }
      say("Probeaufnahme fertig. Stimmt der erkannte Text, passt die Einstellung.");
    } catch (error) {
      say(error instanceof TypeError ? "Der Server ist nicht erreichbar." : error.message, true);
    } finally {
      recordButton.disabled = false;
      levelButton.disabled = false;
    }
  }

  select.addEventListener("change", () => {
    tools.storeDevice(select.value);
    say(select.value ? "Mikrofon gewählt (gilt in diesem Browser)." : "Es gilt das Standardgerät des Systems.");
    if (stream) {
      stopLevel();
      startLevel();
    }
  });
  listButton.addEventListener("click", async () => {
    try {
      const opened = await tools.openMic();
      opened.stream.getTracks().forEach((t) => t.stop());
      await fillDevices();
      say("Mikrofone geladen.");
    } catch (error) {
      say(micError(error), true);
    }
  });
  levelButton.addEventListener("click", () => (stream ? stopLevel() : startLevel()));
  recordButton.addEventListener("click", record);
  levelSelect?.addEventListener("change", () => showLevel(Number(meter.value)));
  navigator.mediaDevices.addEventListener?.("devicechange", fillDevices);
  window.addEventListener("pagehide", stopLevel);
  fillDevices();
})();
