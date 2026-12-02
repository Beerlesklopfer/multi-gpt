"""Musik (M11): Modus „Musik“ im Chat und Endpunkte zu einzelnen Songs.

- Modus „Musik“: Aus ``api._stream``, wenn der Request ``"music": {...}`` enthält (nach den
  Prüfungen W und CHAT). Legt Frage (Beschreibung) und Antwort des Musikmodells an
  (``tool_state["music"]``), reiht den Song im Worker ein und beendet den Stream sofort; die
  Oberfläche lädt den Verlauf neu und fragt den Stand des Songs ab, bis er fertig ist.
- ``GET /api/music/<id>/``: Stand eines Songs (Leserecht auf den Chat).
- ``POST /api/music/<id>/cancel/``: abbrechen (wer ihn bestellt hat oder schreiben darf).
- ``POST /api/music/<id>/again/`` (``{"variant": bool}``): neu erzeugen bzw. Variante (Seed + 1).
- ``POST /api/music/lyrics/``: Liedtext vom Chatmodell (``description``, ``language``,
  ``duration_sec``, ``model`` = Chatmodell), nur zum Einsetzen ins Feld (M11-04).
"""

from __future__ import annotations

import logging

from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST

from multigpt.accounts.permissions import Action, can

from . import attachments as chat_attachments
from . import music, services, sharing
from .api import _error, _json_body, api_login_required
from .models import AIModel, Conversation, Generation, Message

logger = logging.getLogger(__name__)

MSG_ONLY_NEW = "Im Modus „Musik“ lassen sich nur neue Nachrichten senden."
MSG_NO_ATTACHMENTS = "Im Modus „Musik“ lassen sich keine Dateien anhängen."
MSG_INVALID = "Ungültige Angaben für den Modus „Musik“."
MSG_NOT_FOUND = "Song nicht gefunden."


def rerun_target(conversation: Conversation, data: dict):
    """``("regenerate", Antwort)`` bzw. ``("edit", Antwort der Frage)``, wenn „Neu erzeugen“ oder
    „Bearbeiten“ eine Antwort im Modus „Musik“ betrifft – dann wieder über das Musikmodell, als
    neue Version wie bei Bildern. Sonst ``None``."""
    if data.get("music") is not None:
        return None
    pk = data.get("message_id") if data.get("regenerate") is True else data.get("edit_of")
    if isinstance(pk, bool) or not isinstance(pk, int):
        return None
    if data.get("regenerate") is True:
        reply = conversation.messages.filter(pk=pk, role=Message.Role.ASSISTANT).first()
        return ("regenerate", reply) if reply is not None and _is_song(reply) else None
    replies = conversation.messages.filter(parent_id=pk, role=Message.Role.ASSISTANT)
    for reply in replies.order_by("-id"):
        if _is_song(reply):
            return "edit", reply
    return None


def _is_song(message: Message) -> bool:
    return isinstance((message.tool_state or {}).get("music"), dict)


def rerun(request, conversation: Conversation, data: dict, target, *, error, event_stream):
    """Neue Version: „Neu erzeugen“ gibt einen anderen Song (nächster Seed), „Bearbeiten“ der
    Frage nimmt die neue Beschreibung mit Liedtext, Länge und Seed des alten Songs."""
    user = request.user
    kind, old = target
    if kind == "edit" and not can(user, Action.UPDATE, conversation):
        return error("Du darfst in diesem Chat keine Nachrichten bearbeiten.", 403)
    content = None
    if kind == "edit":
        content = data.get("content")
        if not isinstance(content, str) or not content.strip():
            return error(music.MSG_NO_DESCRIPTION, 400)
        if data.get("attachments"):
            return error(MSG_NO_ATTACHMENTS, 400)
    try:
        assistant, generation = music.new_version(
            user, old, variant=kind == "regenerate", content=content
        )
    except music.MusicError as exc:
        return error(exc.message, exc.status)
    except services.TurnError as exc:
        return error(exc.message, exc.status)
    return event_stream(_events(assistant, generation))


