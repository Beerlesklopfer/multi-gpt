// MultiGPT – Chatansicht (M3-05): Modellauswahl, Senden, Streaming, Abbrechen,
// Neu erzeugen, neuer Chat, Werkzeugaufrufe mit Rückfrage (M4a-06), Bearbeiten,
// Versionen „‹ i/n ›“ und Kopieren an den Nachrichten.
// Kein Inline-JS, keine externen Ressourcen.
//
// Sicherheit (Plan 9): Nutzertext wird ausschließlich als Text eingesetzt
// (textContent), Modelltext nur über markdown.js (marked -> DOMPurify).
// Werkzeugargumente und -ergebnisse sind nicht vertrauenswürdig: nur textContent,
// nie Markdown oder HTML. Ebenso Titel und URLs der Web-Quellen (M8): Titel nur
// als Text, verlinkt werden nur http(s)-URLs.
"use strict";

(() => {
  const STORAGE_KEY = "multigpt.lastModel";
  const WEB_SEARCH_KEY = "multigpt.webSearch";
  const TITLE_MAX = 60;
  const RESULT_DISPLAY_CHARS = 4000;

  // Status eines Werkzeugaufrufs -> [Symbol, Text]; wie templatetags/tool_tags.py.
  const TOOL_STATUS = {
    awaiting_confirmation: ["?", "wartet auf Bestätigung"],
    running: ["\u21bb", "läuft"],
    ok: ["\u2713", "erfolgreich"],
    error: ["\u2717", "Fehler"],
    timeout: ["\u29d7", "Zeitüberschreitung"],
    rejected: ["\u2298", "abgelehnt"],
    interrupted: ["\u2717", "unterbrochen"],
  };

  // --- Hilfen ----------------------------------------------------------------

  const { csrfToken, errorMessage, fillTemplate } = window.MultiGPT;
  const markdown = window.MultiGPT.markdown;

  function storageGet(key) {
    try {
      return window.localStorage.getItem(key);
    } catch {
      return null;
    }
  }

  function storageSet(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch {
      // Privater Modus o. Ä.: Auswahl wird dann eben nicht gemerkt.
    }
  }

  function postJson(url, payload, signal, accept = "application/json") {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        Accept: accept,
        "X-CSRFToken": csrfToken(),
      },
      body: JSON.stringify(payload),
      signal,
    });
  }

  // Vorschau des Titels für die Seitenleiste; maßgeblich ist titles.py auf dem
  // Server (gleiche Regeln: erste Zeile ohne Markdown-Zeichen, Codeblöcke übersprungen).
  function cleanLine(line) {
    return line
      .replace(/[\x00-\x1f\x7f]/g, " ")
      .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/^\s*(?:#{1,6}\s+|>\s*|[-*+]\s+(?:\[[ xX]\]\s+)?|\d{1,3}[.)]\s+)+/, "")
      .replace(/<\/?[A-Za-z][^>]*>/g, "")
      .replace(/\*+|~~|`+|(?<!\w)_+|_+(?!\w)/g, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  function titleFrom(text) {
    let inFence = false;
    let fallback = "";
    let line = "";
    for (const raw of text.split(/\r\n|\r|\n/)) {
      if (/^\s*(```|~~~)/.test(raw)) {
        inFence = !inFence;
        continue;
      }
      if (inFence) {
        fallback = fallback || cleanLine(raw);
        continue;
      }
      line = cleanLine(raw);
      if (line) {
        break;
      }
    }
    line = line || fallback;
    return line.length > TITLE_MAX ? `${line.slice(0, TITLE_MAX - 1).trimEnd()}\u2026` : line;
  }

  function formatDuration(ms) {
    if (typeof ms !== "number" || !Number.isFinite(ms)) {
      return "";
    }
    const value = Math.max(0, Math.round(ms));
    if (value < 1000) {
      return `${value} ms`;
    }
    if (value < 60000) {
      return `${(value / 1000).toFixed(1).replace(".", ",")} s`;
    }
    const seconds = Math.round(value / 1000);
    return `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
  }

  function formatArguments(args) {
    try {
      return JSON.stringify(args ?? {}, null, 2);
    } catch {
      return String(args);
    }
  }

  // --- SSE aus einem fetch-Stream lesen -----------------------------------------

  function parseEventBlock(block) {
    let event = "message";
    const data = [];
    for (const line of block.split("\n")) {
      if (!line || line.startsWith(":")) {
        continue; // Leerzeile oder Kommentar (Keep-alive)
      }
      const colon = line.indexOf(":");
      const field = colon === -1 ? line : line.slice(0, colon);
      let value = colon === -1 ? "" : line.slice(colon + 1);
      if (value.startsWith(" ")) {
        value = value.slice(1);
      }
      if (field === "event") {
        event = value;
      } else if (field === "data") {
        data.push(value);
      }
    }
    if (!data.length) {
      return null;
    }
    let payload = null;
    try {
      payload = JSON.parse(data.join("\n"));
    } catch {
      payload = null;
    }
    return { event, data: payload || {} };
  }

  // Liefert {event, data}-Objekte. Events sind durch eine Leerzeile getrennt.
  async function* readEvents(response) {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let finished = false;
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) {
          finished = true;
          buffer += decoder.decode();
        } else {
          buffer += decoder.decode(value, { stream: true });
        }
        // Zeilenenden vereinheitlichen; ein "\r" am Pufferende kann zu
        // einem "\r\n" im nächsten Stück gehören und wartet deshalb.
        const keepCr = !finished && buffer.endsWith("\r");
        if (keepCr) {
          buffer = buffer.slice(0, -1);
        }
        buffer = buffer.replace(/\r\n?/g, "\n");
        let boundary;
        while ((boundary = buffer.indexOf("\n\n")) !== -1) {
          const block = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          const parsed = parseEventBlock(block);
          if (parsed) {
            yield parsed;
          }
        }
        if (keepCr) {
          buffer += "\r";
        }
        if (finished) {
          const parsed = buffer.trim() ? parseEventBlock(buffer) : null;
          if (parsed) {
            yield parsed;
          }
          return;
        }
      }
    } finally {
      if (!finished) {
        reader.cancel().catch(() => {});
      }
    }
  }

  // --- Seite -------------------------------------------------------------------

  document.addEventListener("DOMContentLoaded", () => {
    const chat = document.getElementById("chat");
    if (!chat) {
      return;
    }
    const history = document.getElementById("chat-history");
    const log = document.getElementById("chat-log");
    const emptyState = document.getElementById("chat-empty");
    const statusLine = document.getElementById("chat-status");
    const form = document.getElementById("chat-form");
    const modelSelect = document.getElementById("model-select");
    const textarea = document.getElementById("message-input");
    const sendButton = document.getElementById("send-button");
    const newChatButton = document.getElementById("new-chat-button");
    // Mitscrollen nur, solange der Nutzer unten ist; sonst Knopf „↓ Neueste“.
    const follow = window.MultiGPT.scrollFollow(history, {
      button: document.getElementById("scroll-latest"),
    });

    const urls = {
      conversations: chat.dataset.apiConversations,
      models: chat.dataset.apiModels,
      messagesTemplate: chat.dataset.apiMessagesTemplate,
      detailTemplate: chat.dataset.apiDetailTemplate,
      conversationTemplate: chat.dataset.conversationUrlTemplate,
      mcpServers: chat.dataset.apiMcpServers,
      toolConfirmTemplate: chat.dataset.apiToolConfirmTemplate,
      branchTemplate: chat.dataset.apiBranchTemplate,
      messageDeleteTemplate: chat.dataset.apiMessageDeleteTemplate,
      fragmentTemplate: chat.dataset.messagesFragmentTemplate,
    };
    let conversationId = chat.dataset.conversationId || null;
    let controller = null; // AbortController des laufenden Streams
    let modelsReady = false;
    let mcpServers = []; // [{id, name, default_enabled}] aus /api/mcp-servers/

    // --- Anzeige ---

    // level: false/"info", true/"error" oder "warning" (Hinweis, kein Fehler).
    function setStatus(text, level = false) {
      // Fehler und Warnungen lassen sich mit „×“ schließen (app.js, writeStatus).
      const closable = level === true || level === "error" || level === "warning";
      if (window.MultiGPT?.writeStatus) {
        window.MultiGPT.writeStatus(statusLine, text, closable);
      } else {
        statusLine.textContent = text;
      }
      statusLine.classList.toggle("is-error", Boolean(text) && (level === true || level === "error"));
      statusLine.classList.toggle("is-warning", Boolean(text) && level === "warning");
    }

    function isNearBottom() {
      return follow.nearBottom();
    }

    // Ans Ende springen und wieder mitscrollen (eigene Aktion des Nutzers).
    function scrollToBottom() {
      follow.jump();
    }

    function messageElements() {
      return Array.from(log.querySelectorAll(".chat-message")).filter((el) => !el.hidden);
    }

    function appendMessage(role, author, text) {
      const article = document.createElement("article");
      article.className = `chat-message chat-message-${role}`;
      article.dataset.role = role;
      const heading = document.createElement("h2");
      heading.className = "chat-message-author";
      heading.textContent = author;
      const content = document.createElement("div");
      content.className = "chat-message-content";
      content.textContent = text;
      article.append(heading, content);
      log.append(article);
      if (emptyState) {
        emptyState.hidden = true;
      }
      return article;
    }

    // Technische Details unter der Fehlerzeile (wie chat/_error_detail.html; der Server
    // liefert sie nur dem Besitzer des Chats, sonst fehlt "detail").
    const DETAIL_LABELS = [
      ["status", "Status"],
      ["type", "Art"],
      ["provider", "Anbieter"],
      ["model", "Modell"],
      ["size", "Anfrage"],
      ["attempts", "Versuche"],
      ["tools", "Werkzeuge"],
      ["web_search", "Websuche"],
      ["at", "Zeit"],
      ["excerpt", "Meldung des Anbieters"],
    ];

    function detailRows(detail) {
      const values = {};
      for (const key of ["status", "type", "provider", "model", "excerpt"]) {
        if (detail[key]) {
          values[key] = String(detail[key]);
        }
      }
      const estimate = detail.prompt_tokens_est;
      const context = detail.context_length;
      if (estimate && context) {
        values.size = `ca. ${estimate.toLocaleString("de-DE")} von ${context.toLocaleString("de-DE")} Tokens Kontext`;
      } else if (estimate) {
        values.size = `ca. ${estimate.toLocaleString("de-DE")} Tokens`;
      }
      if (detail.attempt) {
        values.attempts = `${detail.attempt}${detail.retries ? ` (${detail.retries} Wiederholung)` : ""}`;
      }
      if (detail.tools) {
        values.tools = String(detail.tools);
      }
      if ("web_search" in detail) {
        values.web_search = detail.web_search ? "an" : "aus";
      }
      if (detail.at) {
        values.at = String(detail.at).replace("T", " ").slice(0, 19);
      }
      return DETAIL_LABELS.filter(([key]) => key in values).map(([key, label]) => [label, values[key]]);
    }

    function appendErrorDetail(article, detail) {
      if (!detail || typeof detail !== "object") {
        return;
      }
      const rows = detailRows(detail);
      if (!rows.length) {
        return;
      }
      const box = document.createElement("details");
      box.className = "chat-error-detail";
      box.append(node("summary", "", "Technische Details"));
      const list = node("dl", "chat-error-detail-list");
      for (const [label, value] of rows) {
        list.append(node("dt", "", label), node("dd", "", value));
      }
      const copy = node("button", "button", "Details kopieren");
      copy.type = "button";
      copy.setAttribute("data-copy-error-detail", "");
      box.append(list, copy);
      article.append(box);
    }

    async function copyErrorDetail(article, button) {
      const rows = [...article.querySelectorAll(".chat-error-detail-list dt")].map(
        (dt) => `${dt.textContent}: ${dt.nextElementSibling?.textContent ?? ""}`,
      );
      const errorLine = article.querySelector(".chat-message-status")?.textContent ?? "";
      try {
        if (!markdown?.copyText) {
          throw new Error("unavailable");
        }
        await markdown.copyText([errorLine, ...rows].join("\n"));
        button.classList.add("is-done");
        window.setTimeout(() => button.classList.remove("is-done"), 2000);
        setStatus("Details kopiert.");
      } catch {
        setStatus("Kopieren ist fehlgeschlagen.", true);
      }
    }

    function setMessageStatus(article, status, errorText, detail) {
      article.dataset.status = status;
      article.querySelector(".chat-message-status")?.remove();
      article.querySelector(".chat-error-detail")?.remove();
      if (status !== "aborted" && status !== "error") {
        return;
      }
      const note = document.createElement("p");
      note.className = `chat-message-status chat-message-status-${status}`;
      const label = status === "aborted" ? "Abgebrochen" : "Fehler";
      note.textContent = `${label}${errorText ? `: ${errorText}` : ""}`;
      article.append(note);
      if (status === "error") {
        appendErrorDetail(article, detail);
      }
    }

    // --- Quellen unter der laufenden Antwort (M8) ---
    // Aufbau, Kopierknöpfe und Kurzbeleg in citations.js (wie chat/_sources.html);
    // jedes Event "sources" ersetzt die Liste.

    function renderSources(article, sources) {
      window.MultiGPT.sources?.render(article, sources);
    }

    // --- Werkzeugaufrufe (M4a-06) ---
    // Aufbau wie chat/_tool_call.html und chat/_tool_confirm.html.

    function node(tag, className, text) {
      const element = document.createElement(tag);
      if (className) {
        element.className = className;
      }
      if (text !== undefined) {
        element.textContent = text;
      }
      return element;
    }

    function toolList(article) {
      let list = article.querySelector(".tool-calls");
      if (!list) {
        list = node("ol", "tool-calls");
        list.setAttribute("aria-label", "Werkzeugaufrufe");
        article.insertBefore(list, article.querySelector(".chat-message-content"));
      }
      return list;
    }

    function toolRow(article, id) {
      return article.querySelector(`.tool-call-item[data-tool-call-id="${CSS.escape(String(id))}"]`);
    }

    function toolName(row) {
      return row.querySelector(".tool-call-name")?.textContent || "Werkzeug";
    }

    function setToolStatus(row, status, durationMs) {
      const [icon, label] = TOOL_STATUS[status] || ["•", status];
      row.dataset.status = status;
      row.querySelector(".tool-call-icon").textContent = icon;
      row.querySelector(".tool-call-status").textContent = label;
      if (durationMs !== undefined) {
        row.querySelector(".tool-call-duration").textContent = formatDuration(durationMs);
      }
    }

    function buildToolRow(data) {
      const row = node("li", "tool-call-item");
      row.dataset.toolCallId = String(data.id);
      const details = node("details", "tool-call");
      const summary = node("summary", "tool-call-summary");
      const icon = node("span", "tool-call-icon");
      icon.setAttribute("aria-hidden", "true");
      const title = node("span", "tool-call-title", "Werkzeug ");
      title.append(
        node("span", "tool-call-name", String(data.tool ?? "")),
        " ",
        node("span", "tool-call-server", `(${data.server || "Server entfernt"})`),
      );
      // Leerzeichen zwischen den Teilen wie im Template (Vorlesen, Kopieren).
      summary.append(
        icon,
        " ",
        title,
        " ",
        node("span", "tool-call-status"),
        " ",
        node("span", "tool-call-duration"),
      );
      const body = node("div", "tool-call-body");
      const output = node("div", "tool-call-output");
      output.hidden = true;
      const truncated = node(
        "p",
        "hint tool-call-truncated",
        `Ergebnis gekürzt angezeigt (höchstens ${RESULT_DISPLAY_CHARS} Zeichen).`,
      );
      truncated.hidden = true;
      const attachments = node("ul", "tool-call-attachments");
      attachments.hidden = true;
      output.append(
        node("p", "tool-call-label", "Ergebnis"),
        node("pre", "tool-call-result"),
        truncated,
        attachments,
      );
      body.append(
        node("p", "tool-call-label", "Argumente"),
        node("pre", "tool-call-arguments", formatArguments(data.arguments)),
        output,
      );
      details.append(summary, body);
      row.append(details);
      return row;
    }

    // Event tool_call: Zeile anlegen oder (Fortsetzung nach Rückfrage) aktualisieren.
    function upsertToolCall(article, data) {
      if (data.id == null) {
        return;
      }
      let row = toolRow(article, data.id);
      if (!row) {
        row = buildToolRow(data);
        toolList(article).append(row);
      }
      const status = typeof data.status === "string" ? data.status : "running";
      setToolStatus(row, status);
      if (status === "running") {
        row.querySelector(".tool-call-actions")?.remove();
        setStatus(`Werkzeug „${toolName(row)}“ wird ausgeführt …`);
      } else if (status === "awaiting_confirmation") {
        row.querySelector(".tool-call").open = true;
      }
    }

    // Event tool_result: Status, Dauer, Ergebnis (als Text, gekürzt) und Anhänge.
    function applyToolResult(article, data) {
      const row = data.id == null ? null : toolRow(article, data.id);
      if (!row) {
        return;
      }
      const status = typeof data.status === "string" ? data.status : "ok";
      // Abgelehnte Aufrufe liefen nie: keine Dauer (wie nach dem Neuladen).
      setToolStatus(row, status, status === "rejected" ? null : data.duration_ms);
      row.querySelector(".tool-call-actions")?.remove();
      const output = row.querySelector(".tool-call-output");
      const text = typeof data.result === "string" ? data.result : "";
      row.querySelector(".tool-call-result").textContent =
        text.length > RESULT_DISPLAY_CHARS ? `${text.slice(0, RESULT_DISPLAY_CHARS)}…` : text;
      row.querySelector(".tool-call-truncated").hidden = text.length < RESULT_DISPLAY_CHARS;
      const ids = Array.isArray(data.attachment_ids) ? data.attachment_ids : [];
      const list = row.querySelector(".tool-call-attachments");
      const shown = Array.isArray(data.attachments) ? data.attachments : [];
      if (shown.length && window.MultiGPT.attachments?.showToolAttachments) {
        // Erzeugte Bilder und PDFs sofort zeigen (Name, Vorschau, Großansicht).
        window.MultiGPT.attachments.showToolAttachments(list, shown);
      } else {
        list.replaceChildren(
          ...ids.map((id) => node("li", "", `Anhang #${Number(id)} (Anzeige folgt)`)),
        );
        list.hidden = !ids.length;
      }
      output.hidden = !text && !ids.length && status === "rejected";
      const duration = formatDuration(data.duration_ms);
      setStatus(
        `Werkzeug „${toolName(row)}“: ${TOOL_STATUS[status]?.[1] || status}${duration ? ` (${duration})` : ""}.`,
        status === "error" || status === "timeout",
      );
    }

    function pendingToolRows(article) {
      return Array.from(
        article.querySelectorAll('.tool-call-item[data-status="awaiting_confirmation"]'),
      );
    }

    function decisionButton(decision, id, name) {
      const approve = decision === "approve";
      const button = node(
        "button",
        `button button-small${approve ? " button-primary" : ""}`,
        approve ? "Ausführen" : "Ablehnen",
      );
      button.type = "button";
      button.dataset.toolDecision = decision;
      button.dataset.toolCallId = String(id);
      button.setAttribute("aria-pressed", "false");
      button.setAttribute("aria-label", `Werkzeug ${name} ${approve ? "ausführen" : "ablehnen"}`);
      return button;
    }

    function buildConfirmBox(article) {
      const box = node("div", "tool-confirm");
      box.setAttribute("role", "group");
      const titleId = `tool-confirm-title-${article.dataset.messageId || "neu"}`;
      box.setAttribute("aria-labelledby", titleId);
      const title = node("p", "tool-confirm-title");
      title.id = titleId;
      const icon = node("span", "", "⚠ ");
      icon.setAttribute("aria-hidden", "true");
      title.append(icon, "Bestätigung nötig");
      const actions = node("div", "tool-confirm-actions");
      const all = node("button", "button button-small button-primary", "Alle ausführen");
      all.type = "button";
      all.dataset.toolConfirmAll = "";
      const none = node("button", "button button-small", "Alle ablehnen");
      none.type = "button";
      none.dataset.toolRejectAll = "";
      actions.append(all, none);
      box.append(
        title,
        node(
          "p",
          "tool-confirm-text",
          "Das Modell möchte Werkzeuge ausführen, die etwas verändern oder Daten nach außen " +
            "senden können. Prüfe die Argumente und entscheide je Aufruf.",
        ),
        actions,
      );
      return box;
    }

    // Event confirmation_required: Knöpfe je Aufruf und für alle.
    function showConfirmation(article, ids) {
      for (const id of ids) {
        const row = toolRow(article, id);
        if (!row || row.querySelector(".tool-call-actions")) {
          continue;
        }
        setToolStatus(row, "awaiting_confirmation");
        row.querySelector(".tool-call").open = true;
        const actions = node("div", "tool-call-actions");
        actions.setAttribute("role", "group");
        actions.setAttribute("aria-label", `Werkzeug ${toolName(row)}: Entscheidung`);
        actions.append(
          decisionButton("approve", id, toolName(row)),
          decisionButton("reject", id, toolName(row)),
        );
        row.append(actions);
      }
      if (!article.querySelector(".tool-confirm")) {
        // Hinweis vor den Aufrufen, damit er vor den Knöpfen gelesen wird.
        article.insertBefore(buildConfirmBox(article), toolList(article));
      }
      refreshConfirmBox(article);
    }

    // Hinweis oben im sichtbaren Bereich zeigen, sonst bis ans Ende scrollen.
    // Liest der Nutzer weiter oben, bleibt die Ansicht stehen.
    function revealConfirmation(article) {
      const box = article.querySelector(".tool-confirm");
      if (!box || !follow.following()) {
        return;
      }
      scrollToBottom();
      const offset = box.getBoundingClientRect().top - history.getBoundingClientRect().top;
      if (offset < 0) {
        history.scrollTop += offset - 8;
      }
    }

    // "Alle …" nur bei mehreren offenen Aufrufen.
    function refreshConfirmBox(article) {
      const box = article.querySelector(".tool-confirm");
      if (!box) {
        return;
      }
      const several = pendingToolRows(article).length > 1;
      for (const button of box.querySelectorAll("[data-tool-confirm-all], [data-tool-reject-all]")) {
        button.hidden = !several;
      }
    }

    function setConfirmDisabled(article, disabled) {
      for (const button of article.querySelectorAll(
        "[data-tool-decision], [data-tool-confirm-all], [data-tool-reject-all]",
      )) {
        button.disabled = disabled;
      }
    }

    // Offene Rückfragen anderer Antworten verfallen, sobald eine neue Antwort
    // beginnt (der Server lehnt sie ab und bricht die Nachricht ab).
    function expireConfirmations(except) {
      for (const article of log.querySelectorAll('.chat-message[data-status="awaiting_confirmation"]')) {
        if (article === except) {
          continue;
        }
        for (const row of pendingToolRows(article)) {
          setToolStatus(row, "rejected");
          row.querySelector(".tool-call-actions")?.remove();
        }
        article.querySelector(".tool-confirm")?.remove();
        setMessageStatus(article, "aborted", "Rückfrage nicht beantwortet");
      }
    }

    // Laufende Zeilen nach Abbruch/Fehler nicht ewig "läuft" zeigen lassen.
    function interruptRunningTools(article) {
      for (const row of article.querySelectorAll('.tool-call-item[data-status="running"]')) {
        setToolStatus(row, "interrupted");
      }
    }

    const toolDecisions = new WeakMap(); // article -> Map(id -> decision)

    function decide(article, ids, decision) {
      let decisions = toolDecisions.get(article);
      if (!decisions) {
        decisions = new Map();
        toolDecisions.set(article, decisions);
      }
      for (const id of ids) {
        decisions.set(String(id), decision);
        const row = toolRow(article, id);
        for (const button of row?.querySelectorAll("[data-tool-decision]") || []) {
          button.setAttribute("aria-pressed", String(button.dataset.toolDecision === decision));
        }
      }
      const pending = pendingToolRows(article).map((row) => row.dataset.toolCallId);
      const open = pending.filter((id) => !decisions.has(id));
      if (open.length) {
        setStatus(`Entscheidung gespeichert. Noch offen: ${open.length} Werkzeugaufruf(e).`);
        return;
      }
      const payload = {};
      for (const id of pending) {
        payload[id] = decisions.get(id);
      }
      toolDecisions.delete(article);
      confirmTools(article, payload);
    }

    log.addEventListener("click", (event) => {
      const button = event.target.closest(
        "[data-tool-decision], [data-tool-confirm-all], [data-tool-reject-all]",
      );
      const article = button?.closest(".chat-message");
      if (!button || !article || button.disabled || !form) {
        return;
      }
      if (controller) {
        setStatus("Bitte warte, bis die laufende Antwort fertig ist.", true);
        return;
      }
      if (button.dataset.toolDecision) {
        decide(article, [button.dataset.toolCallId], button.dataset.toolDecision);
      } else {
        const ids = pendingToolRows(article).map((row) => row.dataset.toolCallId);
        decide(article, ids, button.hasAttribute("data-tool-confirm-all") ? "approve" : "reject");
      }
    });

    async function confirmTools(article, decisions) {
      if (controller || !conversationId) {
        return;
      }
      setConfirmDisabled(article, true);
      setStatus("Entscheidung wird gesendet …");
      await runStream({ decisions }, article, {
        url: fillTemplate(urls.toolConfirmTemplate, conversationId),
        continuation: true,
      });
    }

    // Leisten unter den Nachrichten (chat/_message_actions.html): Knöpfe je nach
    // Zustand freigeben. Bearbeiten und Neu erzeugen brauchen das Eingabefeld
    // (Schreibrecht und Modelle), Umschalten nur das Schreibrecht (Server).
    // Läuft ein Stream oder wartet ein Vergleich (compare.js) auf die Wahl?
    function isBusy() {
      return Boolean(controller) || Boolean(window.MultiGPT.compare?.pending());
    }

    function updateMessageActions() {
      const busy = isBusy();
      for (const bar of log.querySelectorAll("[data-message-actions]")) {
        const article = bar.closest(".chat-message");
        bar.hidden = article.classList.contains("is-editing");
        for (const button of bar.querySelectorAll("[data-version-target]")) {
          button.disabled = busy || !button.dataset.versionTarget;
        }
        for (const button of bar.querySelectorAll("[data-edit-message]")) {
          button.hidden = !form;
          button.disabled = busy || !modelsReady;
        }
        for (const button of bar.querySelectorAll("[data-regenerate-message]")) {
          button.hidden =
            !form || !article.dataset.messageId || article.dataset.status === "awaiting_confirmation";
          button.disabled = busy || !modelsReady;
        }
        for (const button of bar.querySelectorAll(
          "[data-delete-message], [data-delete-version], [data-delete-others]",
        )) {
          button.hidden = !article.dataset.messageId;
          button.disabled = busy;
        }
      }
    }

    function setStreaming(active) {
      chat.dataset.streaming = String(active);
      log.setAttribute("aria-busy", String(active));
      if (!sendButton) {
        return;
      }
      // Runder Knopf im Eingabefeld: Pfeil (Senden) bzw. Quadrat (Antwort stoppen).
      const label = active ? "Antwort stoppen" : "Senden";
      sendButton.dataset.state = active ? "stop" : "send";
      sendButton.setAttribute("aria-label", label);
      sendButton.title = label;
      updateSendButton();
      if (modelSelect) {
        modelSelect.disabled = active || !modelsReady;
      }
      const toolSwitches = document.getElementById("tool-servers");
      if (toolSwitches) {
        toolSwitches.disabled = active;
      }
      if (webSearchToggle) {
        webSearchToggle.disabled = active;
      }
      const collectionPicker = document.getElementById("collection-picker");
      if (collectionPicker) {
        collectionPicker.disabled = active;
      }
      updateMessageActions();
    }

    // Senden nur mit Text, Anhang oder laufender Aufnahme; Stoppen geht immer, solange etwas läuft.
    function updateSendButton() {
      if (!sendButton) {
        return;
      }
      const hasInput =
        Boolean(textarea?.value.trim()) ||
        (window.MultiGPT.attachments?.count() ?? 0) > 0 ||
        Boolean(window.MultiGPT.speech?.isActive(textarea));
      sendButton.disabled = !controller && (!modelsReady || !hasInput);
    }
    document.addEventListener("multigpt:mic", updateSendButton);

    function returnFocus() {
      const active = document.activeElement;
      if (!active || active === document.body || active === sendButton || !active.isConnected) {
        textarea?.focus();
      }
    }

    // --- Seitenleiste ---

    // Chat in der Seitenleiste eintragen bzw. nach oben holen (sidebar.js).
    function markSidebar(conv, text) {
      const sidebar = window.MultiGPT.sidebar;
      // Mit mir geteilter Chat (sharing.js): gehört nicht in die eigene Liste.
      if (!sidebar || window.MultiGPT.sharing?.isForeign()) {
        return;
      }
      const item = sidebar.upsertItem({ id: conv.id, url: conv.url, title: conv.title || "" });
      sidebar.markActive(conv.id);
      if (item && text && !item.dataset.title) {
        const title = titleFrom(text);
        if (title) {
          sidebar.setTitle(conv.id, title);
        }
      }
    }

    function currentConversation() {
      return {
        id: conversationId,
        url: fillTemplate(urls.conversationTemplate, conversationId),
      };
    }

    // --- Modelle ---

    function selectedModel() {
      if (!modelSelect || !modelSelect.value) {
        return null;
      }
      const option = modelSelect.selectedOptions[0];
      return { id: Number(modelSelect.value), name: option.dataset.name || option.textContent };
    }

    function showNoModels() {
      if (!form) {
        return;
      }
      const notice = document.createElement("p");
      notice.className = "chat-notice";
      notice.textContent =
        "Für dein Konto ist kein KI-Modell freigeschaltet. Ein Verwalter muss dir Modelle freigeben.";
      form.replaceWith(notice);
    }

    // Lädt die Modellliste (auch erneut, wenn ein lokaler Anbieter online
    // oder offline geht). Lokale Modelle eines Anbieters, der offline ist oder
    // sie nicht meldet, sind ausgegraut und nicht wählbar (Plan 8a).
    async function loadModels() {
      let models;
      try {
        const response = await fetch(urls.models, {
          credentials: "same-origin",
          headers: { Accept: "application/json" },
        });
        if (!response.ok) {
          throw new Error(await errorMessage(response));
        }
        models = await response.json();
      } catch (err) {
        modelSelect.replaceChildren(new Option("Keine Modelle verfügbar", ""));
        setStatus(`Modelle konnten nicht geladen werden. ${err.message || ""}`.trim(), true);
        return;
      }
      if (!Array.isArray(models) || !models.length) {
        showNoModels();
        return;
      }

      const providers = new Map();
      for (const model of models) {
        const key = String(model.provider ?? "");
        if (!providers.has(key)) {
          providers.set(key, []);
        }
        providers.get(key).push(model);
      }
      // Vom ausgeschöpften Monatsbudget gesperrte Modelle: ausgegraut (M6-03).
      const isAvailable = (model) => model.available !== false && model.blocked_by_budget !== true;
      const makeOption = (model) => {
        let label = model.display_name;
        if (model.blocked_by_budget === true) {
          label += " (Budget ausgeschöpft)";
        } else if (!model.is_local && model.online === false) {
          // Cloud-Anbieter mit fehlgeschlagener Prüfung (z. B. Key abgelaufen).
          label += " (offline)";
        } else if (model.is_local) {
          if (model.online === false) {
            label += " (lokal, offline)";
          } else if (model.loading === true) {
            label += " (lokal, wird geladen …)";
          } else if (!isAvailable(model)) {
            label += " (lokal, nicht geladen)";
          } else {
            label += " (lokal, online)";
          }
        }
        if (model.supports_tools === true) {
          label += " · Werkzeuge"; // kann selbst suchen bzw. Werkzeuge aufrufen
        }
        const option = new Option(label, String(model.id));
        option.dataset.name = model.display_name;
        option.dataset.tools = String(model.supports_tools === true);
        // Vom Verwalter freigegebene MCP-Server: "all" oder IDs (leer = keine).
        option.dataset.mcp = Array.isArray(model.mcp_server_ids)
          ? model.mcp_server_ids.join(",")
          : "all";
        // Bildfähigkeit (Anhänge, attachments.js); unbekannt zählt als ja.
        option.dataset.vision = String(model.supports_vision !== false);
        // Stufen der Denktiefe (leer = kein einstellbares Reasoning).
        option.dataset.reasoning = Array.isArray(model.reasoning_levels)
          ? model.reasoning_levels.join(",")
          : "";
        option.dataset.reasoningDefault = model.reasoning_default || "";
        if (model.is_local || model.online === false) {
          option.className = isAvailable(model) ? "model-online" : "model-offline";
        }
        option.disabled = !isAvailable(model);
        // Abrechnungskonto und Preis bzw. Sperrgrund je Konto (billing), dezent.
        option.title = [model.budget_reason, model.billing_title].filter(Boolean).join(" – ");
        option.dataset.local = String(Boolean(model.is_local));
        option.dataset.provider = model.provider || "";
        option.dataset.billing = model.billing_title || "";
        option.dataset.intro = model.intro || "";
        return option;
      };
      const nodes = [];
      for (const [provider, list] of providers) {
        if (providers.size > 1) {
          const group = document.createElement("optgroup");
          group.label = provider || "Weitere";
          group.append(...list.map(makeOption));
          nodes.push(group);
        } else {
          nodes.push(...list.map(makeOption));
        }
      }
      const previous = modelSelect.value;
      modelSelect.replaceChildren(...nodes);

      // Vorauswahl: bisherige Auswahl, zuletzt in diesem Chat genutzt, zuletzt
      // gewählt, sonst das erste verfügbare Modell.
      const usable = models.filter(isAvailable);
      const ids = new Set(usable.map((m) => String(m.id)));
      const preferred = [previous, chat.dataset.defaultModel, storageGet(STORAGE_KEY)].find(
        (id) => id && ids.has(id),
      );
      modelSelect.value = preferred || (usable.length ? String(usable[0].id) : "");

      modelsReady = usable.length > 0;
      if (!modelsReady && models.some((m) => m.blocked_by_budget === true)) {
        const reason = models.find((m) => m.blocked_by_budget === true)?.budget_reason;
        setStatus(
          `${reason || "Monatsbudget ausgeschöpft."} Zurzeit ist kein anderes Modell erreichbar.`,
          true,
        );
      } else if (!modelsReady) {
        setStatus("Zurzeit ist kein Modell erreichbar. Lokale Modelle sind offline.", true);
      } else if (statusLine.textContent.startsWith("Zurzeit ist kein Modell")) {
        setStatus("");
      }
      setStreaming(Boolean(controller));
      updateToolSwitches();
      document.dispatchEvent(new CustomEvent("multigpt:models-loaded"));
      updateReasoningUi();
    }

    // --- Schalter je MCP-Server (M4a-06) ---

    const toolFieldset = document.getElementById("tool-servers");
    const toolSwitchList = document.getElementById("tool-servers-list");

    function modelSupportsTools() {
      return modelSelect?.selectedOptions[0]?.dataset.tools === "true";
    }

    const toolPickerButton = document.getElementById("tool-picker-button");
    const toolPickerPanel = document.getElementById("tool-picker-panel");
    const toolPickerFilter = document.getElementById("tool-picker-filter");
    const toolPickerCount = document.getElementById("tool-picker-count");
    // Ab so vielen freigegebenen Servern bekommt die Liste ein Suchfeld.
    const TOOL_FILTER_FROM = 6;

    // Freigegebene Schalter (label nicht hidden); runner_chat.js und input_options.js
    // lesen dieselben Elemente.
    function visibleToolInputs() {
      return Array.from(toolSwitchList.querySelectorAll("label:not([hidden]) input"));
    }

    function updateToolCount() {
      if (!toolPickerCount) return;
      const inputs = visibleToolInputs();
      const usable = modelSupportsTools() && inputs.length > 0;
      const on = inputs.filter((i) => i.checked).length;
      toolPickerCount.textContent = usable ? `${on}/${inputs.length}` : "–";
      toolPickerButton.classList.toggle("is-active", usable && on > 0);
      const names = inputs.filter((i) => i.checked).map((i) => i.nextElementSibling?.textContent);
      toolPickerButton.title = !usable
        ? document.getElementById("tool-servers-hint")?.textContent || "Keine Werkzeuge"
        : names.length ? `Werkzeuge: ${names.join(", ")}` : "Keine Werkzeuge eingeschaltet";
    }

    // Sichtbar, sobald das Konto MCP-Server nutzen darf. In der Liste nur die für
    // das Modell freigegebenen Server (Prüfung auf dem Server); kann das Modell
    // keine Werkzeuge oder ist nichts freigegeben, nennt die Liste den Grund.
    function updateToolSwitches() {
      const tools = modelSupportsTools();
      if (toolFieldset) {
        const mcp = modelSelect?.selectedOptions[0]?.dataset.mcp ?? "all";
        const allowed = mcp === "all" ? null : new Set(mcp.split(",").filter(Boolean));
        let shown = 0;
        for (const input of toolSwitchList.querySelectorAll("input")) {
          const ok = !allowed || allowed.has(input.value);
          input.closest("label").hidden = !ok;
          const widget = input.closest(".tool-server-widget");
          if (widget) widget.hidden = !ok;
          shown += ok ? 1 : 0;
        }
        const blocked = mcpServers.length - shown;
        toolFieldset.hidden = !mcpServers.length;
        toolSwitchList.hidden = !tools;
        const usable = tools && shown > 0;
        toolFieldset.classList.toggle("is-unavailable", !usable);
        const hint = document.getElementById("tool-servers-hint");
        if (hint) {
          hint.textContent = !tools
            ? "Dieses Modell kann keine Werkzeuge nutzen."
            : !shown
              ? "Für dieses Modell sind keine MCP-Werkzeuge freigegeben."
              : blocked
                ? `${blocked} weitere${blocked === 1 ? "r Server ist" : " Server sind"} für dieses Modell nicht freigegeben.`
                : "";
          hint.hidden = !hint.textContent;
        }
        for (const id of ["tool-picker-all", "tool-picker-none"]) {
          document.getElementById(id)?.toggleAttribute("hidden", !usable);
        }
        if (toolPickerFilter) {
          toolPickerFilter.hidden = !usable || shown < TOOL_FILTER_FROM;
          if (toolPickerFilter.hidden && toolPickerFilter.value) {
            toolPickerFilter.value = "";
          }
        }
        filterTools();
        updateToolCount();
      }
      const searchHint = document.getElementById("web-search-model-hint");
      if (searchHint) {
        searchHint.hidden = !modelSelect?.value || tools;
      }
    }

    async function loadMcpServers() {
      if (!toolFieldset || !urls.mcpServers) {
        return;
      }
      const selected = new Map(
        Array.from(toolSwitchList.querySelectorAll("input"), (input) => [input.value, input.checked]),
      );
      try {
        const response = await fetch(urls.mcpServers, {
          credentials: "same-origin",
          headers: { Accept: "application/json" },
        });
        if (!response.ok) {
          throw new Error(await errorMessage(response));
        }
        const data = await response.json();
        mcpServers = Array.isArray(data) ? data.filter((s) => s && s.id != null) : [];
      } catch {
        mcpServers = []; // Ohne Liste eben ohne Werkzeuge; Chatten geht weiter.
      }
      toolSwitchList.replaceChildren(
        ...mcpServers.map((server) => {
          const label = document.createElement("label");
          label.className = "tool-switch";
          const input = document.createElement("input");
          input.type = "checkbox";
          input.name = "mcp_servers";
          input.value = String(server.id);
          input.checked = selected.has(String(server.id))
            ? selected.get(String(server.id)) : server.default_enabled !== false;
          const text = document.createElement("span");
          text.textContent = String(server.name ?? "");
          label.append(input, text);
          // Zuletzt offline geprüft (chat/mcp/status.py): ausgegraut, Ursache im Tooltip;
          // seine Werkzeuge bietet der Server dem Modell ohnehin nicht an.
          if (server.online === false) {
            input.checked = false;
            input.disabled = true;
            label.classList.add("is-offline");
            text.textContent += " (offline)";
            label.title = server.error
              ? `${server.name} ist offline – ${server.error}`
              : `${server.name} ist offline.`;
          }
          const widget = node("div", "tool-server-widget");
          widget.setAttribute("role", "group");
          widget.setAttribute("aria-label", `MCP-Server ${server.name}`);
          widget.append(label);
          if (server.reconnect_url) {
            const button = node("button", "tool-server-reconnect", "Neu verbinden");
            button.type = "button";
            button.dataset.serverId = String(server.id);
            button.setAttribute("aria-label", `${server.name}: MCP neu verbinden`);
            button.addEventListener("click", async (event) => {
              event.preventDefault();
              event.stopPropagation();
              if (isBusy() || button.disabled) return;
              button.disabled = true;
              button.textContent = "Verbinde …";
              try {
                const response = await postJson(server.reconnect_url, {
                  conversation: conversationId ? Number(conversationId) : null,
                });
                if (!response.ok) throw new Error(await errorMessage(response));
                const result = await response.json();
                setStatus(`${result.server}: neu verbunden (${result.tools} Werkzeuge).`);
              } catch (error) {
                setStatus(error.message || "Neuverbinden fehlgeschlagen.", true);
              } finally {
                await loadMcpServers();
                toolSwitchList.querySelector(
                  `.tool-server-reconnect[data-server-id="${server.id}"]`,
                )?.focus({ preventScroll: true });
              }
            });
            widget.append(button);
          }
          return widget;
        }),
      );
      updateToolSwitches();
    }

    // Suche in der Liste: blendet nur aus (Klasse), ``hidden`` bleibt der Freigabe vorbehalten.
    function filterTools() {
      const query = (toolPickerFilter?.value || "").trim().toLocaleLowerCase("de");
      for (const widget of toolSwitchList.querySelectorAll(".tool-server-widget")) {
        const name = widget.querySelector(".tool-switch span")?.textContent.toLocaleLowerCase("de") || "";
        widget.classList.toggle("is-filtered", Boolean(query) && !name.includes(query));
      }
    }

    function toolPickerOpen() {
      return Boolean(toolPickerPanel && !toolPickerPanel.hidden);
    }

    function setToolPicker(open, focusButton = false) {
      if (!toolPickerPanel) return;
      toolPickerPanel.hidden = !open;
      toolPickerButton.setAttribute("aria-expanded", String(open));
      if (open) {
        const first = !toolPickerFilter.hidden
          ? toolPickerFilter
          : toolSwitchList.querySelector("label:not([hidden]) input:not(:disabled)") ||
            toolPickerPanel.querySelector(".tool-picker-actions button:not([hidden]), .tool-picker-actions a");
        first?.focus({ preventScroll: true });
      } else if (focusButton) {
        toolPickerButton.focus({ preventScroll: true });
      }
    }

    if (toolPickerButton) {
      toolPickerButton.addEventListener("click", () => setToolPicker(!toolPickerOpen()));
      // Escape schließt zuerst die Liste (vor Stop im Dokument-Listener).
      toolFieldset.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && toolPickerOpen()) {
          event.preventDefault();
          setToolPicker(false, true);
        }
      });
      document.addEventListener("pointerdown", (event) => {
        if (toolPickerOpen() && !toolFieldset.contains(event.target)) {
          setToolPicker(false);
        }
      });
      toolFieldset.addEventListener("focusout", (event) => {
        if (toolPickerOpen() && event.relatedTarget && !toolFieldset.contains(event.relatedTarget)) {
          setToolPicker(false);
        }
      });
      toolPickerFilter.addEventListener("input", filterTools);
      toolPickerFilter.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault(); // nicht das Formular absenden
        }
      });
      toolSwitchList.addEventListener("change", updateToolCount);
      // runner_chat.js setzt seinen Schalter nach dem Neuaufbau ohne change-Ereignis.
      new MutationObserver(() => setTimeout(updateToolCount)).observe(toolSwitchList, { childList: true });
      // Alle/Keine wirkt auf die angezeigten Server; offline und Runner bleiben unberührt.
      for (const [id, value] of [["tool-picker-all", true], ["tool-picker-none", false]]) {
        document.getElementById(id)?.addEventListener("click", () => {
          for (const input of visibleToolInputs()) {
            if (input.disabled || input.closest(".tool-server-widget")?.classList.contains("is-filtered")) {
              continue;
            }
            if (input.checked !== value) {
              input.checked = value;
              input.dispatchEvent(new Event("change", { bubbles: true }));
            }
          }
        });
      }
    }

    // Auswahl für den Request; null = Schlüssel weglassen (Voreinstellung des Servers).
    function selectedMcpServers() {
      if (!toolFieldset || toolFieldset.hidden || !modelSupportsTools()) {
        return null;
      }
      return Array.from(
        toolSwitchList.querySelectorAll("label:not([hidden]) input:checked"),
        (i) => Number(i.value),
      );
    }

    // Ergänzt Werkzeugauswahl und Websuche (nur wenn der Schalter angezeigt wird).
    function withTools(payload) {
      const servers = selectedMcpServers();
      const result = servers ? { ...payload, mcp_servers: servers } : { ...payload };
      if (webSearchToggle) {
        result.web_search = webSearchToggle.checked;
      }
      // Sammlungen für die Dokumentsuche (M7, collections_picker.js).
      const withCollections = window.MultiGPT.collectionPicker?.extend(result) ?? result;
      // Anhänge der neuen Nachricht (attachments.js; nicht bei Neu erzeugen/Bearbeiten).
      return window.MultiGPT.attachments?.extend(withCollections) ?? withCollections;
    }

    // --- Schalter Websuche (M8) ---
    // Nur vorhanden, wenn die Websuche eingeschaltet ist und das Recht besteht (Server).

    const webSearchToggle = document.getElementById("web-search-toggle");
    if (webSearchToggle) {
      webSearchToggle.checked = storageGet(WEB_SEARCH_KEY) === "1";
      webSearchToggle.addEventListener("change", () => {
        storageSet(WEB_SEARCH_KEY, webSearchToggle.checked ? "1" : "0");
      });
    }

    // --- Senden und Streamen ---

    async function ensureConversation(signal) {
      if (conversationId) {
        return currentConversation();
      }
      const model = selectedModel();
      const payload = model ? { default_model: model.id } : {};
      // „Neuer Chat im Projekt“ (Startseite mit ?projekt=…, projects.js).
      if (chat.dataset.projectId) {
        payload.project = Number(chat.dataset.projectId);
      }
      const response = await postJson(urls.conversations, payload, signal);
      if (!response.ok) {
        throw new Error(await errorMessage(response));
      }
      const conv = await response.json();
      conversationId = String(conv.id);
      chat.dataset.conversationId = conversationId;
      if (conv.url) {
        window.history.replaceState(null, "", conv.url);
      }
      markSidebar({ id: conversationId, url: conv.url || currentConversation().url, title: conv.title });
      return currentConversation();
    }

    // --- System-Prompt, Kreativität und Denktiefe des Chats (M5-03) ---

    const promptForm = document.getElementById("system-prompt-form");
    const promptInput = document.getElementById("system-prompt-input");
    const promptSave = document.getElementById("system-prompt-save");
    const creativitySelect = document.getElementById("creativity-select");
    const reasoningSelect = document.getElementById("reasoning-select");
    const reasoningModelHint = document.getElementById("reasoning-model-hint");
    let savedPrompt = promptInput ? promptInput.value.trim() : "";
    let savedCreativity = creativitySelect ? creativitySelect.value : "";
    let savedReasoning = reasoningSelect ? reasoningSelect.value : "";

    // Gleicher Zahlenwert („0.2“ und „0.20“) gilt als unverändert.
    function sameCreativity(a, b) {
      return a === b || (a !== "" && b !== "" && Number(a) === Number(b));
    }

    function creativityDirty() {
      return Boolean(creativitySelect) && !sameCreativity(creativitySelect.value, savedCreativity);
    }

    function reasoningDirty() {
      return Boolean(reasoningSelect) && reasoningSelect.value !== savedReasoning;
    }

    function promptDirty() {
      return (
        (Boolean(promptInput) && promptInput.value.trim() !== savedPrompt) ||
        creativityDirty() ||
        reasoningDirty()
      );
    }

    // Denktiefe nur für Modelle mit Reasoning (/api/models: reasoning_levels):
    // ausgegraut, wenn keines der gewählten Modelle (im Vergleich: der Spalten)
    // eine Stufe kennt. Gespeichert bleibt die Wahl trotzdem.
    function reasoningModels() {
      const ids = window.MultiGPT.compare?.isActive()
        ? [...document.querySelectorAll('input[name="compare_models"]:checked')].map((i) => i.value)
        : [modelSelect?.value].filter(Boolean);
      return ids
        .map((id) => modelSelect?.querySelector(`option[value="${id}"]`))
        .filter(Boolean);
    }

    function updateReasoningUi() {
      if (!reasoningSelect) {
        return;
      }
      const options = reasoningModels();
      if (!options.length) {
        return; // Modelle noch nicht geladen
      }
      const levels = new Set(
        options.flatMap((o) => (o.dataset.reasoning || "").split(",").filter(Boolean)),
      );
      reasoningSelect.disabled = levels.size === 0;
      if (!reasoningModelHint) {
        return;
      }
      if (!levels.size) {
        reasoningModelHint.textContent =
          options.length > 1
            ? "Die gewählten Modelle haben keine einstellbare Denktiefe."
            : "Das gewählte Modell hat keine einstellbare Denktiefe.";
      } else {
        const names = [...reasoningSelect.options]
          .filter((o) => o.value && levels.has(o.value))
          .map((o) => o.textContent);
        reasoningModelHint.textContent = `${
          options.length > 1 ? "Die gewählten Modelle kennen" : "Das gewählte Modell kennt"
        }: ${names.join(", ")}.`;
        // Vorgabe des Modells (gilt ohne Wahl im Chat und ohne Projektvorgabe).
        const label = (value) =>
          [...reasoningSelect.options].find((o) => o.value === value)?.textContent || value;
        const defaults = options
          .filter((o) => o.dataset.reasoningDefault)
          .map((o) => `${o.textContent.trim()}: ${label(o.dataset.reasoningDefault)}`);
        if (defaults.length) {
          reasoningModelHint.textContent += ` Vorgabe des Modells ohne eigene Wahl – ${defaults.join(", ")}.`;
        }
      }
      reasoningModelHint.hidden = false;
    }

    function updatePromptUi() {
      if (promptSave) {
        promptSave.disabled = !promptDirty();
      }
      const state = document.getElementById("system-prompt-state");
      if (state) {
        state.textContent = savedPrompt ? "aktiv" : "leer";
      }
    }

    async function saveSystemPrompt() {
      const body = { system_prompt: promptInput.value };
      if (creativitySelect) {
        body.temperature = creativitySelect.value === "" ? null : Number(creativitySelect.value);
      }
      if (reasoningSelect) {
        body.reasoning_effort = reasoningSelect.value;
      }
      const data = await window.MultiGPT.requestJson(
        "PATCH",
        fillTemplate(urls.detailTemplate, conversationId),
        body,
      );
      savedPrompt = (data.system_prompt || "").trim();
      promptInput.value = data.system_prompt || "";
      if (creativitySelect) {
        savedCreativity = data.temperature == null ? "" : String(data.temperature);
        const match = [...creativitySelect.options].find((o) =>
          sameCreativity(o.value, savedCreativity),
        );
        if (match) {
          creativitySelect.value = match.value;
          savedCreativity = match.value;
        }
      }
      if (reasoningSelect) {
        savedReasoning = data.reasoning_effort || "";
        reasoningSelect.value = savedReasoning;
      }
      const hint = document.getElementById("system-prompt-hint");
      if (hint) {
        hint.textContent = "Gilt für alle weiteren Antworten in diesem Chat.";
      }
      updatePromptUi();
    }

    // Vor dem Senden: ungespeicherte Änderung (bei neuem Chat: eingegebener Prompt) sichern.
    async function syncSystemPrompt() {
      if (promptDirty()) {
        await saveSystemPrompt();
      }
    }

    // Führt einen Stream aus. opts: userEl/restoreText (neue Nachricht),
    // replaced (ausgeblendete Nachrichten, die der neue Zweig ersetzt – beim Neu
    // erzeugen und Bearbeiten; erst bei "start" entfernt), onUndo (Server hat
    // nichts gespeichert) oder url + continuation (Fortsetzung derselben Antwort
    // nach einer Rückfrage). Danach wird der Verlauf vom Server neu geladen.
    async function runStream(payload, assistantEl, opts) {
      const replaced = [].concat(opts.replaced || []);
      const ctrl = new AbortController();
      controller = ctrl;
      setStreaming(true);
      assistantEl.dataset.streaming = "true";
      const contentEl = assistantEl.querySelector(".chat-message-content");
      contentEl.dataset.markdown = "true";
      // Mitscrollen nach jedem Rendern (requestAnimationFrame), nur wenn der
      // Nutzer unten ist; sonst hält follow die Position (scroll_follow.js).
      const renderer = markdown
        ? markdown.streamRenderer(
            contentEl,
            follow.afterRender,
            opts.continuation ? markdown.sourceOf(contentEl) : "",
          )
        : null;
      const textNode = document.createTextNode("");
      if (!renderer) {
        contentEl.append(textNode);
      }
      setStatus("Antwort wird erzeugt …");

      let started = false;
      let rejected = false;
      // Statuszeile zeigt einen Text des Servers: "info" weicht beim ersten
      // delta, ein Hinweis ("warning", z. B. Websuche fehlgeschlagen) bleibt bis done.
      let serverStatus = null;
      // Wartezeit bei langen Bildaufträgen (status mit wait: true): Sekunden hochzählen (C45).
      let waitTimer = null;
      let status = null;
      let errorText = "";
      let errorDetail = null;

      const undo = (message) => {
        // Server hat nichts gespeichert: Anzeige zurücksetzen.
        rejected = true;
        if (opts.continuation) {
          // Rückfrage bleibt offen; Knöpfe wieder freigeben.
          renderer?.finish();
          setConfirmDisabled(assistantEl, false);
          for (const button of assistantEl.querySelectorAll("[data-tool-decision]")) {
            button.setAttribute("aria-pressed", "false");
          }
          delete assistantEl.dataset.streaming;
          setStatus(message, true);
          return;
        }
        assistantEl.remove();
        if (opts.userEl) {
          opts.userEl.remove();
          if (!opts.onUndo && !textarea.value) {
            textarea.value = opts.restoreText;
            autosize();
          }
          if (!opts.onUndo) {
            window.MultiGPT.attachments?.restore();
          }
        }
        for (const el of replaced) {
          el.hidden = false;
        }
        if (emptyState && !messageElements().length) {
          emptyState.hidden = false;
        }
        setStatus(message, true);
        opts.onUndo?.();
      };

      try {
        await ensureConversation(ctrl.signal);
        await syncSystemPrompt();
        const settings = document.getElementById("chat-settings");
        if (settings?.open && !settings.contains(document.activeElement)) {
          settings.open = false; // Platz für den Verlauf
        }
        if (opts.userEl) {
          markSidebar(currentConversation(), opts.restoreText);
        }
        const response = await postJson(
          opts.url || fillTemplate(urls.messagesTemplate, conversationId),
          payload,
          ctrl.signal,
          "text/event-stream",
        );
        const type = response.headers.get("Content-Type") || "";
        if (!response.ok || !type.startsWith("text/event-stream") || !response.body) {
          if (response.status === 503 || response.status === 409) {
            // Lokaler Anbieter offline oder Modell nicht geladen: Status neu prüfen.
            document.dispatchEvent(new CustomEvent("multigpt:provider-status-refresh"));
          } else if (response.status === 403) {
            // z. B. Monatsbudget gerade ausgeschöpft: Modellauswahl neu laden (M6-03).
            loadModels();
          }
          undo(await errorMessage(response));
          return;
        }
        for await (const { event, data } of readEvents(response)) {
          // Für Erweiterungen (z. B. runner_chat.js: runner_todo, runner_session).
          document.dispatchEvent(new CustomEvent("multigpt:stream-event", { detail: { event, data } }));
          if (event === "start") {
            started = true;
            if (opts.userEl && data.user_message_id != null) {
              opts.userEl.dataset.messageId = String(data.user_message_id);
            }
            if (data.assistant_message_id != null) {
              assistantEl.dataset.messageId = String(data.assistant_message_id);
            }
            for (const el of replaced) {
              el.remove();
            }
            expireConfirmations(assistantEl);
            if (opts.continuation) {
              assistantEl.querySelector(".tool-confirm")?.remove();
              assistantEl.dataset.status = "streaming";
            }
          } else if (event === "tool_call") {
            upsertToolCall(assistantEl, data);
            refreshConfirmBox(assistantEl);
            follow.stick();
          } else if (event === "tool_result") {
            applyToolResult(assistantEl, data);
          } else if (event === "confirmation_required") {
            const ids = Array.isArray(data.tool_call_ids) ? data.tool_call_ids : [];
            showConfirmation(assistantEl, ids);
          } else if (event === "status") {
            if (typeof data.text === "string" && data.text) {
              serverStatus = data.level === "warning" ? "warning" : "info";
              setStatus(data.text, serverStatus === "warning" ? "warning" : false);
              clearInterval(waitTimer);
              waitTimer = null;
              if (data.wait === true) {
                const waitStart = Date.now();
                const waitText = data.text;
                waitTimer = setInterval(() => {
                  const seconds = Math.round((Date.now() - waitStart) / 1000);
                  setStatus(`${waitText} (seit ${seconds} s)`);
                }, 1000);
              }
            }
          } else if (event === "sources") {
            renderSources(assistantEl, data.sources);
            const count = assistantEl.querySelectorAll(".message-source").length;
            if (count && serverStatus !== "warning") {
              setStatus(`${count === 1 ? "1 Quelle" : `${count} Quellen`} gefunden. Antwort wird erzeugt …`);
              serverStatus = "info";
            }
            follow.stick();
          } else if (event === "delta") {
            if (serverStatus === "info") {
              serverStatus = null;
              setStatus("Antwort wird erzeugt …");
            }
            const chunk = typeof data.text === "string" ? data.text : "";
            if (renderer) {
              renderer.append(chunk); // mitgescrollt wird nach dem Rendern
            } else {
              textNode.appendData(chunk);
              follow.stick();
            }
          } else if (event === "error") {
            errorText = typeof data.message === "string" ? data.message : "";
            errorDetail = data.detail && typeof data.detail === "object" ? data.detail : null;
          } else if (event === "done") {
            status = typeof data.status === "string" ? data.status : "complete";
          }
          // "usage" wird erst in M6 angezeigt.
        }
        if (!status) {
          status = "error";
          errorText = errorText || "Die Verbindung wurde unerwartet beendet.";
        }
      } catch (err) {
        if (ctrl.signal.aborted) {
          if (!started && !opts.userEl?.dataset.messageId && !conversationId) {
            undo("Abgebrochen.");
            return;
          }
          status = "aborted";
        } else if (!started) {
          undo(err && err.message ? err.message : "Der Server ist nicht erreichbar.");
          return;
        } else {
          status = "error";
          errorText = "Die Verbindung wurde unterbrochen.";
        }
      } finally {
        clearInterval(waitTimer);
        controller = null;
        if (!rejected) {
          if (!started) {
            // Abbruch vor "start": Was der Server gespeichert hat, zeigt das
            // Neuladen des Verlaufs unten.
            for (const el of replaced) {
              el.remove();
            }
          }
          delete assistantEl.dataset.streaming;
          renderer?.finish();
          if (status === "error" && !errorText) {
            errorText = "Unbekannter Fehler.";
          }
          setMessageStatus(assistantEl, status, errorText, errorDetail);
          if (status !== "awaiting_confirmation") {
            interruptRunningTools(assistantEl);
            assistantEl.querySelector(".tool-confirm")?.remove();
          }
          if (status === "awaiting_confirmation") {
            setConfirmDisabled(assistantEl, false);
            setStatus("Bestätigung nötig: Bitte Werkzeugaufrufe ausführen oder ablehnen.");
          } else if (status === "aborted") {
            setStatus(errorText ? `Antwort abgebrochen: ${errorText}` : "Antwort abgebrochen.");
          } else if (status === "error") {
            setStatus(`Fehler: ${errorText}`, true);
          } else {
            setStatus("");
          }
        }
        setStreaming(false);
        if (!rejected) {
          // Serverstand übernehmen: Versionszähler, Bearbeiten-/Kopierknöpfe.
          await refreshMessages(opts.userEl || assistantEl);
        }
        const shown = messageById(assistantEl.dataset.messageId) || assistantEl;
        if (!rejected && status === "awaiting_confirmation") {
          // Ohne Scrollen: sonst verschiebt sich das ganze Layout statt des Verlaufs.
          shown.querySelector("[data-tool-decision]")?.focus({ preventScroll: true });
          revealConfirmation(shown);
        } else {
          returnFocus();
        }
      }
    }

    async function send() {
      if (controller || !modelsReady) {
        return;
      }
      // Senden beendet eine laufende Aufnahme; ihr Text geht mit (speech.js).
      if (window.MultiGPT.speech?.isActive(textarea)) {
        await window.MultiGPT.speech.finish(textarea);
        if (controller) {
          return;
        }
      }
      const attachments = window.MultiGPT.attachments;
      if (!textarea.value.trim() && !attachments?.count()) {
        textarea.focus();
        return;
      }
      // Vergleichsmodus (M6, compare.js): eigene Spalten statt einer Antwort.
      const compare = window.MultiGPT.compare;
      if (compare?.pending()) {
        setStatus("Bitte zuerst eine Antwort wählen („Mit dieser Antwort weiter“).", true);
        return;
      }
      // Laufende Uploads abwarten, Bildfähigkeit des Modells prüfen.
      if (attachments && !(await attachments.beforeSend())) {
        return;
      }
      const text = textarea.value;
      if (controller || (!text.trim() && !attachments?.count())) {
        return;
      }
      if (compare?.isActive()) {
        await compare.send(text);
        return;
      }
      const model = selectedModel();
      if (!model) {
        setStatus("Bitte zuerst ein Modell wählen.", true);
        modelSelect.focus();
        return;
      }
      // Modus „Bild“ bzw. Hinweis bei Bildwunsch ohne Werkzeuge (image_mode.js, M9-01).
      const imageMode = window.MultiGPT.imageMode;
      // Modus „Musik“ (music_mode.js, M11) schließt „Bild“ aus.
      const musicApi = window.MultiGPT.musicMode;
      const musicMode = musicApi?.isActive?.() ? musicApi : null;
      // Auch ohne Modus: Hinweis bei Songwünschen an ein Chatmodell.
      if (musicApi && !musicApi.beforeSend(text)) {
        return;
      }
      if (!musicMode && imageMode && !imageMode.beforeSend(text)) {
        return;
      }
      storageSet(STORAGE_KEY, String(model.id));
      // Geteilte Chats (sharing.js): angezeigtes Ende mitsenden, veraltet -> 409.
      const leaf = window.MultiGPT.sharing?.leafId() ?? null;
      const userEl = appendMessage("user", "Du", text);
      attachments?.commit(userEl);
      const assistantEl = appendMessage(
        "assistant",
        musicMode?.label() || imageMode?.label() || model.name,
        "",
      );
      textarea.value = "";
      autosize();
      scrollToBottom();
      const payload = { content: text, model: model.id, ...(leaf ? { leaf } : {}) };
      const full = withTools(payload);
      const outgoing = musicMode ? musicMode.extend(full) : (imageMode?.extend(full) ?? full);
      musicMode?.sent();
      await runStream(outgoing, assistantEl, {
        userEl,
        restoreText: text,
      });
    }

    // Ausgeblendet werden die Nachricht und alles danach; der neue Zweig ersetzt sie.
    function hideFrom(article) {
      const all = Array.from(log.querySelectorAll(".chat-message"));
      const hidden = all.slice(all.indexOf(article)).filter((el) => !el.hidden);
      for (const el of hidden) {
        el.hidden = true;
      }
      return hidden;
    }

    // Neue Version einer Antwort (Geschwister mit gleichem Vorgänger).
    async function regenerate(article, extra = {}) {
      if (controller || !modelsReady) {
        return;
      }
      const model = selectedModel();
      if (!article || article.dataset.role !== "assistant" || !article.dataset.messageId || !model) {
        return;
      }
      closeEditor(false);
      storageSet(STORAGE_KEY, String(model.id));
      const replaced = hideFrom(article);
      const assistantEl = appendMessage("assistant", model.name, "");
      scrollToBottom();
      sendButton.focus();
      await runStream(
        withTools({ regenerate: true, model: model.id, message_id: Number(article.dataset.messageId), ...extra }),
        assistantEl,
        { replaced },
      );
    }

    // --- Verlauf vom Server (Fragment chat:conversation_messages) ---

    function messageById(id) {
      return id ? log.querySelector(`.chat-message[data-message-id="${CSS.escape(String(id))}"]`) : null;
    }

    // Ersetzt die Nachrichten ab fromEl durch den Stand des Servers (gleiche
    // Templates wie beim Neuladen: Markdown, Werkzeugzeilen, Rückfrage-Knöpfe).
    // Davor liegende Nachrichten bleiben stehen, soweit sie zum Pfad passen.
    async function refreshMessages(fromEl) {
      if (!conversationId || !urls.fragmentTemplate) {
        return false;
      }
      let html;
      try {
        const response = await fetch(fillTemplate(urls.fragmentTemplate, conversationId), {
          credentials: "same-origin",
          headers: { Accept: "text/html" },
        });
        if (!response.ok) {
          return false;
        }
        html = await response.text();
      } catch {
        return false;
      }
      if (controller) {
        return false; // Inzwischen läuft ein neuer Stream; der lädt danach selbst.
      }
      // Eigenes, serverseitig escapetes Template; DOMParser führt nichts aus.
      const parsed = new DOMParser().parseFromString(`<body>${html}</body>`, "text/html");
      const fresh = Array.from(parsed.body.querySelectorAll(":scope > .chat-message"));
      const current = Array.from(log.querySelectorAll(".chat-message"));
      let index = Math.max(0, fromEl ? current.indexOf(fromEl) : 0);
      while (
        index > 0 &&
        (current[index - 1].hidden ||
          current[index - 1].dataset.messageId !== fresh[index - 1]?.dataset.messageId)
      ) {
        index -= 1;
      }
      // Liest der Nutzer weiter oben, bleibt die Ansicht stehen (kein Sprung).
      follow.keepPosition(() => {
        for (const el of current.slice(index)) {
          el.remove();
        }
        const added = fresh.slice(index).map((el) => document.adoptNode(el));
        log.append(...added);
        markdown?.renderAll(log);
        for (const article of added) {
          refreshConfirmBox(article);
        }
      });
      if (editing && !editing.article.isConnected) {
        editing = null;
      }
      if (emptyState) {
        emptyState.hidden = Boolean(log.querySelector(".chat-message"));
      }
      updateMessageActions();
      follow.stick();
      return true;
    }

    // --- Versionen umschalten (POST branch) ---

    async function switchVersion(article, button) {
      const target = button.dataset.versionTarget;
      if (!target || !urls.branchTemplate || !conversationId) {
        return;
      }
      const direction = button.getAttribute("aria-label");
      const index = Array.from(log.querySelectorAll(".chat-message")).indexOf(article);
      for (const other of article.querySelectorAll("[data-version-target]")) {
        other.disabled = true;
      }
      closeEditor(false);
      log.setAttribute("aria-busy", "true");
      try {
        const response = await postJson(fillTemplate(urls.branchTemplate, conversationId), {
          message_id: Number(target),
        });
        if (!response.ok) {
          throw new Error(await errorMessage(response));
        }
        if (!(await refreshMessages(article))) {
          throw new Error("Der Verlauf konnte nicht geladen werden.");
        }
      } catch (err) {
        setStatus(`Version konnte nicht gewechselt werden. ${err.message || ""}`.trim(), true);
        updateMessageActions();
        return;
      } finally {
        log.setAttribute("aria-busy", String(Boolean(controller)));
      }
      const shown = log.querySelectorAll(".chat-message")[index];
      const label = shown?.querySelector(".message-versions .sr-only")?.textContent;
      setStatus(label ? `${label} angezeigt.` : "");
      const same = shown?.querySelector(`[data-version-target][aria-label="${direction}"]`);
      const focusTarget =
        same && !same.disabled ? same : shown?.querySelector("[data-version-target]:not(:disabled)");
      focusTarget?.focus({ preventScroll: true });
    }

    // --- Löschen: Frage, Antwort (alle Versionen) und alles danach ---

    // ``scope``: "" Frage, Antwort und alles danach; "version" nur diese Antwortversion;
    // "others" alle anderen Versionen dieser Nachricht (sie selbst bleibt).
    async function deleteExchange(article, scope = "") {
      const versionOnly = scope === "version" || scope === "others";
      const messageId = article.dataset.messageId;
      if (!messageId || !urls.messageDeleteTemplate || !conversationId) {
        return;
      }
      const openDialog = window.MultiGPT.openDialog;
      const ofQuestion = article.dataset.role === "user";
      const heading =
        scope === "others"
          ? "Andere Versionen löschen?"
          : versionOnly || ofQuestion
            ? "Diese Version löschen?"
            : "Antwort löschen?";
      const text = scope === "others"
        ? "Gelöscht werden alle anderen Versionen dieser Nachricht samt ihrem Verlauf. Diese " +
          "Version bleibt. Das lässt sich nicht rückgängig machen. Kosten bleiben gebucht."
        : ofQuestion
        ? "Gelöscht werden diese Version der Frage, ihre Antworten und der Verlauf danach. " +
          "Andere Versionen der Frage bleiben. Das lässt sich nicht rückgängig machen. " +
          "Kosten bleiben gebucht."
        : versionOnly
        ? "Gelöscht werden nur diese Version der Antwort und was nach ihr folgt. Die Frage und " +
          "andere Versionen bleiben. Das lässt sich nicht rückgängig machen. Kosten bleiben gebucht."
        : "Gelöscht werden die Frage dazu, alle Versionen dieser Antwort und der ganze Verlauf " +
          "danach. Das lässt sich nicht rückgängig machen. Kosten bleiben gebucht.";
      const ok = openDialog
        ? await openDialog({ heading, text, confirmLabel: "Löschen", danger: true })
        : window.confirm(`${heading}\n\n${text}`);
      if (!ok || isBusy()) {
        return;
      }
      // Ab hier neu aufbauen: die Frage (Nachricht davor) ist die erste, die fehlt.
      // Nur eine Version: die Frage bleibt, ab dieser Antwort wird neu aufgebaut.
      const previous = versionOnly
        ? article
        : article.previousElementSibling?.closest(".chat-message") || article;
      closeEditor(false);
      log.setAttribute("aria-busy", "true");
      try {
        const url =
          fillTemplate(urls.messageDeleteTemplate, conversationId).replace(
            "/999999999/",
            `/${encodeURIComponent(messageId)}/`,
          ) + (scope ? `?scope=${scope}` : "");
        const response = await fetch(url, {
          method: "DELETE",
          credentials: "same-origin",
          headers: { Accept: "application/json", "X-CSRFToken": csrfToken() },
        });
        if (!response.ok) {
          throw new Error(await errorMessage(response));
        }
        if (!(await refreshMessages(previous))) {
          throw new Error("Der Verlauf konnte nicht geladen werden.");
        }
      } catch (err) {
        setStatus(`Löschen fehlgeschlagen. ${err.message || ""}`.trim(), true);
        updateMessageActions();
        return;
      } finally {
        log.setAttribute("aria-busy", String(Boolean(controller)));
      }
      if (emptyState) {
        emptyState.hidden = Boolean(log.querySelector(".chat-message"));
      }
      setStatus("Gelöscht.");
      textarea.focus();
    }

    // --- Kopieren ---

    async function copyMessage(article, button) {
      const content = article.querySelector(".chat-message-content");
      const text =
        article.dataset.role === "assistant" && markdown ? markdown.sourceOf(content) : content.textContent;
      const isUser = article.dataset.role === "user";
      try {
        if (!markdown?.copyText) {
          throw new Error("unavailable");
        }
        await markdown.copyText(text);
        button.classList.add("is-done");
        window.setTimeout(() => button.classList.remove("is-done"), 2000);
        if (!controller) {
          setStatus(isUser ? "Nachricht kopiert." : "Antwort kopiert.");
        }
      } catch {
        setStatus("Kopieren ist fehlgeschlagen.", true);
      }
    }

    // --- Bearbeiten (neuer Zweig ab einer eigenen Nachricht) ---

    let editing = null; // {article, box}

    function closeEditor(restoreFocus = true) {
      if (!editing) {
        return;
      }
      const { article, box, attachTray, area } = editing;
      editing = null;
      attachTray?.close();
      window.MultiGPT.speech?.detachMic(area);
      box.remove();
      article.classList.remove("is-editing");
      article.querySelector(".chat-message-content").hidden = false;
      updateMessageActions();
      if (restoreFocus) {
        article.querySelector("[data-edit-message]")?.focus();
      }
    }

    function openEditor(article, text, restoredAttachments) {
      closeEditor(false);
      const content = article.querySelector(".chat-message-content");
      const box = node("form", "message-editor");
      box.setAttribute("aria-label", "Nachricht bearbeiten");
      const area = node("textarea", "message-editor-input");
      area.id = `message-edit-${article.dataset.messageId}`;
      area.rows = 2;
      area.value = text ?? content.textContent;
      area.setAttribute("aria-describedby", "message-editor-hint");
      const label = node("label", "sr-only", "Nachricht bearbeiten");
      label.htmlFor = area.id;
      const hint = node(
        "p",
        "message-editor-hint",
        "Enter sendet, Shift+Enter fügt einen Zeilenumbruch ein, Escape bricht ab. " +
          "Die bisherige Fassung bleibt als Version erhalten.",
      );
      hint.id = "message-editor-hint";
      const actions = node("div", "message-editor-actions");
      const cancel = node("button", "button button-small", "Abbrechen");
      cancel.type = "button";
      const submit = node("button", "button button-small button-primary", "Senden");
      submit.type = "submit";
      actions.append(cancel, submit);
      const mic = window.MultiGPT.speech?.attachMic(area);
      if (mic) {
        actions.prepend(mic);
      }
      box.append(label, area, hint, actions);
      content.hidden = true;
      content.after(box);
      article.classList.add("is-editing");
      // Anhänge der Nachricht: sichtbar, entfernbar, neue hinzufügbar (attachments.js).
      const attachTray =
        window.MultiGPT.attachments?.attachEditor(article, box, area, restoredAttachments) || null;
      editing = { article, box, attachTray, area };
      updateMessageActions();

      const resize = () => {
        area.style.height = "auto";
        area.style.height = `${area.scrollHeight + 2}px`;
      };
      area.addEventListener("input", resize);
      area.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          event.stopPropagation();
          closeEditor();
        } else if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
          event.preventDefault();
          box.requestSubmit();
        }
      });
      cancel.addEventListener("click", () => closeEditor());
      box.addEventListener("submit", (event) => {
        event.preventDefault();
        submitEdit(article, area);
      });
      resize();
      area.focus();
      area.setSelectionRange(area.value.length, area.value.length);
    }

    async function submitEdit(article, area) {
      if (controller) {
        setStatus("Bitte warte, bis die laufende Antwort fertig ist.", true);
        return;
      }
      if (!modelsReady) {
        return;
      }
      if (window.MultiGPT.speech?.isActive(area)) {
        await window.MultiGPT.speech.finish(area);
      }
      const box = editing?.box;
      const attachTray = editing?.attachTray;
      if (!area.value.trim() && !attachTray?.count()) {
        area.focus();
        return;
      }
      const model = selectedModel();
      if (!model) {
        setStatus("Bitte zuerst ein Modell wählen.", true);
        modelSelect.focus();
        return;
      }
      // Laufende Uploads abwarten; der Editor kann inzwischen geschlossen sein.
      if (attachTray && !(await attachTray.ready())) {
        return;
      }
      if (controller || !box || editing?.box !== box) {
        return;
      }
      const text = area.value;
      if (!text.trim() && !attachTray?.count()) {
        area.focus();
        return;
      }
      const attachmentIds = attachTray ? attachTray.ids() : null;
      const shown = attachTray ? attachTray.attachments() : null;
      const kept = attachTray ? attachTray.release() : null;
      storageSet(STORAGE_KEY, String(model.id));
      closeEditor(false);
      const replaced = hideFrom(article);
      const userEl = appendMessage("user", "Du", text);
      if (shown) {
        window.MultiGPT.attachments.showInMessage(userEl, shown);
      }
      const assistantEl = appendMessage("assistant", model.name, "");
      scrollToBottom();
      sendButton.focus();
      const payload = { content: text, model: model.id, edit_of: Number(article.dataset.messageId) };
      if (attachmentIds) {
        payload.attachments = attachmentIds;
      }
      await runStream(withTools(payload), assistantEl, {
        userEl,
        replaced,
        onUndo: () => openEditor(article, text, kept),
      });
    }

    log.addEventListener("click", (event) => {
      const button = event.target.closest(
        "[data-copy-message], [data-copy-error-detail], [data-edit-message], [data-regenerate-message], [data-swap-message], [data-version-target], [data-delete-message], [data-delete-version], [data-delete-others]",
      );
      const article = button?.closest(".chat-message");
      if (!button || !article || button.disabled) {
        return;
      }
      if (button.hasAttribute("data-copy-message")) {
        copyMessage(article, button);
      } else if (button.hasAttribute("data-copy-error-detail")) {
        copyErrorDetail(article, button);
      } else if (isBusy()) {
        setStatus("Bitte warte, bis die laufende Antwort fertig ist.", true);
      } else if (button.hasAttribute("data-edit-message")) {
        openEditor(article);
      } else if (button.hasAttribute("data-regenerate-message")) {
        regenerate(article);
      } else if (button.hasAttribute("data-swap-message")) {
        // Austausch im Grafikspeicher bestätigt: mit dem Modell dieser Antwort neu.
        const modelId = Number(button.dataset.swapMessage);
        regenerate(article, modelId ? { swap: true, model: modelId } : { swap: true });
      } else if (button.hasAttribute("data-delete-version")) {
        deleteExchange(article, "version");
      } else if (button.hasAttribute("data-delete-others")) {
        deleteExchange(article, "others");
      } else if (button.hasAttribute("data-delete-message")) {
        deleteExchange(article);
      } else {
        switchVersion(article, button);
      }
    });

    function autosize() {
      textarea.style.height = "auto";
      textarea.style.height = `${textarea.scrollHeight + 2}px`;
      updateInputCopy();
      updateSendButton();
    }

    // --- Eingabe kopieren ---

    const inputCopyButton = document.getElementById("input-copy-button");
    let inputCopyTimer = null;

    function updateInputCopy() {
      if (inputCopyButton) {
        inputCopyButton.disabled = !textarea.value;
      }
    }

    async function copyInput() {
      if (!textarea.value || !markdown?.copyText) {
        return;
      }
      const done = inputCopyButton.querySelector(".input-copy-done");
      try {
        await markdown.copyText(textarea.value);
        inputCopyButton.classList.add("is-done");
        done.hidden = false;
        window.clearTimeout(inputCopyTimer);
        inputCopyTimer = window.setTimeout(() => {
          inputCopyButton.classList.remove("is-done");
          done.hidden = true;
        }, 2000);
        if (!controller) {
          setStatus("Eingabe kopiert.");
        }
      } catch {
        setStatus("Kopieren ist fehlgeschlagen.", true);
      }
      // Der Ersatzweg über eine Textauswahl nimmt den Fokus weg.
      if (!inputCopyButton.disabled) {
        inputCopyButton.focus({ preventScroll: true });
      }
    }

    // --- Neuer Chat ---

    newChatButton?.addEventListener("click", async (event) => {
      if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey) {
        return; // Neuer Tab o. Ä.: normaler Link zur Startseite
      }
      event.preventDefault();
      if (form && !messageElements().length && !controller) {
        // Der aktuelle Chat ist noch leer – einfach hier schreiben.
        document.body.classList.remove("sidebar-open");
        textarea.focus();
        return;
      }
      const model = selectedModel();
      try {
        const response = await postJson(
          urls.conversations,
          model ? { default_model: model.id } : {},
        );
        if (!response.ok) {
          throw new Error(await errorMessage(response));
        }
        const conv = await response.json();
        window.location.assign(conv.url || fillTemplate(urls.conversationTemplate, conv.id));
      } catch (err) {
        setStatus(`Neuer Chat konnte nicht angelegt werden. ${err.message || ""}`.trim(), true);
      }
    });

    // --- Schnittstelle für den Vergleichsmodus (compare.js, M6) ---
    // begin() übernimmt den Senden/Abbrechen-Knopf (liefert einen
    // AbortController, null wenn schon etwas läuft), end() gibt ihn frei.

    window.MultiGPT.chatView = {
      readEvents,
      postJson,
      ensureConversation,
      syncSystemPrompt,
      withTools,
      refreshMessages,
      appendMessage,
      setStatus,
      markSidebar,
      currentConversation,
      selectedModel,
      scrollToBottom,
      isNearBottom,
      // Nach neuem Inhalt bzw. Rendern mitscrollen, falls der Nutzer unten ist.
      followBottom: follow.stick,
      afterRender: follow.afterRender,
      messageElements,
      returnFocus,
      autosize,
      updateMessageActions,
      storeModel(id) {
        storageSet(STORAGE_KEY, String(id));
      },
      isReady() {
        return modelsReady;
      },
      branchUrl() {
        return conversationId && urls.branchTemplate
          ? fillTemplate(urls.branchTemplate, conversationId)
          : null;
      },
      messagesUrl() {
        return fillTemplate(urls.messagesTemplate, conversationId);
      },
      begin() {
        if (controller) {
          return null;
        }
        controller = new AbortController();
        setStreaming(true);
        return controller;
      },
      end() {
        controller = null;
        setStreaming(false);
      },
    };

    // --- Start ---

    scrollToBottom();
    updateMessageActions();
    if (!form) {
      return;
    }

    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (controller) {
        controller.abort();
      } else {
        send();
      }
    });
    // Abbrechen direkt am Knopf, unabhängig von der Formularprüfung.
    sendButton.addEventListener("click", (event) => {
      if (controller) {
        event.preventDefault();
        controller.abort();
      }
    });

    // Escape wirkt wie der Stop-Knopf; offene Dialoge und der Editor gehen vor.
    document.addEventListener("keydown", (event) => {
      if (
        event.key === "Escape" &&
        !event.defaultPrevented &&
        sendButton.dataset.state === "stop" &&
        !document.querySelector("dialog[open]")
      ) {
        event.preventDefault();
        sendButton.click();
      }
    });

    // Eingabe-Historie wie in der Shell: Pfeil hoch/runter holt frühere Nachrichten
    // dieses Chats (angezeigter Verlauf, nichts im Browser gespeichert). Nur in der
    // ersten bzw. letzten Zeile, damit mehrzeiliges Bearbeiten wie gewohnt geht.
    // Der angefangene Entwurf kommt beim Zurückblättern wieder.
    const promptHistory = { index: -1, draft: "" };

    function sentPrompts() {
      const texts = [];
      for (const el of log.querySelectorAll(".chat-message-user .chat-message-content")) {
        const text = el.textContent;
        if (text.trim() && texts[texts.length - 1] !== text) {
          texts.push(text);
        }
      }
      return texts.reverse(); // neueste zuerst
    }

    function browseHistory(step) {
      const prompts = sentPrompts();
      const next = promptHistory.index + step;
      if (next < -1 || next >= prompts.length) {
        return false;
      }
      if (promptHistory.index === -1) {
        promptHistory.draft = textarea.value;
      }
      promptHistory.index = next;
      textarea.value = next === -1 ? promptHistory.draft : prompts[next];
      autosize();
      updateSendButton();
      // Cursor in Blätterrichtung: nach „hoch“ an den Anfang (nächstes Hoch blättert
      // weiter, auch bei mehrzeiligen Nachrichten), nach „runter“ ans Ende.
      const caret = step > 0 ? 0 : textarea.value.length;
      textarea.setSelectionRange(caret, caret);
      return true;
    }

    function historyKey(event) {
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.isComposing) {
        return false;
      }
      const { selectionStart: start, selectionEnd: end, value } = textarea;
      if (start !== end) {
        return false;
      }
      if (event.key === "ArrowUp") {
        // Nur in der ersten Zeile, sonst bewegt Pfeil hoch den Cursor wie gewohnt.
        return !value.slice(0, start).includes("\n") && browseHistory(1);
      }
      if (event.key === "ArrowDown") {
        return (
          promptHistory.index !== -1 && !value.slice(end).includes("\n") && browseHistory(-1)
        );
      }
      return false;
    }

    textarea.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        if (!controller) {
          promptHistory.index = -1;
          send();
        }
        return;
      }
      if (historyKey(event)) {
        event.preventDefault();
      }
    });
    textarea.addEventListener("input", () => {
      promptHistory.index = -1; // Bearbeitet: ab hier gilt der Text als neuer Entwurf
    });
    textarea.addEventListener("input", autosize);
    document.addEventListener("multigpt:attachments-changed", updateSendButton);
    if (inputCopyButton) {
      inputCopyButton.hidden = !markdown?.copyText;
      inputCopyButton.addEventListener("click", copyInput);
      updateInputCopy();
    }

    promptInput?.addEventListener("input", updatePromptUi);
    creativitySelect?.addEventListener("change", updatePromptUi);
    reasoningSelect?.addEventListener("change", updatePromptUi);
    // Vergleich ein/aus bzw. andere Spalten (compare.js): Denktiefe neu prüfen.
    document.addEventListener("change", (event) => {
      const target = event.target;
      if (target?.id === "compare-toggle" || target?.name === "compare_models") {
        updateReasoningUi();
      }
    });
    promptForm?.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!conversationId) {
        setStatus("Der System-Prompt wird mit der ersten Nachricht gespeichert.");
        return;
      }
      try {
        await saveSystemPrompt();
        setStatus("System-Prompt, Kreativität und Denktiefe gespeichert.");
      } catch (err) {
        setStatus(`System-Prompt konnte nicht gespeichert werden: ${err.message}`, true);
      }
    });

    // Lokaler Anbieter online/offline oder neue Modelle gemeldet (provider_status.js).
    document.addEventListener("multigpt:provider-status", (event) => {
      if (event.detail && event.detail.changed) {
        loadModels();
      }
    });

    // Nur beim Wechsel durch den Nutzer: compare.js löst „change“ auch selbst aus.
    function announceModel() {
      const data = modelSelect.selectedOptions[0]?.dataset;
      if (!data) {
        return;
      }
      if (data.local === "false") {
        const provider = data.provider ? ` (${data.provider})` : "";
        const billing = data.billing ? ` ${data.billing}.` : "";
        window.MultiGPT.toast(
          `Externes Modell${provider}: Es können Kosten beim Anbieter entstehen.${billing}`,
          true,
        );
      } else {
        // Ohne Vorstellung leert das auch einen Kostenhinweis des vorigen Modells.
        window.MultiGPT.toast(data.intro || "");
      }
    }

    modelSelect.addEventListener("change", (event) => {
      if (modelSelect.value) {
        storageSet(STORAGE_KEY, modelSelect.value);
      }
      updateToolSwitches();
      updateReasoningUi();
      if (event.isTrusted) {
        announceModel();
      }
    });

    setStreaming(false);
    for (const article of log.querySelectorAll(".chat-message")) {
      refreshConfirmBox(article);
    }
    const waiting = log.querySelectorAll('.chat-message[data-status="awaiting_confirmation"]');
    if (waiting.length) {
      revealConfirmation(waiting[waiting.length - 1]);
    }
    loadModels();
    loadMcpServers();
    textarea.focus();
  });
})();
