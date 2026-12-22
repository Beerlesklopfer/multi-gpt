# MultiGPT

Lokales Multi-KI-Chatsystem für die Familie: ein Django-Server, über den alle im
Haushalt mit verschiedenen KI-Anbietern (online und lokal über LM Studio) chatten.
Daten liegen in PostgreSQL mit pgvector.

## Installation per apt

Fertige Pakete für Debian 13 (amd64) kommen aus einer eigenen, signierten Paketquelle:

```sh
sudo install -d -m 0755 /etc/apt/keyrings
curl -fsSL https://multigpt.bernau.family/apt/multi-gpt.gpg \
  | sudo tee /etc/apt/keyrings/multi-gpt.gpg >/dev/null
sudo tee /etc/apt/sources.list.d/multi-gpt.sources >/dev/null <<'EOF'
Types: deb
URIs: https://multigpt.bernau.family/apt
Suites: stable
Components: main
Architectures: amd64
Signed-By: /etc/apt/keyrings/multi-gpt.gpg
EOF
sudo apt update
sudo apt install multi-gpt
```

Fingerabdruck des Signierschlüssels: `8822 DF96 2A10 31EC AD6A  6F40 3DE7 6675 16FC 28FF`
(prüfen mit `gpg --show-keys /etc/apt/keyrings/multi-gpt.gpg`). Updates kommen mit
`sudo apt update && sudo apt upgrade`. PostgreSQL mit pgvector, die Fragen bei der
Installation und alles Weitere beschreibt die
[Installationsanleitung](https://multigpt.bernau.family/installation/).
Jedes Paket liegt außerdem am [GitHub-Release](https://github.com/Beerlesklopfer/multi-gpt/releases).

## MCP-Server

MultiGPT ist selbst ein **MCP-Server** (Model Context Protocol): KI-Werkzeuge wie Claude Code,
Claude Desktop oder andere MCP-Clients greifen damit auf ein MultiGPT-Konto zu.
*MultiGPT also acts as an MCP server (Streamable HTTP at `/mcp/`) for external MCP clients.*

- **Endpunkt:** `https://<server>/mcp/` (Streamable HTTP); für ältere Clients der
  HTTP+SSE-Transport unter `/mcp/sse`. Code: `multigpt/node/` (`views.mcp_endpoint`, `sse.py`),
  Tests: `tests/test_node_mcp.py`.
- **Anmeldung:** API-Key des Kontos als Bearer-Token. Keys legt man auf der Seite „API-Keys“ an
  oder mit `mgpt-ctl apikey create <konto> --name … --scopes chat.ask,docs.read`; der Key wird
  einmal angezeigt und nur als Hash gespeichert, Rechte höchstens im Rahmen der Rolle.
- **Werkzeuge je Scope:** Modelle fragen (`chat.ask`), Chats lesen (`chat.read`), Dokumente
  suchen und lesen (`docs.read`), hochladen und löschen (`docs.write`), Indexierungsläufe
  steuern und überwachen (`index.control`), erzeugte Dateien abholen (`files.read`), Werkzeuge
  wie `create_pdf` direkt aufrufen (`tools.run`), Verbrauch abfragen (`usage.read`).
  Jeder Aufruf steht im Audit-Log (ohne Inhalte), Aufrufe werden gedrosselt.

Beispiel für Claude Code:

```sh
claude mcp add --transport http multigpt https://<server>/mcp/ \
  --header "Authorization: Bearer <API-Key>"
```

Umgekehrt kann MultiGPT im Chat auch selbst fremde MCP-Server als Werkzeuge nutzen
(Verwaltung unter „MCP-Server“ im Admin, Code in `multigpt/chat/mcp/`).

## Entwicklung

Voraussetzungen: Debian 13 (oder ähnlich), Python 3.12+, PostgreSQL mit pgvector
lokal auf dem Unix-Socket.

```sh
make db-create install migrate user dev
```

- `db-create` legt einmalig (per `sudo -u postgres`) eine Rolle für den eigenen
  Systemnutzer, die DB `multigpt` und die Extension `vector` an.
- `install` erzeugt `.venv` und `.env` (aus `.env.example`, mit generierten Schlüsseln).
- `user` legt einen Superuser an, `dev` startet den Entwicklungsserver.

Alle Ziele zeigt `make help`, z. B. `make test`, `make lint`, `make run` (gunicorn).

## Paketbau

```sh
make deb
```

Das `.deb` landet im übergeordneten Ordner. Für Veröffentlichungen genügt
`make release VERSION=x.y.z` und der Push des Tags: GitHub Actions (`package.yml`) baut
das Paket auf Debian 13, legt das GitHub-Release an und aktualisiert die apt-Quelle
(`website.yml`, `scripts/apt-repo.sh`, die letzten drei Versionen). Signiert wird mit dem
Repository-Secret `APT_SIGNING_KEY`.

## Dokumentation

- [docs/Plan.md](docs/Plan.md) – Ziele, Architektur, Meilensteine
- [docs/Implementierung.md](docs/Implementierung.md) – Arbeitspakete und Entscheidungen
