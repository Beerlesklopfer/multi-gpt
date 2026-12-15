---
title: "MultiGPT"
description: "Selbst gehostetes Multi-KI-Chatsystem für Familie und Haushalt: eigene Daten, viele Anbieter, ein Chat."
eyebrow: "Selbst gehostet · in Entwicklung · Version 0.4.3"
headline: "Ein KI-Chat für die ganze Familie – auf dem eigenen Server"
lead: "MultiGPT ist eine Web-App für das Heimnetz, über die alle im Haushalt mit verschiedenen KI-Modellen chatten – von OpenAI über Anthropic und Google bis zu lokalen Modellen auf der eigenen Grafikkarte. Chats, Konten und API-Keys bleiben dabei auf dem eigenen Server."
pillarsTitle: "Die Idee dahinter"
pillarsLead: "Das sind die Ziele für Version 1. Was davon schon umgesetzt ist, zeigen die Statusmarken weiter unten."
pillars:
  - title: "Eigene Daten"
    image: "own-data"
    text: "Oberfläche, Chatverläufe und API-Keys liegen nur auf dem eigenen Server im Heimnetz, in PostgreSQL. API-Keys werden verschlüsselt gespeichert. Nach außen gehen nur die Anfragen an die gewählten KI-Anbieter."
  - title: "Ein Chat für viele Anbieter"
    image: "providers"
    text: "Eine Oberfläche für alle angebundenen Modelle, Modellwahl pro Nachricht. Lokale Modelle vom eigenen Modellserver (oder LM Studio) laufen kostenlos mit, sobald der PC an ist."
  - title: "Familienkonten mit Rollen und Budgets"
    image: "family"
    text: "Jedes Familienmitglied hat ein eigenes Konto. Rollen legen fest, wer welche Modelle und Funktionen nutzen darf. Monatsbudgets halten die Kosten im Rahmen."
menus:
  main:
    name: "Start"
    weight: 1
---

## Für wen ist das?

Für technisch interessierte Menschen, die ihrer Familie oder ihrem Haushalt Zugang zu
KI-Modellen geben wollen, ohne für jede Person ein eigenes Abo abzuschließen und ohne die
Chats bei einem Anbieter zu sammeln. Gedacht ist MultiGPT für einen Server, der ohnehin
läuft – etwa ein NAS oder einen kleinen Heimserver mit Debian – und nur im Heimnetz
erreichbar ist.

## Was es heute schon gibt

Man kann mit eigenen API-Keys chatten: mit OpenAI, Anthropic, Google Gemini, OpenRouter
und LM Studio im Heimnetz, mit gestreamten Antworten, Modellwahl pro Nachricht, Markdown,
Formeln und Code-Hervorhebung. Dazu kommen Familienkonten mit Rollen, ein Kontenrahmen mit
Budgets, ein Vergleichsmodus für zwei oder drei Modelle, MCP-Werkzeuge mit Rückfrage,
Fragen an eigene Dokumente mit zitierfähigen Quellen (auf Wunsch komplett lokal über
LM Studio, das MultiGPT auf Wunsch selbst verwaltet), die Websuche über ein selbst gehostetes
SearXNG, verschlüsselte API-Keys, eine Verwaltung für Verwalter und ein Debian-Paket, das
Datenbank, Schema und nginx selbst einrichtet. Andere Programme wie n8n oder Claude können
MultiGPT als MCP-Server nutzen.

Installiert wird MultiGPT auf Debian 13 über eine eigene **apt-Paketquelle**; Updates kommen
dann wie gewohnt mit `apt upgrade`. Wie das geht, steht unter
[Installation]({{< relref "installation" >}}).

## Neu in 0.3.0 und 0.3.1

- **Anhänge und Bild-Eingabe:** Bilder und Dokumente in den Chat ziehen oder einfügen;
  Ortsdaten aus Fotos werden entfernt.
