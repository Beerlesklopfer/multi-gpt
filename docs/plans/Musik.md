# M11 Musik: Songs über den Modellserver Eliezer

Planungsstand: 2026-11-28 (umgestellt vom Entwurf vom 2026-11-27, der acestep.cpp neu in Eliezer
einbauen wollte). **Umgesetzt 2026-12-01** (Beschreibung in [Implementierung.md](../Implementierung.md),
M11). Abweichungen vom Plan: alle Songs laufen im Worker (auch kurze, kein Stream mit Lebenszeichen);
lange Songs brauchten kein neues M17, der vorhandene Job-Worker reicht. Neue Songs entstehen seit
2026-12-02 wie geplant und wie bei Bildern als Versionen der Antwort (`Message.parent`), auch über
„Neu erzeugen“ und „Bearbeiten“ (anfangs waren es weitere Songs an derselben Antwort).

## Anlass und Umfang

Der Umfang von M11 war offen (Plan.md, offene Frage 6). Anlass war das Projekt
[music-generator](https://github.com/rabbitfiremediacreation/music-generator) (Hinweis des Nutzers,
2026-11-27). Beim Abgleich mit Eliezer (2026-11-28) zeigte sich: **Eliezer erzeugt schon Musik**
(seit 2026-10-20, MiniMax Music 3 über audio.cpp). MultiGPT muss also keinen neuen Motor
anbinden, sondern die vorhandene Schnittstelle nutzen (Entscheidung des Nutzers, 2026-11-28).

Umfang:

- **Musik erzeugen** im Chat: Beschreibung (Stil, Tempo, Tonart, Stimme, Instrumente), Liedtext
  oder „Liedtext erfinden“, Länge → ein Song als Audio-Anhang der Antwort.
- **Erzeugungsdatensatz** für Musik **und Bilder**: Jede Erzeugung hält fest, womit genau sie
  entstand, und lässt sich daraus wiederholen oder abwandeln.
- Später: Songs beschreiben, längere Songs, ein zweites Musikmodell (ACE-Step).

Nicht in M11: Musiksammlung auf dem NAS, Akkorde, Cloud-Anbieter für Musik.

## Was Eliezer heute kann (Version 0.6.0)

Quelle: Eliezer-Wiki `API.md` (`POST /v1/audio/speech`) und `Status.md` (20.10.2026).

| Punkt | Stand |
|---|---|
| Modell | MiniMax Music 3 (GGUF, Q4_0) über `audiocpp_server` (audio.cpp) als Nebenprozess |
| Modellliste | `type: "music"`, `capabilities.music_generation` |
| Aufruf | `POST /v1/audio/speech` mit `model`, `input` (Liedtext, **Pflicht**, Abschnitte wie `[verse]`, `[chorus]` je auf eigener Zeile, bis 20 000 Zeichen), `instructions` (Beschreibung, **Pflicht**), `duration_sec` (1–**300**, Vorgabe des Modells bzw. 30; der Song kann früher enden), `seed` (ohne: jedes Mal ein neuer Song), `response_format` nur `wav` |
| Antwort | **synchron**: die WAV-Datei (16 Bit, Stereo, 44,1 kHz); `400`/`404` mit Fehler |
| Dauer | 30 s Song in 2 min 32 s (Modell geladen), 20 s in 1 min 20 s mit Laden (RX 7900 XTX) |
| GPU | belegt die Grafikkarte wie ein Bildmodell; Sprachmodelle mit Ladeort „auto“ weichen auf die CPU aus, andere Bild- oder Musikaufträge warten |
| Fehlt | Auftrags-API (asynchron), Abbrechen, Rückmeldung der verwendeten Werte (Seed, Modelldatei), Song beschreiben |

## Folgen für MultiGPT

- **Liedtext ist Pflicht.** Ohne Liedtext des Nutzers schreibt ihn erst das Chatmodell (eigener
  Schritt mit Kosten des Chatmodells), dann geht er an Eliezer. **Instrumental** geht ohne Text,
  nur mit Abschnittsmarken (im Versuch bestätigt) – MultiGPT bietet es als Option an.
