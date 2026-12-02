"""Musik (M11): Songs über ein Musikmodell (Eliezer, MiniMax Music 3), Erzeugungsdatensatz.

Ablauf (gleich für Modus „Musik“, Werkzeug ``generate_music`` und MCP): ``enqueue`` legt einen
Erzeugungsdatensatz (``Generation``, Art Musik) an der Antwort an und reiht einen Job
(``generate_music``) ein. Der Worker (``run_job``) lädt das Modell, holt die WAV-Datei
(``adapter.generate_music``), wandelt sie mit ffmpeg in MP3 und hebt dabei die Höhen an
(Einstellungen im Admin, Abschnitt „Musik“), hängt die MP3 als Audio an die Antwort und bucht
die tatsächliche Länge in Sekunden (``audio_second``). Ein Song braucht Minuten; die Seite fragt
den Stand ab (``api_music``) und lädt den Verlauf neu, wenn er fertig ist – auch nach dem
Schließen der Seite läuft er weiter.

- **Seed** zieht MultiGPT selbst, wenn keiner angegeben ist, und speichert ihn: gleicher Seed,
  gleiche Werte und gleicher Stand des Modellservers ergeben denselben Song (bitgleich geprüft
  2026-11-28). „Neu erzeugen“ wiederholt ``resolved``, „weitere Variante“ nimmt Seed + 1.
- **Liedtext** ist beim Modell Pflicht; instrumental gehen nur Abschnittsmarken. Ohne Liedtext
  schreibt ihn ein Chatmodell (``invent_lyrics``, M11-04), der Nutzer kann ihn vorher ändern.
- **Länge:** ``duration_sec`` ist eine Obergrenze (der Song endet früher, wenn er fertig ist);
  wirksam ist das Kleinere aus Rollengrenze (``Role.music_max_seconds``) und dem, was das Modell
  kann (``ENGINE_MAX_SECONDS``).
- **Abbrechen:** Der Job wird markiert; der Worker gibt den Song auf. Eliezer rechnet einen
  begonnenen Song zu Ende (keine Abbruch-Schnittstelle, Issue bei Eliezer).
- **Rechte:** Rollenrecht „Musik erzeugen“ (``Action.MUSIC``) plus Modellfreigabe und Budget.
- **Lizenz** MiniMax Music 3 (Community License, Acceptable Use Policy): keine geschützten
  Liedtexte oder Stimmen Dritter – steht im Werkzeugtext und im Hinweis des Modus.
"""

from __future__ import annotations

import io
import logging
import random
import subprocess
import threading
import time
import wave

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from multigpt.accounts import usage
from multigpt.accounts.permissions import Action, can, model_permitted

from . import attachments as chat_attachments
from . import model_manager, tooling
from . import status as provider_status
from .models import AIModel, Attachment, ChatSettings, Generation, Job, Message
from .providers import registry
from .providers.base import ChatMessage, Delta, Error, ProviderError, ToolSpec, Usage

logger = logging.getLogger(__name__)

TOOL_NAME = "generate_music"
TOOL_LABEL = "Musik erzeugen"
MAX_DESCRIPTION = 2000
MAX_LYRICS = 20000
MIN_SECONDS = 10
DEFAULT_SECONDS = 120
# Was das Modell höchstens kann (Eliezer: duration_sec 1–300). Längere Songs erst, wenn Eliezer
# sie liefert (Issue, M11-06).
ENGINE_MAX_SECONDS = 300
SEED_MAX = 2**31 - 1
MAX_SONGS_PER_ANSWER = 3
INSTRUMENTAL_LYRICS = "[Intro]\n[Instrumental]\n[Outro]"
# Abschnittsmarken in der Schreibweise der Modellkarte von MiniMax Music 3 (groß, eigene Zeile);
# deutsche und klein geschriebene Eingaben werden darauf abgebildet.
SECTION_TAGS = {
    "intro": "Intro",
    "verse": "Verse",
    "strophe": "Verse",
    "pre-chorus": "Pre-Chorus",
    "pre chorus": "Pre-Chorus",
    "prechorus": "Pre-Chorus",
    "chorus": "Chorus",
    "refrain": "Chorus",
    "post-chorus": "Post-Chorus",
    "post chorus": "Post-Chorus",
    "bridge": "Bridge",
    "instrumental": "Instrumental",
    "inst": "Instrumental",
    "zwischenspiel": "Instrumental",
    "solo": "Solo",
    "outro": "Outro",
    "hook": "Hook",
    "interlude": "Interlude",
    "break": "Break",
}
MP3_BITRATE = "192k"
FFMPEG_TIMEOUT = 600
MP3_MAX_BYTES = 128 * 1024 * 1024
LYRICS_LANGUAGES = {"de": "Deutsch", "en": "Englisch"}
REPRODUCIBLE_NOTE = (
    "Gleicher Seed, gleiche Werte und gleicher Stand des Modellservers ergeben denselben Song."
)