- **Projekte** und **geteilte Chats** mit Rechten nach RWUD.
- **Zitieren** mit Abschnitt, Seite und Absatz in DIN ISO 690, APA, Harvard, Chicago, MLA
  oder BibTeX; Abbildungen in Dokumenten werden durchsuchbar.
- **Bilder erzeugen** mit OpenAI oder Gemini.
- **Berechnungen** mit numpy, sympy und matplotlib in einer abgeschotteten Sandbox.
- **Seitenabruf** für Modelle und eine Markierung erfundener Links.
- **MCP** mit JSON-Import, Online-Status und Freigabe je Modell, dazu die
  **Fähigkeiten-Matrix** und der **Kontenrahmen** für die Kosten.
- **0.3.1:** druckfertige **Arbeitsblätter als PDF** – Lineaturen, Rechenblätter mit
  Lösungen, Sachunterricht.

Wer von 0.2 aktualisiert, findet die nötigen Schritte unter
[Installation]({{< relref "installation" >}}).

## Neu in 0.3.2 bis 0.3.6

- **MultiGPT als MCP-Server (0.3.2):** n8n, Claude Desktop oder eigene Agenten fragen Modelle,
  laden und durchsuchen Dokumente und verfolgen die Indexierung – mit dem **API-Key** eines
  Kontos, der nie mehr darf als das Konto. Seit 0.3.3 kommen Ergebnisse direkt als Text, Bild
  oder PDF zurück, seit 0.3.6 können Keys auch eigene und geteilte **Chats lesen**.
- **Modellverwaltung für LM Studio (0.3.2):** MultiGPT lädt und entlädt lokale Modelle
  selbst, nie über ein Speicherbudget für die Grafikkarte.
- **Kontextmenü im Chat (0.3.2):** markierten Text als Zitat mit Herkunft übernehmen,
  nachfragen, erklären, übersetzen. Dazu **Werkzeuge nach Bedarf**, damit auch viele
  MCP-Werkzeuge in den Kontext lokaler Modelle passen.
- **apt-Paketquelle (0.3.4)**, **Prompt-Caching** bei Anthropic, **Eingabeverlauf** mit Pfeil
  hoch/runter und eine Antwort **samt Verlauf löschen**.
- **Indexierung** mit mehreren Dokumenten gleichzeitig (0.3.5), Läufe pausieren und
  fortsetzen (0.3.6).
- **Persönliches Menü mit Profilbild** (0.3.5), **Mitteilungen** bei geteilten Chats und
  die **Versionsanzeige** (0.3.6).
- **Kosten:** Der EZB-Kurs für Dollar kommt automatisch, Konten lassen sich auf USD umstellen;
  **scipy** in der Sandbox für Berechnungen (0.3.6).

## Neu in 0.4.0

- **Runner:** ein Container auf dem eigenen Rechner (Podman rootless), in dem ein Modell wie
  ein Coding-Werkzeug arbeitet – eingesperrt, mit Terminal, Vorschau und Webserver; der
  Arbeitsstand liegt als git-Bundle auf dem Server. Geräte im Heimnetz erreicht er per `ssh`
  oder `telnet` nur, wenn der Verwalter sie freigibt, und nur mit Rückfrage. Der Webserver
  im Container ist standardmäßig im ganzen Heimnetz ohne Anmeldung erreichbar (abschaltbar,
  siehe Funktionen). Das Programm `multigpt-runner` lädt man von MultiGPT herunter; die
  Anleitung steht im Wiki unter „Runner“.
- **Schnittstelle „LM Studio“** als eigene Anbieterart, **Token pro Sekunde** und Zeit bis
  zum ersten Token im Kopf jeder Antwort, eine **Austausch-Frage**, wenn der Grafikspeicher
  voll ist, und die **Denktiefe je Modell**.
- **Scratchpad auf dem Server** für Dateien aus Werkzeugaufrufen und das **Neuverbinden von
  MCP-Servern** im Chat.

Mehr dazu unter [Funktionen]({{< relref "features" >}}).

## Neu in 0.4.1