- **Seed immer mitschicken.** MultiGPT zieht den Seed selbst, wenn keiner angegeben ist, und
  speichert ihn. Damit ist ein Song mit denselben Werten wiederholbar, ohne dass Eliezer etwas
  zurückmelden muss (prüfen: gleicher Seed → gleicher Song?).
- **Länge:** Eliezer erlaubt höchstens 300 s. Die vom Nutzer gewünschte Grenze von 20 Minuten je
  Rolle bleibt als Einstellung, wirksam ist das Minimum aus Rollengrenze und dem, was Eliezer
  kann. Längere Songs nur, wenn Eliezer sie liefert (eigenes Issue, M11-06).
- **Dauer der Anfrage:** Ein Song braucht Minuten. Kurze Songs gehen wie Bilder im Chat-Stream mit
  Lebenszeichen und langem Zeitlimit (`MUSIC_TIMEOUT_SECONDS`, wie `IMAGE_TIMEOUT_SECONDS`, LOP
  C45). Lange Songs brauchen den Worker (M17), sonst blockiert ein gunicorn-Thread zu lange.
- **Abbrechen** reicht nur bis zum Schließen der Verbindung; ob Eliezer den Song dann abbricht,
  ist offen (Issue bei Eliezer, falls nicht).

## Erzeugungsdatensatz (Musik und Bilder)

Unverändert aus dem ersten Entwurf: Modell `Generation` je Ergebnis, nur anhängend, mit
`requested` (was verlangt wurde), `resolved` (alle verwendeten Werte samt Seed und Länge),
`engine` (Anbieter, Modell, soweit bekannt Modelldatei und Version), `postprocess`, `sources`,
`variant_of`/`variant_index`, `reproducible` mit Grund. „Erneut erzeugen“ und „weitere Variante“
(Seed + 1) arbeiten nur aus `resolved`. Cloud-Bilder ohne Seed: `reproducible = nein`.

Anforderung an Eliezer (eigenes Issue, sobald M11 beginnt): in der Antwort einer Erzeugung die
verwendeten Werte melden, ohne das Format zu brechen (z. B. Kopfzeilen `X-Eliezer-Seed`,
`X-Eliezer-Model-File`, `X-Eliezer-Version` bei Audio, ein Feld `eliezer` bei Bildern).

## MultiGPT-Seite

- **Modell:** Eliezer-Modelle mit `type: "music"` bekommen die vorhandene Fähigkeit
  `AIModel.Capability.MUSIC` (`capabilities.from_catalog`).
- **Adapter:** `generate_music(model_id, lyrics, description, duration, seed)` im OpenAI-kompatiblen
  Adapter (`POST /audio/speech`), WAV als Ergebnis.
- **Chat:** Werkzeug `generate_music` für Chatmodelle und ein Modus „Musik“ im Eingabefeld (wie
  „Bild“), Rückfrage wie bei Bildern einstellbar.
- **Ergebnis:** `Attachment` vom Typ `audio` an der Antwort (MP3), Player im Chat, Herunterladen als
  MP3; „Neu erzeugen“ und „weitere Variante“ als Versionen über `Message.parent`.
- **Rechte und Kosten:** eigenes Rollenrecht „Musik“ (`Role.can_music`, Migration; Startrollen
  wie bei Bildern), Höchstlänge je Rolle (Vorgabe 20 min, gedeckelt durch
  Eliezer), Kontierung nach Sekunden Audio (`units={"audio_second": n}`), dauerhaft gespeichert
  wie andere Anhänge.
- **MCP:** `generate_music` auch über den MCP-Knoten.

## Erfahrungen aus music-generator (für ein späteres ACE-Step-Modell)

