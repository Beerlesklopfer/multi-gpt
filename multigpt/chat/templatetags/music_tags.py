"""Musik (M11): Modus „Musik“ im Eingabefeld und Songs an einer Antwort."""

from django import template

from multigpt.chat import music
from multigpt.chat.models import Generation

register = template.Library()

DURATIONS = (30, 60, 90, 120, 180, 240, 300, 600, 900, 1200)


@register.simple_tag(takes_context=True)
def music_mode_config(context) -> dict:
    """Ist ein Musikmodell für den Betrachter nutzbar? Modelle, Längen, Höchstlänge."""
    request = context.get("request")
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"available": False}
    models = music.selectable_models(user)
    if not models:
        return {"available": False}
    limit = music.max_seconds(user)
    durations = [s for s in DURATIONS if s <= limit] or [limit]
    if limit not in durations:
        durations.append(limit)
    default = min(music.DEFAULT_SECONDS, limit)
    return {
        "available": True,
        "models": [{"id": m.pk, "name": m.display_name} for m in models],
        "model_name": models[0].display_name,
        "durations": [(s, music.clock(s)) for s in durations],
        "default_seconds": default,
        "max_seconds": limit,
        "languages": list(music.LYRICS_LANGUAGES.items()),
        "patterns": {
            "request": music.REQUEST_PATTERNS,
            "refusal": music.REFUSAL_PATTERN,
            "refusalMusic": music.REFUSAL_MUSIC_WORD,
            "refusalHead": music.REFUSAL_HEAD,
        },
    }


@register.simple_tag(takes_context=True)
def music_cards(context, msg) -> list:
    """Songs (Erzeugungen der Art Musik) einer Antwort. Einmal je Chat geladen und je Antwort
    verteilt, damit lange Verläufe keine Abfrage je Nachricht kosten."""
    cache = context.render_context.setdefault("music_cards", {})
    key = msg.conversation_id
    if key not in cache:
        by_message: dict[int, list] = {}
        rows = (
            Generation.objects.filter(kind=Generation.Kind.MUSIC, message__conversation_id=key)
            .select_related("ai_model", "attachment")
            .order_by("created", "id")
        )
        for row in rows:
            by_message.setdefault(row.message_id, []).append(row)
        cache[key] = by_message
    return cache[key].get(msg.pk, [])


@register.filter
def clock(seconds) -> str:
    try:
        return music.clock(float(seconds or 0))
    except (TypeError, ValueError):
        return ""