MSG_NOT_ALLOWED = "Musik erzeugen ist für dieses Konto nicht freigegeben."
MSG_NO_MODEL = "Es ist kein Musikmodell eingerichtet oder freigegeben."
MSG_OFFLINE = "{provider} ist offline. Musik ist gerade nicht möglich."
MSG_NO_DESCRIPTION = "Bitte den Song beschreiben (Stil, Stimme, Instrumente, Tempo)."
MSG_DESCRIPTION_TOO_LONG = f"Die Beschreibung ist zu lang (höchstens {MAX_DESCRIPTION} Zeichen)."
MSG_NEED_LYRICS = (
    "Bitte einen Liedtext eintragen, „Liedtext erfinden“ wählen oder „Instrumental“ ankreuzen."
)
MSG_LYRICS_TOO_LONG = f"Der Liedtext ist zu lang (höchstens {MAX_LYRICS} Zeichen)."
MSG_BAD_DURATION = "Ungültige Länge."
MSG_BAD_SEED = f"Der Seed muss eine ganze Zahl von 0 bis {SEED_MAX} sein."
MSG_TOO_MANY = f"Höchstens {MAX_SONGS_PER_ANSWER} Songs je Antwort."
MSG_FAILED = "Der Song konnte nicht erzeugt werden."
MSG_CONVERT_FAILED = "Der Song konnte nicht in MP3 umgewandelt werden."
MSG_NO_FFMPEG = "ffmpeg fehlt auf dem Server; Songs lassen sich nicht umwandeln."
MSG_CANCELLED = "Abgebrochen."
MSG_LYRICS_FAILED = "Der Liedtext konnte nicht erzeugt werden."
MSG_NO_CHAT_MODEL = "Für den Liedtext ist kein Chatmodell nutzbar."


# Songwunsch an ein Chatmodell (Hinweis „Mit Musikmodell erzeugen“ im Eingabefeld, music_mode.js);
# gleiche Muster in Python (getestet) und JavaScript. „Liedtext“ allein löst nichts aus.
REQUEST_PATTERNS = [
    r"\b(schreib|mach|erzeug|erstell|generier|komponier|sing|spiel|vertone|produzier)\w*\s+"
    r"(mir\s+|uns\s+)?(bitte\s+)?(ein|eine|einen|den|das|die|dieses|diesen)?\s*"
    r"([\w„“\"'-]+\s+){0,3}(\w*(lied|song|choral|hymne|ballade|melodie|schlager)|musik\w*)\b",
    r"\bvertone\w*\b",
    r"\b(write|make|create|generate|compose|sing|produce)\s+(me\s+|us\s+)?(an?\s+|the\s+)?"
    r"([\w'-]+\s+){0,3}(song|tune|track|ballad|anthem|hymn|music)\b",
]
# Ablehnung eines Chatmodells („kann dir keine Audiodatei vorspielen“): Ablehnung und ein Wort
# aus der Musik in den ersten 400 Zeichen.
REFUSAL_PATTERN = (
    r"(can(?:no|['\u2019])t|cannot|unable to|not able to|don't have the ability|"
    r"kann\b[^.]{0,30}\bkeine?\s|nicht in der lage|"
    r"kann\b[^.]{0,40}\bnicht\s+(?:erzeugen|erstellen|generieren|singen|vorspielen|abspielen))"
)
REFUSAL_MUSIC_WORD = (
    r"(audio|song|music|sound|lied|musik|audiodatei|tondatei|mp3|singen|vorspielen|vertonen)"
)
REFUSAL_HEAD = 400


class MusicError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


# --- Modelle --------------------------------------------------------------------------


def candidate_models(user) -> list[AIModel]:
    qs = AIModel.objects.filter(
        capability=AIModel.Capability.MUSIC, active=True, provider__active=True
    ).select_related("provider")
    return [m for m in qs if model_permitted(user, m)]


def ordered_models(user) -> list[AIModel]:
    """Nutzbare Musikmodelle der Rolle, das Standardmodell der Einstellungen zuerst."""
    models = candidate_models(user)
    default_id = (
        ChatSettings.objects.filter(pk=ChatSettings.SINGLETON_PK)
        .values_list("default_music_model_id", flat=True)
        .first()
    )
    models.sort(key=lambda m: (m.pk != default_id, m.sort_order, m.display_name.lower()))
    return models


def blocked_reason(user, ai_model: AIModel) -> str:
    """Budget oder offline (gespeicherter Status, kein Netzaufruf); leer = frei."""
    if not can(user, Action.USE_MODEL, ai_model):
        return usage.blocked_reason(user, ai_model) or usage.BUDGET_EXHAUSTED_MESSAGE
    online, available = provider_status.model_state(ai_model)
    if not (online and available):
        return MSG_OFFLINE.format(provider=ai_model.provider.name)
    return ""


def pick_music_model(user, preferred_id: int | None = None) -> tuple[AIModel | None, str]:
    """(Musikmodell, "") oder (None, Grund). Eine ausdrückliche Wahl gilt ohne Ersatz."""
    if not can(user, Action.MUSIC):
        return None, MSG_NOT_ALLOWED
    models = ordered_models(user)
    if preferred_id is not None:
        models = [m for m in models if m.pk == preferred_id]
    first_reason = ""
    for ai_model in models:
        reason = blocked_reason(user, ai_model)
        if not reason:
            return ai_model, ""
        first_reason = first_reason or reason
    return None, first_reason or MSG_NO_MODEL


