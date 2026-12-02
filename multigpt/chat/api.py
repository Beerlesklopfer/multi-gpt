"""JSON- und SSE-Endpunkte des Chats (M3, Vertrag m3-contract).

Fehler vor dem Stream kommen immer als JSON ``{"error": "<Text>"}``.
Fremde Chats (kein READ) -> 404, damit ihre Existenz nicht sichtbar wird;
lesbar, aber ohne Schreibrecht -> 403. Geteilte Chats (RWUD, sharing.py):
Senden und Neu erzeugen brauchen W, Bearbeiten (``edit_of``) zusätzlich U;
Versionen umschalten genügt R (eigene Ansicht je Konto).
"""

import json
from functools import wraps

from django.http import JsonResponse, StreamingHttpResponse
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from multigpt.accounts import usage
from multigpt.accounts.permissions import Action, applicable_shares, can, model_permitted

from . import (
    api_images,
    model_manager,
    notices,
    projects,
    reasoning,
    services,
    sharing,
    status,
    tooling,
    websearch,
)
from . import attachments as chat_attachments
from . import sources as source_refs
from .mcp import status as mcp_status
from .models import AIModel, Conversation, Message, ToolCall
from .providers.base import short_error
from .rag import chat as rag_chat
from .rag import search as rag_search

MAX_COLLECTIONS = 50


def _error(message: str, status: int) -> JsonResponse:
    return JsonResponse({"error": message}, status=status)