- **Eigener Modellserver Eliezer** (Rust) statt LM Studio für den Rechner mit der Grafikkarte:
  Chat-, Bild-, Sprach- und Embedding-Modelle mit Speicherschätzung; dazu eine
  **Hub-Suche** im Admin, die zeigt, welche Modellvariante in den Speicher passt.
- **Bilder bearbeiten:** angehängte Bilder verändern, auch mit Maske, Varianten, am letzten Bild
  weiterarbeiten, eigene Auflösung, einzelne Versionen löschen, lokale Bilder mit FLUX.2 klein,
  dazu klassische Bearbeitung ohne Bildmodell (zuschneiden, skalieren, drehen, Text, Collage).
- **Sprache:** Frage einsprechen und Antworten vorlesen lassen, lokal oder über OpenAI.
- **Runner:** Container-Logs je Sitzung, ein Volumen `/data` für Caches und Ergebnisse,
  eigene Arbeits-Images per `multigpt-runner images add`.
- **Websuche** mit Suchanfragen aus dem Gesprächsverlauf, **Werkzeugauswahl** als aufklappbare
  Liste, **Preisvorschläge** für Cloud-Modelle und auswertbare **Fehlerdetails** im Chat.

## Neu in 0.4.2


- **Projekte teilen:** ein ganzes Projekt mit Konten oder Gruppen teilen, mit denselben Rechten
  wie bei Chats. Die Freigabe gilt für alle Chats des Projekts, auch für später angelegte;
  einzelne Chats bleiben auf Wunsch privat. Empfänger sehen Anweisungen und Chats nur lesend.
- **Anmeldenamen ohne Groß- und Kleinschreibung:** „Anna“ und „anna“ sind dasselbe Konto, die
  Login-Sperre zählt alle Schreibweisen zusammen.
- **Verwaltung auf der Kommandozeile:** `mgpt-ctl` setzt Preise (aus der LiteLLM-Preisliste),
  Budgets, Einstellungen von Anbietern und Modellen und prüft die Sandbox – ohne Admin-Seite.
- **Sicherung:** `mgpt-ctl backup` legt Datenbank, Medien und Konfiguration in ein Archiv, auf
  Wunsch täglich per Timer; Installation, Update und Entfernen sind im Container geprüft.

## Neu in 0.4.3


- **Musik:** Songs aus Beschreibung und Liedtext lokal auf dem eigenen Modellserver Eliezer
  erzeugen (MiniMax Music 3, bis 5 Minuten), Liedtext auch vom Chatmodell, instrumental möglich.
  Der Song entsteht im Hintergrund und erscheint als MP3 an der Antwort; mit gespeichertem Seed
  lässt er sich wiederholen oder abwandeln, wie bei Bildern als Versionen der Antwort.
- **Audio-Einstellungen:** Mikrofon wählen, Pegeltest und Probeaufnahme; fast stumme Aufnahmen
  gehen nicht mehr an die Spracherkennung, die sonst Text erfindet.
- **Anbieter ohne Guthaben** gehen offline statt in der Auswahl zu bleiben; Bilder dürfen ab Werk
  bis 20 Minuten brauchen.

Geplant sind danach Hintergrund-Aufträge und das eigentliche Scratchpad, siehe [Roadmap]({{< relref "roadmap" >}}).

## Stand

Mit OpenAI und lokalen Modellen läuft es bereits echt, die übrigen Cloud-Anbieter sind bisher
überwiegend simuliert getestet; Installation und Update sind in einem frischen Debian 13 im
Container geprüft, der Docker-Build ist ungetestet. Docker für den Runner gibt es nicht, nur Podman. Hintergrund-Aufträge und
das eigentliche Scratchpad folgen – Details in der [Roadmap]({{< relref "roadmap" >}}).

## Technik in einem Satz

Python und Django 5.2 hinter gunicorn, PostgreSQL mit pgvector als einzige Datenbank,
Oberfläche aus Django-Templates und etwas Vanilla-JavaScript, kein Node-Buildschritt,
keine CDNs. Mehr dazu unter [Architektur]({{< relref "architecture" >}}).
