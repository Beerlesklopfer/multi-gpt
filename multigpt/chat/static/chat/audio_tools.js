// MultiGPT – Werkzeuge für Aufnahmen (Chat: speech.js, Einstellungen: settings_audio.js).
//
// - openMic(): Mikrofon öffnen, mit dem in diesem Browser gewählten Gerät (localStorage);
//   gibt es das Gerät nicht mehr, nimmt es den Systemstandard.
// - toWav(blob): Aufnahme (webm/ogg/mp4) in WAV 16 kHz mono wandeln (Eliezer liest nur WAV) und
//   dabei messen: Länge und Pegel der lautesten 300 ms in dBFS. Scheitert das Umwandeln: null.
// - Gerätewahl je Browser, weil Geräte-IDs nur in diesem Browser für diese Adresse gelten.
"use strict";

(() => {
  const MultiGPT = (window.MultiGPT = window.MultiGPT || {});
  const DEVICE_KEY = "multigpt.micDevice";
  const WAV_RATE = 16000;
  const WINDOW_SECONDS = 0.3;
  const FLOOR_DB = -100;

  function storedDevice() {
    try {
      return window.localStorage.getItem(DEVICE_KEY) || "";
    } catch {
      return "";
    }
  }

  function storeDevice(id) {
    try {
      if (id) {
        window.localStorage.setItem(DEVICE_KEY, id);
      } else {
        window.localStorage.removeItem(DEVICE_KEY);
      }
    } catch {
      // Ohne Speicher gilt der Systemstandard.
    }
  }

  // Mikrofon öffnen; Fehler (NotAllowedError usw.) gehen an den Aufrufer.
  async function openMic() {
    const id = storedDevice();
    if (id) {
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: { deviceId: { exact: id } } });
        return { stream, fallback: false };
      } catch (error) {
        if (error?.name !== "OverconstrainedError" && error?.name !== "NotFoundError") {
          throw error;
        }
        // Gewähltes Gerät fehlt (abgesteckt): Systemstandard.
      }
    }
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    return { stream, fallback: Boolean(id) };
  }

  async function microphones() {
    const devices = await navigator.mediaDevices.enumerateDevices();
    return devices.filter((d) => d.kind === "audioinput" && d.deviceId && d.deviceId !== "default");
  }

  function dbOf(sumSquares, count) {
    if (!count || sumSquares <= 0) {
      return FLOOR_DB;
    }
    return Math.max(FLOOR_DB, 10 * Math.log10(sumSquares / count));
  }

  // Pegel (dBFS) des lautesten Fensters von 300 ms; kürzere Aufnahmen: das Ganze.
  function loudestDb(samples, rate = WAV_RATE) {
    const size = Math.max(1, Math.min(samples.length, Math.round(rate * WINDOW_SECONDS)));
    let sum = 0;
    for (let i = 0; i < size; i += 1) {
      sum += samples[i] * samples[i];
    }
    let best = sum;
    for (let i = size; i < samples.length; i += 1) {
      sum += samples[i] * samples[i] - samples[i - size] * samples[i - size];
      if (sum > best) {
        best = sum;
      }
    }
    return dbOf(best, size);
  }

  // Momentanpegel (dBFS) eines Puffers, z. B. aus einem AnalyserNode (Pegelanzeige).
  function levelDb(samples) {
    let sum = 0;
    for (let i = 0; i < samples.length; i += 1) {
      sum += samples[i] * samples[i];
    }
    return dbOf(sum, samples.length);
  }

  function encodeWav(samples, rate = WAV_RATE) {
    const view = new DataView(new ArrayBuffer(44 + samples.length * 2));
    const text = (offset, value) => {
      for (let i = 0; i < value.length; i += 1) {
        view.setUint8(offset + i, value.charCodeAt(i));
      }
    };
    text(0, "RIFF");
    view.setUint32(4, 36 + samples.length * 2, true);
    text(8, "WAVEfmt ");
    view.setUint32(16, 16, true); // Größe des fmt-Blocks
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, 1, true); // mono
    view.setUint32(24, rate, true);
    view.setUint32(28, rate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    text(36, "data");
    view.setUint32(40, samples.length * 2, true);
    samples.forEach((sample, index) => {
      const value = Math.max(-1, Math.min(1, sample));
      view.setInt16(44 + index * 2, value * 0x7fff, true);
    });
    return new Blob([view], { type: "audio/wav" });
  }

  // Browser nehmen webm oder ogg auf, Eliezer liest nur WAV. 16 kHz mono reichen für Sprache
  // (rund 2 MB je Minute) und jeder Anbieter versteht es.
  async function toWav(blob) {
    try {
      const decoder = new OfflineAudioContext(1, 1, WAV_RATE);
      const decoded = await decoder.decodeAudioData(await blob.arrayBuffer());
      const mixer = new OfflineAudioContext(1, Math.max(1, Math.ceil(decoded.duration * WAV_RATE)), WAV_RATE);
      const source = mixer.createBufferSource();
      source.buffer = decoded;
      source.connect(mixer.destination);
      source.start();
      const samples = (await mixer.startRendering()).getChannelData(0);
      return {
        blob: encodeWav(samples),
        seconds: samples.length / WAV_RATE,
        loudestDb: loudestDb(samples),
      };
    } catch {
      return null;
    }
  }

  // Stilleprüfung: Text des Hinweises oder "" (in Ordnung). settings: {check, minDb, minSeconds}.
  function silenceProblem(measured, settings) {
    if (!settings?.check || !measured) {
      return "";
    }
    const db = Math.round(measured.loudestDb);
    if (measured.seconds < settings.minSeconds) {
      return "Die Aufnahme ist zu kurz. Bitte nach dem Start kurz warten und dann sprechen.";
    }
    if (measured.loudestDb < settings.minDb) {
      return (
        `Keine Sprache erkannt (Pegel ${db} dB, nötig ${settings.minDb} dB). ` +
        "Bitte Mikrofon prüfen – Einstellungen › Audio zeigt den Pegel."
      );
    }
    return "";
  }

  MultiGPT.audio = {
    WAV_RATE,
    storedDevice,
    storeDevice,
    openMic,
    microphones,
    loudestDb,
    levelDb,
    encodeWav,
    toWav,
    silenceProblem,
  };
})();