def serialize(generation: Generation) -> dict:
    resolved = generation.resolved or {}
    data = {
        "id": generation.pk,
        "status": generation.status,
        "status_label": generation.get_status_display(),
        "open": generation.open,
        "message_id": generation.message_id,
        "model": generation.ai_model.display_name if generation.ai_model else "",
        "seed": resolved.get("seed"),
        "duration_sec": resolved.get("duration_sec"),
        "seconds_delivered": resolved.get("seconds_delivered"),
        "instrumental": bool(resolved.get("instrumental")),
        "variant_index": generation.variant_index,
        "error": generation.error,
        "attachment": None,
    }
    if generation.attachment_id and generation.attachment:
        data["attachment"] = chat_attachments.serialize(generation.attachment)
    return data


def stream(request, conversation: Conversation, data: dict, *, error, event_stream, parse_pk):
    user = request.user
    options = data.get("music")
    if not isinstance(options, dict):
        return error(MSG_INVALID, 400)
    if data.get("regenerate") is True or data.get("edit_of") is not None:
        return error(MSG_ONLY_NEW, 400)
    if data.get("attachments"):
        return error(MSG_NO_ATTACHMENTS, 400)
    content = data.get("content")
    if not isinstance(content, str) or not content.strip():
        return error(music.MSG_NO_DESCRIPTION, 400)
    expected_leaf, valid = parse_pk(data, "leaf")
    if not valid:
        return error("Ungültige Anfrage.", 400)
    preferred = options.get("model")
    if preferred is not None and (isinstance(preferred, bool) or not isinstance(preferred, int)):
        return error(MSG_INVALID, 400)
    lyrics = options.get("lyrics")
    if lyrics is not None and not isinstance(lyrics, str):
        return error(MSG_INVALID, 400)
    seed = options.get("seed")
    reused = None
    if not (lyrics or "").strip() and options.get("instrumental") is not True:
        # Neuer Prompt ohne Liedtext: Liedtext und Seed des letzten Songs im Zweig übernehmen
        # (anderer Stil, gleicher Text – wie Weiterarbeiten am letzten Bild).
        leaf = expected_leaf
        if leaf is None:
            leaf = services._current_leaf_id(conversation, services.Tree(conversation))
        reused = music.previous_song(conversation, leaf)
        if reused is not None:
            lyrics = (reused.resolved or {}).get("lyrics", "")
            if seed is None:
                seed = (reused.resolved or {}).get("seed")
    try:
        resolved = music.clean_request(
            user,
            content,
            lyrics,
            options.get("instrumental", False),
            options.get("duration_sec"),
            seed,
        )
    except music.MusicError as exc:
        return error(exc.message, exc.status)
    ai_model, reason = music.pick_music_model(user, preferred)
    if ai_model is None:
        return error(reason, music.reason_status(reason))
    try:
        assistant, generation = _prepare(
            user, conversation, ai_model, content, resolved, options, expected_leaf, reused
        )
    except services.TurnError as exc:
        return error(exc.message, exc.status)
    return event_stream(_events(assistant, generation))


def _prepare(user, conversation, ai_model, content, resolved, options, expected_leaf, reused=None):
    with transaction.atomic():
        Conversation.objects.select_for_update().filter(pk=conversation.pk).first()
        tree = services.Tree(conversation)
        parent_id = services._current_leaf_id(conversation, tree)
        if expected_leaf is not None and expected_leaf != parent_id:
            raise services.TurnError(sharing.STALE_MESSAGE, 409)
        services.close_pending(conversation)
        question = services.append_message(
            conversation,
            parent=parent_id,
            role=Message.Role.USER,
            content=content.strip()[: music.MAX_DESCRIPTION],
            author=user,
        )
        assistant = services.append_message(
            conversation,
            parent=question.pk,
            role=Message.Role.ASSISTANT,
            model=ai_model,
            author=user,
            status=Message.Status.COMPLETE,
            content="",
            tool_state={"music": {"lyrics": resolved["lyrics"]}},
        )
        requested = {
            "description": content.strip(),
            "lyrics": options.get("lyrics") or "",
            "instrumental": options.get("instrumental") is True,
            "duration_sec": options.get("duration_sec"),
            "seed": options.get("seed"),
            "model": options.get("model"),
        }
        if reused is not None:
            requested["lyrics_from"] = reused.pk
        generation = music.enqueue(user, assistant, ai_model, resolved, requested)
        Message.objects.filter(pk=assistant.pk).update(content=music.answer_text(generation))
        if not conversation.title:
            Conversation.objects.filter(pk=conversation.pk).update(
                title=services._title_from(content)
            )
    return assistant, generation