def api_login_required(view):
    """Wie login_required, aber mit JSON-403 statt Weiterleitung."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated or not request.user.is_active:
            return _error("Nicht angemeldet.", 403)
        return view(request, *args, **kwargs)

    return wrapper


def _json_body(request) -> dict | None:
    if not request.body:
        return {}
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _get_conversation(request, pk: int) -> Conversation | None:
    conversation = Conversation.objects.filter(pk=pk).first()
    if conversation is None or not can(request.user, Action.READ, conversation):
        return None
    # Geteilte Chats: angezeigter Zweig und neue Nachrichten je Betrachter.
    return sharing.bind_viewer(conversation, request.user)


def _get_chat_model(user, raw) -> tuple[AIModel | None, JsonResponse | None]:
    """Modell aus der Anfrage laden und prüfen: (Modell, None) oder (None, Fehler)."""
    try:
        pk = int(raw)
    except (TypeError, ValueError):
        return None, _error("Bitte ein Modell wählen.", 400)
    ai_model = AIModel.objects.select_related("provider").filter(pk=pk).first()
    if ai_model is None or ai_model.capability != AIModel.Capability.CHAT:
        return None, _error("Unbekanntes Modell.", 400)
    err = _model_denied(user, ai_model)
    if err:
        return None, err
    return ai_model, None


def _model_denied(user, ai_model: AIModel) -> JsonResponse | None:
    """403, wenn ``user`` das Modell nicht nutzen darf – mit eigenem Text, wenn
    nur das ausgeschöpfte Monatsbudget sperrt (M6-03)."""
    if can(user, Action.USE_MODEL, ai_model):
        return None
    if model_permitted(user, ai_model):
        # Text je Abrechnungskonto bzw. Gesamtbudget (billing.budgets).
        return _error(usage.blocked_reason(user, ai_model) or usage.BUDGET_EXHAUSTED_MESSAGE, 403)
    return _error("Dieses Modell steht dir nicht zur Verfügung.", 403)


def _serialize_tool_call(tool_call: ToolCall) -> dict:
    return {
        "id": tool_call.pk,
        "server": tooling.server_label(tool_call),
        "tool": tool_call.tool,
        "arguments": tool_call.arguments,
        "status": tool_call.status,
        "result": tool_call.result_text[: tooling.EVENT_RESULT_CHARS],
        "duration_ms": tool_call.duration_ms,
        "attachment_ids": [a.pk for a in tool_call.attachments.all()],
    }


def _serialize_message(message: Message, user=None) -> dict:
    """``user``: Betrachter; bestimmt den Zitierstil der Quellen."""
    return {
        "id": message.pk,
        "role": message.role,
        "content": message.content,
        "model": message.model.display_name if message.model else None,
        "model_id": message.model_id,
        "status": message.status,
        "error": message.error,
        # Technische Details nur für den Besitzer des Chats (nicht für Empfänger
        # geteilter Chats, nicht für Verwalter).
        "error_detail": message.error_detail
        if user is not None and message.conversation.user_id == user.pk
        else {},
        "created": message.created.isoformat(),
        "parent_id": message.parent_id,
        "sibling_ids": message.sibling_ids,
        "sibling_index": message.sibling_index,
        "sibling_count": message.sibling_count,
        "tool_calls": [_serialize_tool_call(tc) for tc in message.tool_calls.all()],
        "sources": source_refs.serialize_all(message.sources.all(), user),
        "notices": message.notices,
        "web_search_notice": message.web_search_notice,
        "attachments": [
            chat_attachments.serialize(a)
            for a in getattr(message, "display_attachments", None)
            or list(message.attachments.all())
        ],
    }


# --- Endpunkte --------------------------------------------------------------------


def _serialize_model(m: AIModel, loading: set[int] | frozenset = frozenset()) -> dict:
    online, available = status.model_state(m)
    return {
        "id": m.pk,
        "display_name": m.display_name,
        "provider": m.provider.name,
        "provider_id": m.provider_id,
        "is_local": m.provider.is_local,
        "supports_tools": m.supports_tools,
        "supports_vision": m.supports_vision,
        # Stufen der Denktiefe (reasoning.py), null = kein einstellbares Reasoning.
        "reasoning_levels": reasoning.levels_for(m),
        # Vorgabe des Modells (AIModel.default_reasoning_effort), "" = keine.
        "reasoning_default": m.default_reasoning_effort,
        # MCP-Freigabe des Verwalters: None = alle Server der Rolle, sonst die
        # erlaubten IDs (leer bei „kein“). Durchgesetzt wird auf dem Server.
        "mcp_access": m.mcp_access,
        "mcp_server_ids": (
            None
            if m.mcp_access == AIModel.McpAccess.ALL
            else sorted(s.pk for s in m.mcp_servers.all())
            if m.mcp_access == AIModel.McpAccess.SELECTED
            else []
        ),
        # Nach dem letzten gespeicherten Status (M4-03); nicht-lokale immer True.
        "online": online,
        "available": available,
        # Wird gerade geladen (Modellverwaltung, LOP C27): „wird geladen …“ in der Auswahl.
        "loading": m.pk in loading,
        # Monatsbudget ausgeschöpft und Modell kostenpflichtig (M6-03): ausgrauen.
        "blocked_by_budget": getattr(m, "blocked_by_budget", False),
        "budget_reason": getattr(m, "budget_reason", ""),
        # Abrechnungskonto und Preis, dezent als title in der Auswahl.
        "billing_title": getattr(m, "billing_title", ""),
        # Kurzvorstellung beim Wechsel auf ein lokales Modell (chat/model_cards.py).
        "intro": m.intro,
    }


@require_GET
@api_login_required
def models_list(request):
    models = services.chat_models_for(request.user)
    loading = model_manager.loading_ids({m.provider_id for m in models if m.provider.is_local})
    return JsonResponse([_serialize_model(m, loading) for m in models], safe=False)


@require_GET
@api_login_required
def mcp_servers_list(request):
    """Aktive MCP-Server, die das Konto nutzen darf. Voreinstellung nach Rolle
    (Plan 8g): Alle erlaubten Server sind eingeschaltet, außer zuletzt offline
    geprüften (``online`` false, Ursache in ``error``; gespeicherter Stand, kein
    Netzaufruf)."""
    from .mcp.reconnect import allowed_server

    return JsonResponse(
        [
            {
                "id": s.pk,
                "name": s.name,
                "reconnect_url": reverse("chat:api_mcp_reconnect", args=[s.pk])
                if allowed_server(request.user, s)
                else None,
                "default_enabled": not mcp_status.known_offline(s),
                "online": not mcp_status.known_offline(s),
                "error": s.last_error if mcp_status.known_offline(s) else None,
            }
            for s in tooling.available_servers(request.user)
        ],
        safe=False,
    )


@require_POST
@api_login_required
def mcp_server_reconnect(request, pk: int):
    from .mcp import reconnect as mcp_reconnect
    from .mcp.errors import McpError
    from .models import McpServer

    server = McpServer.objects.filter(pk=pk, active=True).first()
    if server is None or not can(request.user, Action.USE_MCP_SERVER, server):
        return _error("MCP-Server nicht gefunden.", 404)
    if not mcp_reconnect.allowed_server(request.user, server):
        return _error("Du darfst diese MCP-Verbindung nicht neu aufbauen.", 403)
    data = _json_body(request)
    if data is None:
        return _error("Ungültige Anfrage.", 400)
    conversation = None
    conversation_id, valid = _optional_pk(data, "conversation")
    if not valid:
        return _error("Ungültiger Chat.", 400)
    if conversation_id is not None:
        conversation = _get_conversation(request, conversation_id)
        if conversation is None:
            return _error("Chat nicht gefunden.", 404)
        if not can(request.user, Action.WRITE, conversation):
            return _error("Du darfst in diesem Chat nicht schreiben.", 403)
    try:
        return JsonResponse(mcp_reconnect.reconnect_server(request.user, server, conversation))
    except PermissionError as exc:
        return _error(str(exc), 403)
    except McpError as exc:
        mcp_status.mark_failed(server, exc)
        return _error(str(exc), 502)


@require_GET
@api_login_required
def provider_status(request):
    """Status aller aktiven Anbieter mit Statusprüfung (Plan 8a, 15 s Cache in der DB)."""
    providers = status.refresh_all()
    loading = model_manager.loading_ids({p.pk for p in providers if p.is_local})
    by_provider: dict[int, list[str]] = {}
    for provider_id, name in AIModel.objects.filter(pk__in=loading).values_list(
        "provider_id", "display_name"
    ):
        by_provider.setdefault(provider_id, []).append(name)
    data = [status.serialize(p) for p in providers]
    for item, provider in zip(data, providers, strict=True):
        # Namen der Modelle, die dieser Anbieter gerade lädt (LOP C27), sonst leer.
        item["loading"] = sorted(by_provider.get(provider.pk, []))
    return JsonResponse(data, safe=False)


@require_GET
@api_login_required
def mcp_status_view(request):
    """Verwalter: zuletzt offline geprüfte MCP-Server (LOP A2), für die Statusleiste."""
    if not mcp_status.shows_offline_warning(request.user):
        return _error("Nur für Verwalter.", 403)
    return JsonResponse(mcp_status.offline_for(request.user), safe=False)


def _check_model_reachable(ai_model: AIModel) -> JsonResponse | None:
    """Anbieter online und (lokal) Modell gemeldet? Sonst Fehler (M4-05)."""
    provider = ai_model.provider
    if not (provider.check_status or status.known_offline(provider)):
        return None
    status.refresh(provider)  # nur bei veraltetem Status ein Netzaufruf
    online, available = status.model_state(ai_model)
    if not online:
        cause = short_error(provider.last_error)
        return _error(
            f"{provider.name} ist offline{f' ({cause})' if cause else ''}. Bitte ein anderes "
            "Modell wählen oder es später erneut versuchen.",
            503,
        )
    if not available:
        return _error(
            f"Das Modell „{ai_model.display_name}“ wird von {provider.name} "
            "derzeit nicht angeboten.",
            409,
        )
    return None


@require_POST
@api_login_required
def conversation_create(request):
    if not can(request.user, Action.CHAT):
        return _error("Chatten ist für dieses Konto nicht freigegeben.", 403)
    data = _json_body(request)
    if data is None:
        return _error("Ungültige Anfrage.", 400)
    default_model = None
    if data.get("default_model") is not None:
        default_model, err = _get_chat_model(request.user, data["default_model"])
        if err:
            return err
    # „Neuer Chat im Projekt“ (chat/projects.py): nur eigene Projekte.
    project = None
    if data.get("project") is not None:
        project = projects.get_own_project(request.user, data["project"])
        if project is None:
            return _error(projects.MSG_NOT_FOUND, 404)
    conversation = Conversation.objects.create(
        user=request.user, default_model=default_model, project=project
    )
    return JsonResponse(
        {
            "id": conversation.pk,
            "title": conversation.title,
            "url": reverse("chat:conversation", args=[conversation.pk]),
        },
        status=201,
    )


@require_http_methods(["GET", "POST"])
@api_login_required
def messages(request, pk: int):
    conversation = _get_conversation(request, pk)
    if conversation is None:
        return _error("Chat nicht gefunden.", 404)
    if request.method == "GET":
        return _path_response(conversation, request.user)
    return _stream(request, conversation)


def _path_response(conversation: Conversation, user=None) -> JsonResponse:
    path = services.visible_messages(conversation)
    user = user or conversation.user
    return JsonResponse([_serialize_message(m, user) for m in path], safe=False)


def _optional_pk(data: dict, key: str) -> tuple[int | None, bool]:
    """(Wert, gültig): fehlend/None -> (None, True); sonst nur echte Ganzzahlen."""
    value = data.get(key)
    if value is None:
        return None, True
    if isinstance(value, bool) or not isinstance(value, int):
        return None, False
    return value, True


@require_POST
@api_login_required
def branch(request, pk: int):
    """Version umschalten: ``{"message_id": <pk>}`` -> current_leaf = neuestes
    Blatt unter dieser Nachricht; Antwort wie GET messages. Beim Besitzer ist
    das der Hauptpfad; Empfänger eines geteilten Chats schalten nur ihre eigene
    Ansicht um (``sharing``), dafür genügt Lesen. ``adopt_model`` ändert das
    Standardmodell des Chats und braucht Schreibrecht."""
    conversation = _get_conversation(request, pk)
    if conversation is None:
        return _error("Chat nicht gefunden.", 404)
    if conversation.user_id == request.user.pk:
        pass  # Besitzer: Hauptpfad
    elif not applicable_shares(request.user, conversation).exists():
        # z. B. Einsicht durch Verwalter: nur lesen, keine eigene Ansicht
        return _error("Du darfst in diesem Chat nicht schreiben.", 403)
    data = _json_body(request)
    if data is None:
        return _error("Ungültige Anfrage.", 400)
    message_id, valid = _optional_pk(data, "message_id")
    # adopt_model (Vergleichsmodus): Modell der gewählten Antwort wird Standardmodell.
    adopt_model = data.get("adopt_model", False)
    if not valid or message_id is None or not isinstance(adopt_model, bool):
        return _error("Ungültige Anfrage.", 400)
    if adopt_model and not can(request.user, Action.WRITE, conversation):
        return _error("Du darfst in diesem Chat nicht schreiben.", 403)
    try:
        services.switch_branch(conversation, message_id, adopt_model=adopt_model)
    except services.TurnError as exc:
        return _error(exc.message, exc.status)
    return _path_response(conversation, request.user)


@require_http_methods(["DELETE"])
@api_login_required
def message_delete(request, pk: int, message_id: int):
    """Antwort samt Frage und allem danach löschen (``services.delete_exchange``); mit
    ``?scope=version`` nur diese Antwortversion (``services.delete_version``), ``?scope=others``
    alle anderen Versionen dieser Nachricht (``services.delete_other_versions``).
    Braucht das Löschrecht am Chat (Besitzer bzw. D); Antwort wie GET messages."""
    conversation = _get_conversation(request, pk)
    if conversation is None:
        return _error("Chat nicht gefunden.", 404)
    if not can(request.user, Action.DELETE, conversation):
        return _error("Du darfst in diesem Chat nichts löschen.", 403)
    scope = request.GET.get("scope")
    version_only = scope in ("version", "others")
    try:
        if scope == "others":
            services.delete_other_versions(conversation, message_id)
        elif scope == "version":
            services.delete_version(conversation, message_id)
        else:
            services.delete_exchange(conversation, message_id)
    except services.TurnError as exc:
        return _error(exc.message, exc.status)
    notices.notify_owner(
        conversation,
        request.user,
        notices.VERSION_DELETED if version_only else notices.EXCHANGE_DELETED,
    )  # A15
    return _path_response(conversation, request.user)


def _parse_collections(user, raw) -> tuple[list[int], JsonResponse | None]:
    """``collections`` (M7): Sammlungen für die Dokumentsuche dieser Antwort.

    Fehlt/leer -> keine Dokumentsuche. Kein int-Array -> 400; eine nicht
    lesbare oder unbekannte Sammlung -> 404 (Existenz fremder Sammlungen bleibt
    verborgen). Die Suche filtert den Zugriff zusätzlich in SQL.
    """
    if raw is None:
        return [], None
    if not isinstance(raw, list) or not all(
        isinstance(x, int) and not isinstance(x, bool) for x in raw
    ):
        return [], _error("Ungültige Auswahl der Sammlungen.", 400)
    ids = list(dict.fromkeys(raw))
    if not ids:
        return [], None
    if len(ids) > MAX_COLLECTIONS:
        return [], _error("Zu viele Sammlungen gewählt.", 400)
    if rag_search.readable_collections(user).filter(pk__in=ids).count() != len(ids):
        return [], _error("Sammlung nicht gefunden.", 404)
    if not rag_chat.search_ready():
        return [], _error("Die Dokumentsuche ist derzeit nicht eingerichtet.", 409)
    return ids, None


def _stream(request, conversation: Conversation):
    user = request.user
    if not can(user, Action.WRITE, conversation):
        return _error("Du darfst in diesem Chat nicht schreiben.", 403)
    if not can(user, Action.CHAT):
        return _error("Chatten ist für dieses Konto nicht freigegeben.", 403)
    data = _json_body(request)
    if data is None:
        return _error("Ungültige Anfrage.", 400)
    rerun = api_images.rerun_target(conversation, data)
    if rerun is not None:
        # Neu erzeugen bzw. Bearbeiten einer Bildantwort: wieder über das Bildmodell.
        return api_images.rerun(
            request, conversation, data, rerun, error=_error, event_stream=_event_stream
        )
    from . import api_music  # Modus „Musik“ (M11), späte Einbindung gegen Importzyklen

    music_rerun = api_music.rerun_target(conversation, data)
    if music_rerun is not None:
        # Neu erzeugen bzw. Bearbeiten einer Song-Antwort: wieder über das Musikmodell.
        return api_music.rerun(
            request, conversation, data, music_rerun, error=_error, event_stream=_event_stream
        )
    if data.get("music") is not None:
        # Modus „Musik“ (M11): Song im Worker, ohne Chatmodell.
        return api_music.stream(
            request,
            conversation,
            data,
            error=_error,
            event_stream=_event_stream,
            parse_pk=_optional_pk,
        )
    if data.get("image") is not None:
        # Modus „Bild“ (M9-01): direkt an das Bildmodell, ohne Chatmodell.
        return api_images.stream(
            request,
            conversation,
            data,
            error=_error,
            event_stream=_event_stream,
            parse_pk=_optional_pk,
        )
    raw_model = data.get("model", conversation.default_model_id)
    ai_model, err = _get_chat_model(user, raw_model)
    if err:
        return err
    err = _check_model_reachable(ai_model)
    if err:
        return err
    regenerate = data.get("regenerate") is True
    swap = data.get("swap") is True  # Austausch im Grafikspeicher bestätigt
    content = data.get("content")
    attachment_ids = data.get("attachments")
    if attachment_ids is not None and not (
        isinstance(attachment_ids, list)
        and all(isinstance(x, int) and not isinstance(x, bool) for x in attachment_ids)
    ):
        return _error("Ungültige Auswahl der Anhänge.", 400)
    if regenerate and attachment_ids:
        return _error("Ungültige Anfrage.", 400)
    if content is None and attachment_ids:
        content = ""
    if not regenerate and not isinstance(content, str):
        return _error("Die Nachricht ist leer.", 400)
    edit_of, valid_edit = _optional_pk(data, "edit_of")
    regenerate_of, valid_regen = _optional_pk(data, "message_id") if regenerate else (None, True)
    # leaf: Ende, das der Absender sieht (geteilte Chats, Gleichzeitigkeit -> 409).
    expected_leaf, valid_leaf = _optional_pk(data, "leaf")
    if not (valid_edit and valid_regen and valid_leaf) or (regenerate and edit_of is not None):
        return _error("Ungültige Anfrage.", 400)
    if edit_of is not None and not can(user, Action.UPDATE, conversation):
        return _error("Du darfst in diesem Chat keine Nachrichten bearbeiten.", 403)
    mcp_servers = data.get("mcp_servers")
    if mcp_servers is not None and not (
        isinstance(mcp_servers, list)
        and all(isinstance(x, int) and not isinstance(x, bool) for x in mcp_servers)
    ):
        return _error("Ungültige Auswahl der MCP-Server.", 400)
    web_search = data.get("web_search") if data.get("web_search") is not None else False
    if not isinstance(web_search, bool):
        return _error("Ungültige Anfrage.", 400)
    if web_search:
        if not can(user, Action.WEB_SEARCH):
            return _error("Die Websuche ist für dieses Konto nicht freigegeben.", 403)
        if not websearch.get_settings().is_ready:
            return _error("Die Websuche ist derzeit nicht eingerichtet.", 409)
    collections, err = _parse_collections(user, data.get("collections"))
    if err:
        return err
    # Vergleichsmodus (M6): Spalten ohne MCP-Werkzeuge; weitere Spalten
    # (regenerate) lassen den angezeigten Zweig stehen, bis der Nutzer wählt.
    compare = data.get("compare") if data.get("compare") is not None else False
    if not isinstance(compare, bool):
        return _error("Ungültige Anfrage.", 400)
    try:
        turn = services.prepare_turn(
            user,
            conversation,
            ai_model,
            content=content,
            regenerate=regenerate,
            mcp_servers=mcp_servers,
            edit_of=edit_of,
            regenerate_of=regenerate_of,
            options={"web_search": web_search, "collections": collections},
            compare=compare,
            attachments=None if regenerate else attachment_ids,
            expected_leaf=expected_leaf,
        )
    except services.TurnError as exc:
        return _error(exc.message, exc.status)
    turn.swap = swap
    return _event_stream(services.run_turn(turn))


def _event_stream(events) -> StreamingHttpResponse:
    response = StreamingHttpResponse(_sse(events), content_type="text/event-stream; charset=utf-8")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


@require_POST
@api_login_required
def tool_reconnect(request, pk: int, tool_call_id: int):
    from .mcp import reconnect as mcp_reconnect
    from .mcp.errors import McpError

    conversation = _get_conversation(request, pk)
    if conversation is None:
        return _error("Chat nicht gefunden.", 404)
    tool_call = (
        ToolCall.objects.select_related("server", "message__conversation")
        .filter(pk=tool_call_id, message__conversation=conversation)
        .first()
    )
    if tool_call is None:
        return _error("Werkzeugaufruf nicht gefunden.", 404)
    if not mcp_reconnect.allowed(request.user, tool_call):
        return _error("Du darfst diese MCP-Verbindung nicht neu aufbauen.", 403)
    if tool_call.status in (ToolCall.Status.RUNNING, ToolCall.Status.AWAITING_CONFIRMATION):
        return _error("Bitte den laufenden Werkzeugaufruf zuerst beenden.", 409)
    try:
        return JsonResponse(mcp_reconnect.reconnect(request.user, tool_call))
    except PermissionError as exc:
        return _error(str(exc), 403)
    except McpError as exc:
        return _error(str(exc), 502)


@require_POST
@api_login_required
def tool_confirm(request, pk: int):
    """Rückfrage beantworten und die Werkzeugschleife fortsetzen (M4a-05).

    JSON ``{"decisions": {"<ToolCall.pk>": "approve"|"reject"}}`` für genau die
    wartenden Aufrufe; Antwort als SSE wie bei ``messages``.
    """
    conversation = _get_conversation(request, pk)
    if conversation is None:
        return _error("Chat nicht gefunden.", 404)
    user = request.user
    if not can(user, Action.WRITE, conversation):
        return _error("Du darfst in diesem Chat nicht schreiben.", 403)
    if not can(user, Action.CHAT):
        return _error("Chatten ist für dieses Konto nicht freigegeben.", 403)
    data = _json_body(request)
    if data is None:
        return _error("Ungültige Anfrage.", 400)
    message = services.pending_message(conversation)
    if message is None:
        return _error("In diesem Chat wartet keine Rückfrage.", 409)
    if not sharing.may_confirm(user, message, conversation):
        return _error("Nur wer diese Antwort ausgelöst hat, kann die Werkzeuge freigeben.", 403)
    ai_model = message.model
    if ai_model is None:
        return _error("Das Modell dieser Antwort gibt es nicht mehr.", 409)
    err = _model_denied(user, ai_model)
    if err:
        return err
    err = _check_model_reachable(ai_model)
    if err:
        return err
    try:
        turn = services.prepare_resume(user, conversation, message, data.get("decisions"))
    except services.TurnError as exc:
        return _error(exc.message, exc.status)
    return _event_stream(services.run_turn(turn))


def _sse(events):
    """(Name, Daten) -> SSE-Bytes. Schließen reicht der Server an ``events`` weiter.
    Name ``None`` ist ein Lebenszeichen (SSE-Kommentar, vom Browser übergangen)."""
    try:
        for name, data in events:
            if name is None:
                yield b": keepalive\n\n"
                continue
            payload = json.dumps(data, ensure_ascii=False)
            yield f"event: {name}\ndata: {payload}\n\n".encode()
    finally:
        events.close()