Gelten für ACE-Step 1.5 (acestep.cpp), nicht für MiniMax Music 3; aufgehoben für M11-06:
SFT-Modell klingt besser als „turbo“; `peak_clip: 0` gegen hartes Abschneiden; höchstens 600 s,
Audio-Codes auf Länge × 5 kürzen; erfundene Liedtexte brauchen die ausgeschriebene Sprache und
Temperatur ≤ 0,85; der Decoder dämpft die Höhen (Ausgleich +6 dB ab 12 kHz); Seed des
Sprachmodells mitspeichern. Quellen: `app/engines.py`, `app/klang.py` des Projekts.

## Versuch M11-02 (2026-11-28, mit dem Nutzer auf WS-JOERG)

- **Eingerichtet:** `audio-cpp/MiniMax-Music3-GGUF` (Commit `46fe77f8`, nur Q4_0: `transformer_q4_0`,
  `language_model_q4_0`, `rvq_depth_decoder_q8_0`, `condition_encoder`, `vocoder`, Konfiguration und
  Tokenizer; 13 Dateien, 8,4 GB) nach `/home/eliezer/models/audio-cpp/MiniMax-Music3-GGUF`; Freigabe in
  `[huggingface] allow`; Modell `music3` (`kind = "music"`, `vram_gb = 10`, `extra = { duration_sec = 30,
  steps = 30, cfg_scale = 1.7 }`). Das gebündelte `audiocpp_server` enthält MiniMax Music 3,
  `[backend.audiocpp]` war schon da (für `reader-de`). `eliezer download` nimmt keine Muster wie
  `config/*.json` an (Hinweis im Beispiel von Eliezer stimmt nicht) – Dateien einzeln nennen.
- **Lizenz:** MiniMax-Music3 Community License: frei nutzbar, Acceptable Use Policy (keine Rechte
  Dritter verletzen), bei Diensten für Dritte angemessene Schutzmaßnahmen (in MultiGPT: Rollenrecht,
  Rückfrage, Hinweis im Werkzeugtext), Namensnennung nur bei kommerzieller Nutzung.
- **Test:** deutsches Heimatlied (Text neu geschrieben, Strophe und Refrain), 40 s, Seed 4242, zweimal:
  **bitgleich** (SHA-256 `7a81f880…` beide Male) – gleicher Seed, gleiche Werte, gleicher Stand ergeben
  denselben Song. WAV 16 Bit, Stereo, 44,1 kHz, 7,0 MB für 40 s (≈ 10,6 MB je Minute). Zweiter Lauf mit
  geladenem Modell ≈ 3 min.
- **Höreindruck (Nutzer):** klingt künstlich, besonders das Akkordeon; vermutlich fehlen Oberwellen bzw.
  Höhen. Mit `ffmpeg -af "treble=g=6:f=12000:t=s:w=0.7,alimiter=limit=0.95"` (Höhen ab 12 kHz um 6 dB
  sanft angehoben, Spitze begrenzt) klingt es **besser**.
- **Instrumental:** geht – nur Abschnittsmarken (`[intro]`, `[instrumental]`, `[outro]`) ohne Text.
- **Länge:** 120 s angefordert, 1:32 min geliefert (zweite Strophe, `[outro]`): `duration_sec` ist eine
  Obergrenze, der Song endet früher, wenn er fertig ist. Folge: Abrechnung und Anzeige nach der
  tatsächlichen Länge der Datei; im Erzeugungsdatensatz beide Werte (angefordert, geliefert).
- **Offen (optional):** Pegelmessung über 4/8/12/16 kHz, Vergleich mit Q8_0 und mehr Schritten.

## Entscheidungen des Nutzers

- 2026-11-27: dauerhaft speichern; Kontierung nach Sekunden Audio; Höchstlänge 20 min je Rolle;
  XL frei (betraf ACE-Step; für MiniMax Music 3 ohne Bedeutung); Erzeugungsdatensatz nicht
  vorziehen, sondern mit der Musik umsetzen.