def selectable_models(user) -> list[AIModel]:
    if not can(user, Action.MUSIC):
        return []
    return [m for m in ordered_models(user) if not blocked_reason(user, m)]


def reason_status(reason: str) -> int:
    if reason == MSG_NO_MODEL:
        return 409
    if reason.endswith(MSG_OFFLINE.split("}", 1)[1]):
        return 503
    return 403


def max_seconds(user) -> int:
    """Längster Song für ``user``: Rollengrenze, gedeckelt durch das Modell."""
    role = getattr(user, "role", None)
    limit = getattr(role, "music_max_seconds", None) or ENGINE_MAX_SECONDS
    return max(MIN_SECONDS, min(int(limit), ENGINE_MAX_SECONDS))


def tool_needs_confirmation() -> bool:
    return bool(
        ChatSettings.objects.filter(pk=ChatSettings.SINGLETON_PK)
        .values_list("music_tool_confirm", flat=True)
        .first()
    )


# --- Anfrage prüfen ------------------------------------------------------------------


def _int(value, name_error: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise MusicError(name_error)
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise MusicError(name_error) from None
    if isinstance(value, float) and value != number:
        raise MusicError(name_error)
    return number


def normalize_tags(lyrics: str) -> str:
    """Abschnittsmarken einheitlich wie in der Modellkarte (``[Verse]``, ``[Chorus]`` …), je auf
    eigener Zeile; Nummern („[Strophe 2]“) fallen weg. Unbekannte Marken bleiben unverändert."""
    import re

    lines = []
    for line in str(lyrics or "").replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        match = re.fullmatch(r"\[\s*([A-Za-zÄÖÜäöü -]+?)\s*\d*\s*\]", stripped)
        if match:
            name = SECTION_TAGS.get(match.group(1).strip().lower())
            if name:
                stripped = f"[{name}]"
        lines.append(stripped if match else line.rstrip())
    return "\n".join(lines).strip()


def clean_request(
    user, description, lyrics=None, instrumental=False, duration=None, seed=None
) -> dict:
    """Prüfen und vervollständigen: ``resolved`` (Beschreibung, Liedtext, instrumental, Länge,
    Seed). Ohne Seed zieht MultiGPT einen. Fehler als ``MusicError``."""
    description = " ".join(str(description or "").split())
    if not description:
        raise MusicError(MSG_NO_DESCRIPTION)
    if len(description) > MAX_DESCRIPTION:
        raise MusicError(MSG_DESCRIPTION_TOO_LONG)
    if not isinstance(instrumental, bool):
        raise MusicError("Ungültige Angabe für „Instrumental“.")
    text = normalize_tags(lyrics)
    if len(text) > MAX_LYRICS:
        raise MusicError(MSG_LYRICS_TOO_LONG)
    if instrumental and not text:
        text = INSTRUMENTAL_LYRICS
    if not text:
        raise MusicError(MSG_NEED_LYRICS)
    limit = max_seconds(user)
    seconds = _int(duration, MSG_BAD_DURATION)
    seconds = min(limit, DEFAULT_SECONDS) if seconds is None else seconds
    if not MIN_SECONDS <= seconds <= limit:
        raise MusicError(f"Die Länge muss zwischen {MIN_SECONDS} und {limit} Sekunden liegen.")
    seed_value = _int(seed, MSG_BAD_SEED)
    if seed_value is None:
        seed_value = random.SystemRandom().randint(0, SEED_MAX)
    if not 0 <= seed_value <= SEED_MAX:
        raise MusicError(MSG_BAD_SEED)
    return {
        "description": description,
        "lyrics": text,
        "instrumental": instrumental,
        "duration_sec": seconds,
        "seed": seed_value,
    }


# --- Nachbearbeitung (ffmpeg) --------------------------------------------------------


def postprocess_settings() -> dict:
    """Werte aus den Einstellungen; daraus baut ``filter_chain`` die Filterkette (nur Zahlen,
    nie freier Filtertext)."""
    row = ChatSettings.load()
    return {
        "treble": bool(row.music_treble),
        "gain_db": round(float(row.music_treble_gain_db), 2),
        "freq_hz": int(round(float(row.music_treble_freq_khz) * 1000)),
        "width": round(float(row.music_treble_width), 2),
        "limiter": round(float(row.music_limiter), 3),
        "format": "mp3",
        "bitrate": MP3_BITRATE,
    }


def filter_chain(pp: dict) -> str:
    """ffmpeg-Filter für die Höhenanhebung, leer ohne Anhebung. Werte begrenzt wie im Admin."""
    if not pp.get("treble"):
        return ""
    gain = min(12.0, max(0.0, float(pp["gain_db"])))
    freq = min(18000, max(4000, int(pp["freq_hz"])))
    width = min(1.0, max(0.3, float(pp["width"])))
    limit = min(1.0, max(0.5, float(pp["limiter"])))
    return f"treble=g={gain:g}:f={freq}:t=s:w={width:g},alimiter=limit={limit:g}"


def to_mp3(wav: bytes, pp: dict) -> bytes:
    """WAV → MP3 (192 kbit/s) in einem ffmpeg-Durchgang, ohne Shell, mit Zeit- und Größengrenze."""
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", "pipe:0"]
    chain = filter_chain(pp)
    if chain:
        command += ["-af", chain]
    command += ["-codec:a", "libmp3lame", "-b:a", MP3_BITRATE, "-f", "mp3", "pipe:1"]
    try:
        done = subprocess.run(  # noqa: S603 - feste Argumente, keine Shell
            command, input=wav, capture_output=True, timeout=FFMPEG_TIMEOUT, check=False
        )
    except FileNotFoundError:
        raise MusicError(MSG_NO_FFMPEG, 500) from None
    except subprocess.TimeoutExpired:
        raise MusicError(MSG_CONVERT_FAILED, 500) from None
    if done.returncode != 0 or not done.stdout or len(done.stdout) > MP3_MAX_BYTES:
        logger.warning("ffmpeg fehlgeschlagen (Code %s)", done.returncode)
        raise MusicError(MSG_CONVERT_FAILED, 500)
    return done.stdout


def wav_seconds(wav: bytes) -> float:
    """Länge einer WAV-Datei in Sekunden (0, wenn sie sich nicht lesen lässt)."""
    try:
        with wave.open(io.BytesIO(wav)) as reader:
            rate = reader.getframerate()
            return reader.getnframes() / rate if rate else 0.0
    except (wave.Error, EOFError):
        return 0.0


def clock(seconds: float) -> str:
    total = int(round(seconds))
    return f"{total // 60}:{total % 60:02d}"


# --- Einreihen, Abbrechen, Wiederholen ----------------------------------------------


def enqueue(
    user,
    message: Message,
    ai_model: AIModel,
    resolved: dict,
    requested: dict | None = None,
    *,
    variant_of: Generation | None = None,
) -> Generation:
    """Erzeugungsdatensatz und Job anlegen (Musik läuft immer im Worker)."""
    with transaction.atomic():
        index = 0
        if variant_of is not None:
            root = variant_of.variant_of or variant_of
            index = 1 + max(
                [root.variant_index] + list(root.variants.values_list("variant_index", flat=True))
            )
            variant_of = root
        generation = Generation.objects.create(
            kind=Generation.Kind.MUSIC,
            user=user,
            message=message,
            ai_model=ai_model,
            requested=requested if requested is not None else dict(resolved),
            resolved=resolved,
            engine={
                "provider": ai_model.provider.name,
                "provider_kind": ai_model.provider.kind,
                "model": ai_model.model_id,
            },
            variant_of=variant_of,
            variant_index=index,
        )
        job = Job.objects.create(
            kind=Job.Kind.GENERATE_MUSIC, payload={"generation_id": generation.pk}
        )
        generation.job = job
        generation.save(update_fields=["job"])
    logger.info(
        "Song %s eingereiht (Nachricht %s, Modell %s, %d s)",
        generation.pk,
        message.pk,
        ai_model.pk,
        resolved["duration_sec"],
    )
    return generation


def cancel(generation: Generation) -> bool:
    """Song abbrechen: wartend sofort, laufend an der nächsten Prüfstelle des Workers."""
    if not generation.open:
        return False
    with transaction.atomic():
        row = Generation.objects.select_for_update().get(pk=generation.pk)
        if not row.open:
            return False
        if row.job_id:
            Job.objects.filter(pk=row.job_id).update(cancel_requested=True)
        if row.status == Generation.Status.PENDING:
            row.status = Generation.Status.CANCELLED
            row.error = MSG_CANCELLED
            row.finished = timezone.now()
            row.save(update_fields=["status", "error", "finished"])
            if row.job_id:
                Job.objects.filter(pk=row.job_id, status=Job.Status.PENDING).delete()
            _update_answer(row)
    generation.refresh_from_db()
    return True


def previous_song(conversation, leaf_id: int | None) -> Generation | None:
    """Der letzte Song im angezeigten Zweig bis ``leaf_id`` (neuer Prompt im Modus „Musik“ ohne
    Liedtext: Liedtext und Seed werden übernommen, wie Weiterarbeiten am letzten Bild)."""
    if leaf_id is None:
        return None
    rows = {
        row["id"]: row
        for row in conversation.messages.values("id", "parent_id", "role", "tool_state")
    }
    current = rows.get(leaf_id)
    while current is not None:
        state = current["tool_state"] if isinstance(current["tool_state"], dict) else {}
        if current["role"] == Message.Role.ASSISTANT and isinstance(state.get("music"), dict):
            song = latest_song(Message(pk=current["id"]))
            if song is not None:
                return song
        current = rows.get(current["parent_id"])
    return None


def latest_song(reply: Message) -> Generation | None:
    """Der jüngste Song einer Antwort (Werte für eine neue Version)."""
    return (
        Generation.objects.filter(message=reply, kind=Generation.Kind.MUSIC)
        .select_related("ai_model")
        .order_by("-created", "-id")
        .first()
    )


def new_version(
    user, reply: Message, *, variant: bool, content: str | None = None, seed: int | None = None
) -> tuple[Message, Generation]:
    """Neue Version einer Antwort im Modus „Musik“ – wie bei Bildern ein neuer Zweig im Baum
    (Versionen ‹ 1/2 ›), mit den Werten des letzten Songs (``resolved``).

    - ``variant``: nächster Seed (anderer Song); sonst derselbe Seed (gleicher Song).
    - ``content``: Frage bearbeitet – neue Frage-Version mit dieser Beschreibung, Liedtext,
      Länge und Seed bleiben.
    - ``seed``: ausdrücklich gewählter Seed (Feld an der Karte), sonst wie oben.
    """
    from . import services  # spät: services bindet music beim Laden ein

    previous = latest_song(reply)
    if previous is None:
        raise MusicError("Zu dieser Antwort gibt es keinen Song.", 409)
    ai_model, reason = pick_music_model(user, previous.ai_model_id)
    if ai_model is None:
        raise MusicError(reason, reason_status(reason))
    resolved = {k: v for k, v in (previous.resolved or {}).items() if k != "seconds_delivered"}
    resolved["duration_sec"] = min(int(resolved.get("duration_sec") or 0), max_seconds(user))
    if resolved["duration_sec"] < MIN_SECONDS:
        raise MusicError(MSG_BAD_DURATION)
    resolved["lyrics"] = normalize_tags(resolved.get("lyrics", ""))
    if seed is not None:
        if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= SEED_MAX:
            raise MusicError(MSG_BAD_SEED)
        resolved["seed"] = seed
    elif variant:
        resolved["seed"] = (int(resolved.get("seed") or 0) + 1) % (SEED_MAX + 1)
    if content is not None:
        description = " ".join(content.split())
        if not description:
            raise MusicError(MSG_NO_DESCRIPTION)
        if len(description) > MAX_DESCRIPTION:
            raise MusicError(MSG_DESCRIPTION_TOO_LONG)
        resolved["description"] = description
    conversation = reply.conversation
    question = conversation.messages.filter(pk=reply.parent_id, role=Message.Role.USER).first()
    if question is None:
        raise MusicError("Zu dieser Antwort gibt es keine Frage.", 409)
    requested = {
        "again_of": previous.pk,
        "variant": variant,
        "edited": content is not None,
        "seed": seed,
    }
    with transaction.atomic():
        type(conversation).objects.select_for_update().filter(pk=conversation.pk).first()
        services.close_pending(conversation)
        parent = question.pk
        if content is not None:
            parent = services.append_message(
                conversation,
                parent=question.parent_id,
                role=Message.Role.USER,
                content=resolved["description"],
                author=user,
            ).pk
        assistant = services.append_message(
            conversation,
            parent=parent,
            role=Message.Role.ASSISTANT,
            model=ai_model,
            author=user,
            status=Message.Status.COMPLETE,
            content="",
            tool_state={"music": {"lyrics": resolved.get("lyrics", "")}},
        )
        generation = enqueue(user, assistant, ai_model, resolved, requested, variant_of=previous)
        Message.objects.filter(pk=assistant.pk).update(content=answer_text(generation))
        type(conversation).objects.filter(pk=conversation.pk).update(updated=timezone.now())
    return assistant, generation


def again(user, generation: Generation, *, variant: bool, seed: int | None = None) -> Generation:
    """Knöpfe an der Karte: „Wiederholen“ (gleicher Seed), „Weitere Variante“ (Seed + 1) bzw.
    „Mit diesem Seed“, jeweils als neue Version der Antwort."""
    if generation.kind != Generation.Kind.MUSIC:
        raise MusicError("Nur Songs lassen sich hier neu erzeugen.")
    _, new = new_version(user, generation.message, variant=variant, seed=seed)
    return new


def open_count(message: Message) -> int:
    """Songs an der Antwort, die noch laufen oder warten (Grenze je Antwort)."""
    return Generation.objects.filter(
        message=message,
        kind=Generation.Kind.MUSIC,
        status__in=(Generation.Status.PENDING, Generation.Status.RUNNING),
    ).count()


# --- Text der Antwort ----------------------------------------------------------------


def answer_text(generation: Generation) -> str:
    """Text einer Antwort im Modus „Musik“ (geht später auch an Chatmodelle)."""
    resolved = generation.resolved or {}
    name = generation.ai_model.display_name if generation.ai_model else "Musikmodell"
    kind = "Instrumentalstück" if resolved.get("instrumental") else "Song"
    note = ""
    if (generation.requested or {}).get("lyrics_from"):
        note = " Liedtext und Seed vom letzten Song übernommen."
    if generation.status == Generation.Status.DONE:
        length = clock(resolved.get("seconds_delivered") or 0)
        return f"{kind} erzeugt mit {name} ({length} min, Seed {resolved.get('seed')}).{note}"
    if generation.status == Generation.Status.FAILED:
        return f"{kind} mit {name} fehlgeschlagen: {generation.error or MSG_FAILED}"
    if generation.status == Generation.Status.CANCELLED:
        return f"{kind} mit {name} abgebrochen."
    limit = clock(resolved.get("duration_sec") or 0)
    return f"{kind} wird mit {name} erzeugt (bis {limit} min).{note}"


def _update_answer(generation: Generation) -> None:
    """Antworten des Modus „Musik“ (``tool_state["music"]``) tragen den Stand im Text."""
    message = Message.objects.filter(pk=generation.message_id).first()
    if message is None or "music" not in (message.tool_state or {}):
        return
    status = (
        Message.Status.ERROR
        if generation.status == Generation.Status.FAILED
        else Message.Status.COMPLETE
    )
    Message.objects.filter(pk=message.pk).update(content=answer_text(generation), status=status)


# --- Worker ----------------------------------------------------------------------------


# Eliezer lehnt einen Song mit „insufficient_memory“ ab, solange ein anderes Modell gerade lädt
# (statt zu warten); auch ein kurz belegter Modellrechner. Dann einige Male neu versuchen.
LOAD_RETRIES = 4
LOAD_RETRY_SECONDS = 30
_RETRY_HINTS = ("speicher", "memory", "gerade in benutzung", "überlastet", "busy")


def _retryable(error) -> bool:
    if isinstance(error, model_manager.SwapPossible):
        return False
    if isinstance(error, model_manager.ModelUnavailable):
        text = error.message.lower()
    elif isinstance(error, ProviderError):
        if getattr(error, "status", None) in (409, 429, 503):
            return True
        text = str(error).lower()
    else:
        return False
    return any(hint in text for hint in _RETRY_HINTS)


class _Interrupted(Exception):
    """Worker endet (SIGTERM): Job wieder einreihen, der Song beginnt später neu."""


def _fail(generation: Generation, message: str) -> str:
    generation.status = Generation.Status.FAILED
    generation.error = message
    generation.finished = timezone.now()
    generation.save(update_fields=["status", "error", "finished"])
    _update_answer(generation)
    return message


def _cancelled(generation: Generation) -> str:
    generation.status = Generation.Status.CANCELLED
    generation.error = MSG_CANCELLED
    generation.finished = timezone.now()
    generation.save(update_fields=["status", "error", "finished"])
    _update_answer(generation)
    return MSG_CANCELLED


def _job_cancelled(job: Job) -> bool:
    return not Job.objects.filter(pk=job.pk, cancel_requested=False).exists()


def _stopped(job: Job, generation: Generation, extract) -> str:
    """Abbruch (Markierung am Job) oder Ende des Workers (Job wieder einreihen)."""
    if _job_cancelled(job):
        logger.info("Song %s abgebrochen (Modellserver rechnet ggf. weiter)", generation.pk)
        return _cancelled(generation)
    Generation.objects.filter(pk=generation.pk).update(
        status=Generation.Status.PENDING, started=None
    )
    raise extract.Interrupted()


def run_job(job: Job, should_stop) -> str:
    """Handler des Workers (``Job.Kind.GENERATE_MUSIC``). Fehler landen am Datensatz, der Job
    endet immer als erledigt (ein Song wird nicht von selbst wiederholt: er kostet Minuten
    Grafikkarte). Nur beim Beenden des Workers wird der Job wieder eingereiht."""
    from .rag import extract

    generation = (
        Generation.objects.select_related("ai_model__provider", "user__role", "message")
        .filter(pk=(job.payload or {}).get("generation_id"))
        .first()
    )
    if generation is None:
        return "Erzeugung nicht mehr vorhanden."
    if not generation.open:
        return "Erzeugung schon beendet."
    if _job_cancelled(job):
        return _cancelled(generation)
    user, ai_model = generation.user, generation.ai_model
    if user is None or ai_model is None:
        return _fail(generation, MSG_FAILED)
    reason = ""
    if not can(user, Action.MUSIC):
        reason = MSG_NOT_ALLOWED
    elif not can(user, Action.USE_MODEL, ai_model):
        reason = usage.blocked_reason(user, ai_model) or usage.BUDGET_EXHAUSTED_MESSAGE
    if reason:
        return _fail(generation, reason)
    resolved = generation.resolved
    generation.status = Generation.Status.RUNNING
    generation.started = timezone.now()
    generation.save(update_fields=["status", "started"])
    adapter = registry.get_adapter(ai_model.provider)
    for attempt in range(1, LOAD_RETRIES + 1):
        outcome: dict = {}

        def work(outcome=outcome):
            try:
                with model_manager.use(ai_model, interactive=False):
                    outcome["wav"] = adapter.generate_music(
                        ai_model.model_id,
                        resolved["lyrics"],
                        resolved["description"],
                        resolved["duration_sec"],
                        resolved["seed"],
                    )
            except Exception as exc:  # noqa: BLE001 - wird im Worker-Thread ausgewertet
                outcome["error"] = exc

        thread = threading.Thread(target=work, name=f"music-{generation.pk}", daemon=True)
        thread.start()
        while thread.is_alive():
            thread.join(1.0)
            if thread.is_alive() and should_stop():
                return _stopped(job, generation, extract)
        error = outcome.get("error")
        if error is None or attempt == LOAD_RETRIES or not _retryable(error):
            break
        logger.info(
            "Song %s: Modellrechner belegt (Versuch %d von %d), neuer Versuch in %d s",
            generation.pk,
            attempt,
            LOAD_RETRIES,
            LOAD_RETRY_SECONDS,
        )
        waited = 0.0
        while waited < LOAD_RETRY_SECONDS:
            time.sleep(1.0)
            waited += 1.0
            if should_stop():
                return _stopped(job, generation, extract)
    error = outcome.get("error")
    if isinstance(error, model_manager.ModelUnavailable):
        return _fail(generation, error.message)
    if isinstance(error, NotImplementedError):
        return _fail(generation, "Dieser Anbieter kann keine Musik erzeugen.")
    if isinstance(error, ProviderError):
        if getattr(error, "retryable", False):
            provider_status.invalidate(ai_model.provider_id)
        return _fail(generation, str(error) or MSG_FAILED)
    if error is not None:
        logger.error("Song %s: unerwarteter Fehler %s", generation.pk, type(error).__name__)
        return _fail(generation, MSG_FAILED)
    if _job_cancelled(job):
        return _cancelled(generation)
    wav = outcome["wav"]
    seconds = wav_seconds(wav)
    pp = postprocess_settings()
    try:
        mp3 = to_mp3(wav, pp)
    except MusicError as exc:
        return _fail(generation, exc.message)
    return _store(generation, mp3, seconds, pp)


def _store(generation: Generation, mp3: bytes, seconds: float, pp: dict) -> str:
    message, ai_model = generation.message, generation.ai_model
    attachment = Attachment(
        message=message,
        owner=None,  # erzeugt, nicht hochgeladen
        conversation=message.conversation,
        kind=Attachment.Kind.AUDIO,
        mime_type="audio/mpeg",
        size=len(mp3),
        original_name=f"song-{generation.pk}.mp3",
        generated_by_model=ai_model,
    )
    try:
        with transaction.atomic():
            attachment.file.save(f"song-{generation.pk}.mp3", ContentFile(mp3), save=False)
            attachment.save()
            resolved = {**generation.resolved, "seconds_delivered": round(seconds, 2)}
            Generation.objects.filter(pk=generation.pk).update(
                status=Generation.Status.DONE,
                attachment=attachment,
                resolved=resolved,
                postprocess=pp,
                reproducible=True,
                reproducible_reason=REPRODUCIBLE_NOTE,
                finished=timezone.now(),
                error="",
            )
    except Exception:
        chat_attachments.delete_files([attachment], immediately=True)
        raise
    generation.refresh_from_db()
    _book(attachment, generation.user, ai_model, seconds)
    _update_answer(generation)
    logger.info(
        "Song %s fertig (Anhang %s, %.1f s, %d Bytes)",
        generation.pk,
        attachment.pk,
        seconds,
        len(mp3),
    )
    return f"Song {clock(seconds)} min"


def _book(attachment, user, ai_model, seconds: float) -> None:
    try:
        from multigpt.billing import booking

        booking.book_attachment(
            attachment, ai_model, {"audio_second": max(1, round(seconds))}, user=user
        )
    except Exception as exc:  # noqa: BLE001 - Buchung darf den Song nicht verlieren
        logger.error(
            "Buchung für Song (Modell %s) fehlgeschlagen: %s", ai_model.pk, type(exc).__name__
        )


# --- Liedtext erfinden (M11-04) ------------------------------------------------------

LYRICS_SYSTEM = (
    "Du schreibst Liedtexte für ein Musikmodell. Schreibe einen neuen, eigenen Liedtext – nie "
    "einen bestehenden geschützten Text. Gliedere ihn mit Abschnittsmarken, jede auf einer "
    "eigenen Zeile: [Verse], [Chorus], [Bridge], am Anfang optional [Intro], am Ende [Outro]. "
    "Kurze, singbare Zeilen mit Reim. Gib nur den Liedtext mit den Marken aus, ohne Titel, "
    "ohne Erklärung, ohne Anführungszeichen."
)


def invent_lyrics(user, chat_model: AIModel, description: str, language: str, seconds: int) -> str:
    """Liedtext vom Chatmodell (kostet wie eine Chatantwort). Fehler als ``MusicError``."""
    description = " ".join(str(description or "").split())
    if not description:
        raise MusicError(MSG_NO_DESCRIPTION)
    if len(description) > MAX_DESCRIPTION:
        raise MusicError(MSG_DESCRIPTION_TOO_LONG)
    if not can(user, Action.MUSIC):
        raise MusicError(MSG_NOT_ALLOWED, 403)
    if chat_model is None or chat_model.capability != AIModel.Capability.CHAT:
        raise MusicError(MSG_NO_CHAT_MODEL, 409)
    if not can(user, Action.USE_MODEL, chat_model):
        raise MusicError(usage.blocked_reason(user, chat_model) or MSG_NO_CHAT_MODEL, 403)
    sections = (
        "zwei Strophen und einen Refrain" if seconds <= 150 else "drei Strophen, Refrain und Bridge"
    )
    prompt = (
        f"Sprache: {LYRICS_LANGUAGES.get(language, 'Deutsch')}. Länge: etwa {clock(seconds)} "
        f"Minuten, also {sections}.\nBeschreibung des Songs: {description}"
    )
    adapter = registry.get_adapter(chat_model.provider)
    parts: list[str] = []
    used = None
    try:
        with model_manager.use(chat_model, interactive=True):
            for event in adapter.stream(
                chat_model.model_id,
                [ChatMessage(role="user", content=prompt)],
                system=LYRICS_SYSTEM,
                temperature=0.8,
            ):
                if isinstance(event, Delta):
                    parts.append(event.text)
                elif isinstance(event, Usage):
                    used = event
                elif isinstance(event, Error):
                    raise MusicError(event.message or MSG_LYRICS_FAILED, 502)
    except model_manager.ModelUnavailable as exc:
        raise MusicError(exc.message, 503) from None
    except MusicError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.info("Liedtext nicht erzeugt: %s", type(exc).__name__)
        raise MusicError(MSG_LYRICS_FAILED, 502) from None
    if used is not None:
        try:
            from multigpt.billing import booking

            booking.book_service(user, chat_model, {}, usage=used)
        except Exception as exc:  # noqa: BLE001
            logger.error("Buchung Liedtext fehlgeschlagen: %s", type(exc).__name__)
    text = clean_lyrics("".join(parts))
    if not text:
        raise MusicError(MSG_LYRICS_FAILED, 502)
    return text[:MAX_LYRICS]


def clean_lyrics(text: str) -> str:
    """Denkspuren, Codezäune und Leerzeilenhaufen entfernen; Marken klein schreiben."""
    import re

    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S | re.I)
    text = re.sub(r"^```[a-z]*\s*$", "", text, flags=re.M)
    lines = []
    for line in text.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        marker = re.fullmatch(r"\[\s*([A-Za-zÄÖÜäöü ]+?)\s*(\d+)?\s*\]", stripped)
        if marker:
            name = marker.group(1).lower()
            name = {"strophe": "verse", "refrain": "chorus", "intro": "intro"}.get(name, name)
            stripped = f"[{name}]"
        lines.append(stripped)
    return normalize_tags(re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip())


