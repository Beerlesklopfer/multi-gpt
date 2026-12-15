"""Fake-Anbieter (OpenAI-kompatibel) für Sichtprüfungen im Browser – keine echten Modelle.

    python scripts/sichtpruefung/fake_provider.py [PORT] [PROTOKOLL.jsonl]

Endpunkte unter /v1: models, chat/completions (Stream und ohne), images/generations,
images/edits, audio/transcriptions, audio/speech. Jede Anfrage landet als JSON-Zeile im
Protokoll (Pfad, Felder, ob eine Maske dabei war), damit Prüfskripte nachweisen können, was der
Browser geschickt hat.

Steuerung über die letzte Nutzernachricht:
- enthält „FEHLER“ -> HTTP 500 mit Fehlertext (Fehlerdetails im Chat),
- enthält „ABLEHNEN“ -> Antwort lehnt einen Bildwunsch ab (Knopf „Mit Bildmodell erzeugen“),
- enthält „Choral“ -> Antwort lehnt einen Songwunsch ab (Knopf „Mit Musikmodell erzeugen“),
- enthält „WERKZEUG name {json}“ -> Werkzeugaufruf (Stream); nach dem Ergebnis eine kurze
  Antwort, bei generate_image mit ``![Bild](anhang:ID)`` (Bild im Antworttext),
- sonst eine Markdown-Antwort mit Liste, Code, Formel und SVG.
"""

import io
import json
import math
import re
import struct
import sys
import threading
import time
import wave
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image, ImageDraw

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
LOG = sys.argv[2] if len(sys.argv) > 2 else "/tmp/fake_provider.jsonl"
LOCK = threading.Lock()

MODELS = ["fake-chat", "fake-image", "fake-image-2", "fake-stt", "fake-tts", "fake-music"]

ANSWER = (
    "Hier ist eine **Antwort** zum Prüfen.\n\n"
    "- erster Punkt\n- zweiter Punkt\n\n"
    "Eine Formel: $E = mc^2$.\n\n"
    "```python\nprint(6 * 7)\n```\n\n"
    '```svg\n<svg xmlns="http://www.w3.org/2000/svg" width="120" height="60">'
    '<rect width="120" height="60" rx="8" fill="#0b5cad"/>'
    '<text x="60" y="36" fill="#fff" font-size="16" text-anchor="middle">SVG</text></svg>\n```\n\n'
    "Diesen Absatz kann man markieren, um das Kontextmenü zu öffnen: Die Linde steht am Bach."
)
SONG_REFUSAL = (
    "Da ich ein Textmodell bin, kann ich dir keine Audiodatei vorspielen, aber ich kann dir ein "
    "**musikalisches Arrangement** erstellen."
)
REFUSAL = (
    "Ich kann leider keine Bilder erzeugen. Ich bin ein Textmodell und kann dir nur beschreiben, "
    "wie das Bild aussehen könnte."
)


def log(entry: dict) -> None:
    entry["t"] = time.time()
    with LOCK, open(LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def png(text: str, size=(512, 512)) -> bytes:
    image = Image.new("RGB", size, (40, 110, 190))
    draw = ImageDraw.Draw(image)
    draw.ellipse(
        (size[0] // 4, size[1] // 4, 3 * size[0] // 4, 3 * size[1] // 4), fill=(240, 200, 60)
    )
    draw.text((10, 10), text[:40], fill=(255, 255, 255))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def wav(seconds: float = 1.0) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        frames = b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / 16000)))
            for i in range(int(16000 * seconds))
        )
        w.writeframes(frames)
    return out.getvalue()