- 2026-11-28: Musik über die vorhandene Eliezer-Schnittstelle statt acestep.cpp neu anzubinden.
- 2026-11-28: **Nachbearbeitung einstellbar.** Die Höhenanhebung wird fester Teil der Umwandlung und
  ist in den Einstellungen parametrierbar (Admin, Musik): an/aus, Verstärkung dB (Vorgabe 6, Grenzen 0–12),
  Einsatzfrequenz (Vorgabe 12 kHz, 4–18 kHz), Steilheit (0,7, 0,3–1,0), Begrenzer der Spitze (0,95,
  0,5–1,0). Nur Zahlenfelder, aus denen MultiGPT die Filterkette baut – kein freier ffmpeg-Filtertext
  (Filter wie `amovie` könnten Dateien lesen). Läuft im selben ffmpeg-Durchgang wie die MP3-Umwandlung;
  die verwendeten Werte stehen im Erzeugungsdatensatz unter `postprocess`.
- 2026-11-28: **Speicherformat MP3.** Eliezer liefert nur WAV (≈ 10,6 MB je Minute); MultiGPT wandelt
  nach dem Empfang in MP3 (192 kbit/s, ≈ 1,4 MB je Minute) und speichert nur die MP3. Encoder:
  **`ffmpeg`** als Abhängigkeit des Pakets (Nutzer, 2026-11-28), Aufruf ohne Shell mit festen Argumenten
  (`-i - -codec:a libmp3lame -b:a 192k -f mp3 -`), Zeit- und Größengrenze.
- 2026-11-28: **eigenes Rollenrecht „Musik“** (nicht unter „Bilder erzeugen und bearbeiten“), ab Werk
  für Verwalter und Erwachsene.
- 2026-11-28: Auf dem Eliezer der Produktion ist **kein Musikmodell** eingerichtet (`eliezer ls`:
  Sprach-, Bild-, OCR-, Embedding-, Erkennungs- und Vorlesemodelle, keins mit `type: music`). Für
  M11-02 muss MiniMax Music 3 (`audio-cpp/MiniMax-Music3-GGUF`, Q4_0) erst eingerichtet werden;
  dazu muss das gebündelte audio.cpp das Modell `minimax_music3` enthalten (Eliezer
  `AUDIOCPP_MODELS`, Vorgabe `minimax_music3`). Nur mit OK des Nutzers.

## Stufen

| Stufe | Ergebnis | Abnahme |
|---|---|---|
| M11-01 Erzeugungsdatensatz | Modell `Generation` für Bilder und Musik, Anzeige „Einstellungen“, „Erneut erzeugen“ aus `resolved` | Bild mit Seed zweimal → gleiche Werte; Cloud-Bild `reproducible = nein` |
| M11-02 Versuch | Musikmodell auf dem Eliezer der Produktion eingerichtet (nur mit OK des Nutzers), Songs angehört: Qualität, instrumental, gleicher Seed → gleicher Song?, Laufzeit 30/60/120 s | Messwerte und Höreindruck dokumentiert |
| M11-03 Musik im Chat | Fähigkeit, Adapter, Werkzeug, Modus „Musik“, Audio-Anhang mit Player, Versionen, Rechte, Kosten, MCP; kurze Songs im Stream mit Lebenszeichen | Song im Chat, Variante mit Seed + 1, Jugendkonto ohne Recht sieht das Werkzeug nicht |
| M11-04 Liedtext erfinden | Chatmodell schreibt den Liedtext (Abschnitte, Sprache), Nutzer kann ihn vor dem Erzeugen ändern | Song aus einer Beschreibung ohne Liedtext |
| M11-05 Lange Songs | über den Worker (setzt M17 voraus), Abbrechen | 5-Minuten-Song ohne offene Seite |
| M11-06 Eliezer erweitern | Issues angelegt 2026-12-01: eliezer#5 (verwendete Werte), #6 (Abbrechen), #7 (längere Songs), #8 (ACE-Step, Song beschreiben) | je nach Umsetzung in Eliezer |
| M11-07 Doku | Wiki „Musik“, Website, Release-Notes | – |

## Offene Fragen

1. Klingen Q8_0 oder mehr Schritte hörbar besser (optional, vor M11-03)?

Keine Installation, kein Modell-Download und keine Änderung an Eliezer werden allein durch dieses
Planungsdokument ausgelöst.