def _events(assistant: Message, generation: Generation):
    yield (
        "start",
        {
            "user_message_id": assistant.parent_id,
            "assistant_message_id": assistant.pk,
            "parent_id": None,
        },
    )
    yield (
        "status",
        {"text": music.answer_text(generation) + " Er erscheint hier, sobald er fertig ist."},
    )
    yield "music", serialize(generation)
    yield "usage", {"tokens_in": 0, "tokens_out": 0, "cost": None}
    yield "done", {"status": Message.Status.COMPLETE}


def _generation(request, pk: int) -> Generation | None:
    generation = (
        Generation.objects.select_related("message__conversation", "ai_model", "attachment")
        .filter(pk=pk, kind=Generation.Kind.MUSIC)
        .first()
    )
    if generation is None or not can(request.user, Action.READ, generation.message.conversation):
        return None
    return generation


def _may_change(user, generation: Generation) -> bool:
    return generation.user_id == user.pk or can(user, Action.WRITE, generation.message.conversation)


@require_GET
@api_login_required
def status(request, pk: int):
    generation = _generation(request, pk)
    if generation is None:
        return _error(MSG_NOT_FOUND, 404)
    return JsonResponse(serialize(generation))


@require_POST
@api_login_required
def cancel(request, pk: int):
    generation = _generation(request, pk)
    if generation is None:
        return _error(MSG_NOT_FOUND, 404)
    if not _may_change(request.user, generation):
        return _error("Diesen Song darfst du nicht abbrechen.", 403)
    music.cancel(generation)
    generation.refresh_from_db()
    return JsonResponse(serialize(generation))


@require_POST
@api_login_required
def again(request, pk: int):
    generation = _generation(request, pk)
    if generation is None:
        return _error(MSG_NOT_FOUND, 404)
    if not can(request.user, Action.WRITE, generation.message.conversation):
        return _error("Du darfst in diesem Chat nicht schreiben.", 403)
    data = _json_body(request)
    if data is None or not isinstance(data.get("variant", False), bool):
        return _error("Ungültige Anfrage.", 400)
    seed = data.get("seed")
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
        return _error(music.MSG_BAD_SEED, 400)
    try:
        new = music.again(request.user, generation, variant=data.get("variant", False), seed=seed)
    except music.MusicError as exc:
        return _error(exc.message, exc.status)
    return JsonResponse(serialize(new), status=201)


@require_POST
@api_login_required
def lyrics(request):
    user = request.user
    data = _json_body(request)
    if data is None:
        return _error("Ungültige Anfrage.", 400)
    raw_model = data.get("model")
    if isinstance(raw_model, bool) or not isinstance(raw_model, int):
        return _error(music.MSG_NO_CHAT_MODEL, 400)
    chat_model = AIModel.objects.select_related("provider").filter(pk=raw_model).first()
    language = data.get("language") if data.get("language") in music.LYRICS_LANGUAGES else "de"
    try:
        seconds = int(data.get("duration_sec") or music.DEFAULT_SECONDS)
    except (TypeError, ValueError):
        return _error(music.MSG_BAD_DURATION, 400)
    seconds = max(music.MIN_SECONDS, min(seconds, music.max_seconds(user)))
    try:
        text = music.invent_lyrics(user, chat_model, data.get("description"), language, seconds)
    except music.MusicError as exc:
        return _error(exc.message, exc.status)
    return JsonResponse({"lyrics": text})