# --- Werkzeug für Chatmodelle -------------------------------------------------------

HINT = (
    "Mit dem Werkzeug generate_music erzeugst du Songs; der Song entsteht im Hintergrund und "
    "erscheint nach einigen Minuten als Audio an deiner Antwort. Schreibe den Liedtext selbst "
    "(neu, nie einen geschützten Text Dritter) mit Abschnittsmarken [Verse], [Chorus] usw.; "
    "gemeinfreie Lieder (z. B. alte Volks- und Kirchenlieder) dürfen wörtlich übernommen werden."
)


def system_hint(bindings) -> str:
    return HINT if TOOL_NAME in (bindings or {}) else ""


def _tool_available(user, ai_model) -> bool:
    model, _ = pick_music_model(user)
    return model is not None


def _tool_run(user, arguments: dict, sources) -> tooling.BuiltinResult:
    args = arguments if isinstance(arguments, dict) else {}
    message = sources.message
    music_model, reason = pick_music_model(user)
    if music_model is None:
        return tooling.BuiltinResult(reason, True)
    if Generation.objects.filter(message=message, kind=Generation.Kind.MUSIC).count() >= (
        MAX_SONGS_PER_ANSWER
    ):
        return tooling.BuiltinResult(MSG_TOO_MANY, True)
    try:
        resolved = clean_request(
            user,
            args.get("description"),
            args.get("lyrics"),
            args.get("instrumental") is True,
            args.get("duration_sec"),
            None,
        )
    except MusicError as exc:
        return tooling.BuiltinResult(exc.message, True)
    generation = enqueue(user, message, music_model, resolved, dict(args))
    return tooling.BuiltinResult(
        f"Der Song wird im Hintergrund erzeugt (Erzeugung #{generation.pk}, Modell "
        f"{music_model.display_name}, bis {clock(resolved['duration_sec'])} min, Seed "
        f"{resolved['seed']}). Er braucht einige Minuten und erscheint dann als Audio an dieser "
        "Antwort; der Nutzer kann ihn dort abbrechen, neu erzeugen oder eine Variante wählen. "
        "Sage das kurz und gib den Liedtext nicht noch einmal aus."
    )