def last_user_text(messages) -> str:
    for message in reversed(messages or []):
        if message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, list):
                return " ".join(p.get("text", "") for p in content if isinstance(p, dict))
            return str(content or "")
    return ""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # stiller Server
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload).encode(), "application/json")

    def _body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _multipart(self, raw: bytes) -> dict:
        head = f"Content-Type: {self.headers.get('Content-Type')}\r\n\r\n".encode()
        message = BytesParser(policy=email_policy).parsebytes(head + raw)
        fields = {}
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            filename = part.get_filename()
            payload = part.get_payload(decode=True) or b""
            if filename and self.path.startswith("/v1/audio/transcriptions"):
                # Aufnahme aufheben, damit ein Prüfskript den Inhalt (Stille?) ansehen kann.
                with open(LOG + ".upload", "wb") as fh:
                    fh.write(payload)
            fields.setdefault(name, []).append(
                {"filename": filename, "bytes": len(payload)}
                if filename
                else payload.decode("utf-8", "replace")
            )
        return fields

    def do_GET(self):
        if self.path.rstrip("/") == "/v1/models":
            self._json(
                200, {"object": "list", "data": [{"id": m, "object": "model"} for m in MODELS]}
            )
        else:
            self._json(404, {"error": {"message": "unknown endpoint"}})

    def do_POST(self):
        raw = self._body()
        path = self.path.split("?", 1)[0]
        if path == "/v1/chat/completions":
            return self._chat(json.loads(raw or b"{}"))
        if path == "/v1/images/generations":
            body = json.loads(raw or b"{}")
            log(
                {
                    "path": path,
                    "model": body.get("model"),
                    "prompt": body.get("prompt"),
                    "size": body.get("size"),
                    "n": body.get("n"),
                }
            )
            import base64

            n = int(body.get("n") or 1)
            data = [
                {"b64_json": base64.b64encode(png(body.get("prompt") or "")).decode()}
                for _ in range(n)
            ]
            return self._json(200, {"created": int(time.time()), "data": data})
        if path == "/v1/images/edits":
            fields = self._multipart(raw)
            log(
                {
                    "path": path,
                    "fields": sorted(k for k in fields if k),
                    "mask": "mask" in fields,
                    "prompt": (fields.get("prompt") or [""])[0],
                }
            )
            import base64

            return self._json(
                200,
                {
                    "created": int(time.time()),
                    "data": [{"b64_json": base64.b64encode(png("bearbeitet")).decode()}],
                },
            )
        if path == "/v1/audio/transcriptions":
            fields = self._multipart(raw)
            log({"path": path, "fields": sorted(k for k in fields if k)})
            return self._json(200, {"text": "Hallo aus dem Mikrofon", "duration": 1.5})
        if path == "/v1/audio/speech":
            body = json.loads(raw or b"{}")
            log(
                {
                    "path": path,
                    "model": body.get("model"),
                    "input": (body.get("input") or "")[:80],
                    "voice": body.get("voice"),
                    "instructions": body.get("instructions"),
                    "seed": body.get("seed"),
                    "duration_sec": body.get("duration_sec"),
                }
            )
            return self._send(
                200, wav(3.0 if body.get("model") == "fake-music" else 1.0), "audio/wav"
            )
        self._json(404, {"error": {"message": "unknown endpoint"}})

    def _chat(self, body: dict):
        messages = body.get("messages") or []
        text = last_user_text(messages)
        last = messages[-1] if messages else {}
        log(
            {
                "path": "/v1/chat/completions",
                "model": body.get("model"),
                "stream": bool(body.get("stream")),
                "user": text[:120],
                "tools": len(body.get("tools") or []),
                "last_role": last.get("role"),
            }
        )
        if "FEHLER" in text:
            return self._json(
                500,
                {
                    "error": {
                        "message": "Simulierter Serverfehler für die Sichtprüfung",
                        "type": "server_error",
                    }
                },
            )
        call = re.search(r"WERKZEUG (\w+) (\{.*\})", text, re.S)
        if call and last.get("role") != "tool":
            return self._tool_call(body, call.group(1), call.group(2))
        answer = REFUSAL if "ABLEHNEN" in text else SONG_REFUSAL if "Choral" in text else ANSWER
        if call:  # Ergebnis des Werkzeugs liegt vor
            result = str(last.get("content") or "")
            log({"path": "tool_result", "content": result[:300]})
            ids = re.findall(r"Anhang #(\d+)", result)
            answer = "Fertig. Hier ist das Ergebnis.\n\n"
            if call.group(1) == "generate_image" and ids:
                answer += f"![Bild](anhang:{ids[0]})\n\nDas Bild steht oben im Text."
        if not body.get("stream"):
            return self._json(
                200,
                {
                    "id": "fake",
                    "object": "chat.completion",
                    "model": body.get("model"),
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": answer},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 40, "total_tokens": 60},
                },
            )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

        def emit(payload) -> None:
            self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
            self.wfile.flush()

        base = {"id": "fake", "object": "chat.completion.chunk", "model": body.get("model")}
        emit({**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]})
        for i in range(0, len(answer), 24):
            emit({**base, "choices": [{"index": 0, "delta": {"content": answer[i : i + 24]}}]})
            time.sleep(0.02)
        emit({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        emit(
            {
                **base,
                "choices": [],
                "usage": {"prompt_tokens": 20, "completion_tokens": 40, "total_tokens": 60},
            }
        )
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True


def _tool_chunks(body, name, arguments):
    base = {"id": "fake", "object": "chat.completion.chunk", "model": body.get("model")}
    yield {
        **base,
        "choices": [
            {
                "index": 0,
                "delta": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": f"call_{int(time.time() * 1000)}",
                            "type": "function",
                            "function": {"name": name, "arguments": ""},
                        }
                    ],
                },
            }
        ],
    }
    for i in range(0, len(arguments), 20):
        yield {
            **base,
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": arguments[i : i + 20]}}
                        ]
                    },
                }
            ],
        }
    yield {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}
    yield {
        **base,
        "choices": [],
        "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
    }


def tool_call(self, body, name, arguments):
    log({"path": "tool_call", "name": name, "arguments": arguments[:200]})
    if not body.get("stream"):
        return self._json(
            200,
            {
                "id": "fake",
                "object": "chat.completion",
                "model": body.get("model"),
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": name, "arguments": arguments},
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            },
        )
    self.send_response(200)
    self.send_header("Content-Type", "text/event-stream")
    self.send_header("Cache-Control", "no-cache")
    self.end_headers()
    for chunk in _tool_chunks(body, name, arguments):
        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.flush()
    self.wfile.write(b"data: [DONE]\n\n")
    self.wfile.flush()
    self.close_connection = True


Handler._tool_call = tool_call


if __name__ == "__main__":
    print(f"Fake-Anbieter auf http://127.0.0.1:{PORT}/v1, Protokoll {LOG}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