TOOL_SPEC = ToolSpec(
    name=TOOL_NAME,
    description=(
        "Erzeugt einen Song (Gesang und Musik) mit einem Musikmodell; er erscheint nach einigen "
        "Minuten als Audio an der Antwort. Nutze es, wenn der Nutzer ein Lied, einen Song oder "
        "Musik hören möchte. Kostet Zeit und Geld: je Wunsch ein Song."
    ),
    parameters={
        "type": "object",
        "properties": {
            "description": {
                "type": "string",
                "description": "Stil und Klang auf Englisch: Genre, Stimmung, Stimme (male/female "
                "vocal), Instrumente, Tempo in BPM, Sprache des Gesangs.",
            },
            "lyrics": {
                "type": "string",
                "description": "Liedtext mit Abschnittsmarken je auf eigener Zeile ([Intro], "
                "[Verse], [Chorus], [Bridge], [Outro]). Bei instrumental leer lassen.",
            },
            "instrumental": {"type": "boolean", "description": "Ohne Gesang."},
            "duration_sec": {
                "type": "integer",
                "description": f"Höchstlänge in Sekunden ({MIN_SECONDS}–{ENGINE_MAX_SECONDS}); "
                "der Song kann früher enden. Standard 120.",
            },
        },
        "required": ["description"],
    },
)


def register() -> None:
    tooling.register_builtin(
        tooling.BuiltinTool(
            name=TOOL_NAME,
            label=TOOL_LABEL,
            spec=TOOL_SPEC,
            available=_tool_available,
            run=_tool_run,
            confirm=tool_needs_confirmation,
        )
    )


register()
