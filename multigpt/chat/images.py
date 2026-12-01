"""Bilderzeugung (M9-01): Bildmodell finden, Bild erzeugen, als Anhang speichern.

Drei Wege führen hierher, alle mit derselben Rechte- und Budgetprüfung:

- **Werkzeug** ``generate_image`` für Chatmodelle mit ``supports_tools``
  (``tooling.register_builtin``). Angeboten nur, wenn ein Bildmodell
  verfügbar ist; ein Satz im System-Prompt (``system_hint``) sagt dem Modell,
  dass es Bildwünsche damit erfüllt statt SVG/Code zu schreiben.
- **Modus „Bild“** im Eingabefeld (``api_images.stream``): Die Nachricht geht
  direkt an das Bildmodell, ohne Chatmodell.
- **Hinweis vor dem Senden** (``image_mode.js``): Klingt die Nachricht wie ein
  Bildauftrag, bietet die Oberfläche vor dem Senden den Modus „Bild“ an – auch bei
  Chatmodellen mit Werkzeugen, weil kleine Modelle ``generate_image`` nicht zuverlässig
  aufrufen (Prod-Chat 31, Mistral 7B). Erkennung: ``REQUEST_PATTERNS``.

Entscheidungen:

- **Auswahl des Bildmodells** (``pick_image_model``): zuerst das Standard-
  Bildmodell aus ``ChatSettings``, sonst das erste (Reihenfolge, Name) aktive
  Bildmodell eines aktiven Anbieters, das die Rolle erlaubt, das Budget nicht
  sperrt und das nach dem gespeicherten Status online ist. Nur Anbieterarten
  mit ``generate_image`` (OpenAI-kompatibel, Google). Recht der Rolle:
  ``can_images`` („Bilder erzeugen und bearbeiten“).
- **Rückfrage beim Werkzeug:** Standard aus, ``ChatSettings.image_tool_confirm``
  schaltet sie ein. Begründung: Der Nutzer hat das Bild ausdrücklich gewünscht,
  eine Bestätigung je Bild wäre lästig; die Kosten begrenzen Budgetprüfung vor
  jedem Bild und ``MAX_IMAGES_PER_ANSWER``. Wer Kosten strenger steuern will,
  schaltet die Rückfrage im Admin ein.
- **Speichern:** Bilder werden wie Uploads neu kodiert (``attachments.process_image``:
  ohne EXIF/XMP/ICC, längste Kante 2048 px, Vorschaubild) und als ``Attachment``
  der Antwort gespeichert (``generated_by_model`` = Herkunft „erzeugt“,
  ``owner`` leer). So erscheinen sie in der Antwort mit Vorschau, Lightbox und
  Download, geschützt über die Leserechte des Chats. An das Chatmodell geht
  nur eine kurze Bestätigung (Anhang-Nr., Größe), nie das Bild.
- **Kosten:** je Bild eine Buchung (``billing.booking.book_attachment``) auf den
  Absender (geteilte Chats: wer die Antwort ausgelöst hat), Einheit
  ``image:<qualität>:<größe>`` plus – falls der Anbieter sie meldet – Tokens
  (GPT Image rechnet nach Tokens ab). ``Attachment.cost`` setzt die Buchung.
- **Datenschutz:** Die Beschreibung geht nur an den Anbieter des Bildmodells;
  Logs enthalten nur IDs und Fehlerarten.
- **Bearbeiten (M9-02):** Hochgeladene Bilder gehen im Modus „Bild“ als Vorlage an ein Modell mit
  „Bilder bearbeiten“ (``edit``, ``ProviderAdapter.edit_image``); das Ergebnis verweist über
  ``source_image`` auf die erste Vorlage.
- **Weiterarbeiten am letzten Bild:** Im Modus „Bild“ ist jede Nachricht sonst ein eigener Auftrag
  ohne Verlauf (Prod-Chat 33: „mehr photorealistisch“ ergab ein ganz anderes Bild). Mit der Option
  ``image.continue`` (Schalter „Am letzten Bild weiterarbeiten“, im Browser gemerkt, Standard an)
  sucht der Server das letzte erzeugte Bild im angezeigten Zweig (``previous_image``): Kann das
  gewählte Modell bearbeiten, wird dieses Bild verändert, sonst wird die vorige Beschreibung mit
  der Änderung verkettet (``chain_prompt``). Gesendet wird die verkettete Beschreibung in
  ``tool_state["image"]["prompt"]``, damit die nächste Runde darauf aufbaut.
"""

from __future__ import annotations

import base64
import inspect
import io
import logging
import re
from dataclasses import replace

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils.text import slugify
from PIL import Image

from multigpt.accounts import usage
from multigpt.accounts.permissions import Action, can, model_permitted

from . import attachments as chat_attachments
from . import status as provider_status
from . import tooling
from .models import AIModel, Attachment, ChatSettings, Message, Provider
from .providers import registry
from .providers.base import MSG_IMAGE_TOO_LARGE, ContentBlocked, ProviderError, ToolSpec

logger = logging.getLogger(__name__)

TOOL_NAME = "generate_image"
TOOL_LABEL = "Bilderzeugung"
EDIT_TOOL_NAME = "edit_image"
EDIT_TOOL_LABEL = "Bilder bearbeiten"

# Format -> Größe (OpenAI GPT Image; Google nimmt das Seitenverhältnis daraus).
FORMATS = {"square": "1024x1024", "portrait": "1024x1536", "landscape": "1536x1024"}
FORMAT_LABELS = {"square": "quadratisch", "portrait": "hoch", "landscape": "quer"}
QUALITIES = {"auto": "automatisch", "low": "niedrig", "medium": "mittel", "high": "hoch"}
DEFAULT_FORMAT = "square"
DEFAULT_QUALITY = "auto"
# Eigene Auflösung (z. B. Hintergrundbild): nur bei Anbieterarten, die beliebige Größen nehmen
# (Eliezer, LM Studio). Das Modell erzeugt höchstens ``GENERATION_MAX_PIXELS`` und rechnet in der
# Seitenform des Ziels; MultiGPT schneidet mittig zu und skaliert auf genau die Zielgröße.
MIN_SIDE, MAX_SIDE = 256, 4096
GENERATION_MAX_PIXELS = 2_000_000
GENERATION_STEP = 16  # Seitenlängen für das Modell: Vielfache davon
MAX_GENERATED_EDGE = MAX_SIDE
CUSTOM_SIZE_KINDS = (Provider.Kind.LMSTUDIO,)
RESOLUTION_PRESETS = [
    ("1920x1080", "Full HD 1920×1080"),
    ("2560x1440", "WQHD 2560×1440"),
    ("3840x2160", "4K 3840×2160"),
    ("1080x1920", "Handy hoch 1080×1920"),
    ("2048x2048", "Quadrat 2048×2048"),
]
# Anbieterarten, deren Adapter ``generate_image`` kann.
SUPPORTED_KINDS = (Provider.Kind.OPENAI_COMPAT, Provider.Kind.LMSTUDIO, Provider.Kind.GOOGLE)
# Beschreibung höchstens so lang (DALL·E 3: 4000 Zeichen; GPT Image mehr).
MAX_PROMPT = 4000
# Varianten je Anfrage im Modus „Bild“ (Obergrenze; DALL·E 3 und Google liefern eines).
MAX_VARIANTS = 4
# Höchstens so viele Bilder je Antwort (Schutz vor Werkzeugschleifen, Kosten).
MAX_IMAGES_PER_ANSWER = 4

MSG_NO_IMAGE_MODEL = "Es ist kein Modell zur Bilderzeugung eingerichtet bzw. freigegeben."
MSG_NO_EDIT_MODEL = (
    "Kein freigegebenes Bildmodell kann Bilder bearbeiten (Admin: „Bilder bearbeiten“ am Modell)."
)
MSG_EDIT_UNSUPPORTED = (
    "Der Anbieter von {model} kann Bilder nicht bearbeiten (der Pfad zum Bearbeiten fehlt). "
    "Anbieter aktualisieren oder „Bilder bearbeiten“ am Modell ausschalten."
)
# Längere Nachrichten sind eine eigene Bildbeschreibung, keine Änderung am letzten Bild.
CONTINUE_MAX_CHARS = 200  # Vorgabe; Instanzeinstellung IMAGE_CONTINUE_MAX_CHARS (settings)


def continue_max_chars(requested=None, ai_model: AIModel | None = None) -> int:
    """Schwelle für „Am letzten Bild weiterarbeiten“ (LOP C41).

    Vorrang: ``requested`` (Wert des Chats im Browser, 0 bis ``MAX_PROMPT``), dann der Wert am
    Bildmodell (``AIModel.image_continue_max_chars``), sonst die Instanzeinstellung
    ``IMAGE_CONTINUE_MAX_CHARS``. 0 heißt: nie weiterarbeiten, jede Nachricht ist ein neues Bild.
    """
    if requested is None and ai_model is not None:
        requested = ai_model.image_continue_max_chars
    if requested is None:
        requested = getattr(settings, "IMAGE_CONTINUE_MAX_CHARS", CONTINUE_MAX_CHARS)
    return max(0, min(int(requested), MAX_PROMPT))


MSG_BAD_SIZE = (
    f"Ungültige Auflösung: Breite und Höhe von {MIN_SIDE} bis {MAX_SIDE} Pixel, z. B. 1920x1080."
)
MSG_SIZE_UNSUPPORTED = (
    "Dieses Bildmodell kennt nur die festen Formate (quadratisch, hoch, quer), keine eigene "
    "Auflösung."
)
MSG_BAD_COUNT = f"Ungültige Anzahl: ein bis {MAX_VARIANTS} Bilder, je nach Bildmodell."
MSG_MASK_UNSUPPORTED = (
    "Dieses Bildmodell kennt keine Maske. Mit einem Modell wie GPT Image lässt sich ein Bereich "
    "markieren, sonst die Änderung im Text beschreiben."
)
MSG_MASK_NEEDS_IMAGE = (
    "Eine Maske gehört zu einem Bild, das bearbeitet wird: Bitte ein Bild anhängen."
)
MSG_MASK_GONE = (
    "Die Maske wird nach dem Senden nicht gespeichert. Bitte neu senden (mit neuer Maske)."
)
MSG_MASK_EMPTY = "Die Maske markiert nichts: Bitte den Bereich zeichnen, der geändert werden soll."
MSG_NO_SOURCE = "Zum Bearbeiten bitte ein Bild anhängen."
MSG_SOURCE_UNREADABLE = "Das angehängte Bild lässt sich nicht lesen."
MAX_SOURCES = 4
MSG_NOT_ALLOWED = "Die Bilderzeugung ist für dieses Konto nicht freigegeben."
MSG_EMPTY_PROMPT = "Bitte beschreiben, welches Bild erzeugt werden soll."
MSG_PROMPT_TOO_LONG = f"Die Bildbeschreibung ist zu lang (höchstens {MAX_PROMPT} Zeichen)."
MSG_TOO_MANY = f"Höchstens {MAX_IMAGES_PER_ANSWER} Bilder je Antwort."
MSG_UNSUPPORTED = "Dieser Anbieter kann keine Bilder erzeugen."
MSG_FAILED = "Das Bild konnte nicht erzeugt werden. Bitte später erneut versuchen."
MSG_INVALID_IMAGE = "Der Anbieter hat ein unbrauchbares Bild geliefert."
MSG_OFFLINE = "{provider} ist offline. Die Bilderzeugung ist gerade nicht möglich."

HINT = (
    "Wünscht der Nutzer ein Bild, eine Zeichnung, ein Foto, ein Logo oder eine Illustration, "
    "erzeuge es mit dem Werkzeug generate_image. Zeichne Bilder nicht selbst als SVG, ASCII "
    "oder Code – außer der Nutzer verlangt das ausdrücklich. Das Bild sieht der Nutzer "
    "direkt in der Antwort; beschreibe es danach nur kurz."
)

# Erkennung eines Bildauftrags (Hinweis ohne Werkzeuge, image_mode.js). Vorsichtig:
# Imperativ mit Objekt („zeichne mir“, „male die“), „erzeuge … ein Bild“, englische
# Formen. Lieber einmal zu wenig: Es ist nur ein Hinweis, das Senden bleibt möglich.
# Muster müssen in Python und JavaScript gleich wirken (keine Lookbehinds).
REQUEST_PATTERNS = [
    r"\b(zeichne|male)\s+(mir|uns|bitte|ein|eine|einen|die|der|das|den)\b",
    r"\bmal\s+(mir|uns)\s+(bitte\s+)?(ein|eine|einen)\b",
    r"\b(erzeuge?|erstelle?|generiere?|mache?)\s+(mir\s+|uns\s+)?(bitte\s+)?"
    r"(ein|eine|einen)\s+([a-zäöüß-]+\s+){0,2}"
    r"(bild|foto|grafik|illustration|zeichnung|logo|gemälde|poster|icon)\b",
    r"\b(draw|paint|sketch)\s+(me|us|a picture|an image)\b",
    r"\b(generate|create|make|render)\s+(me\s+)?(an?\s+)?([a-z-]+\s+){0,2}"
    r"(image|picture|photo|illustration|drawing|logo|painting)\b",
]
# Antwort eines Chatmodells, die einen Bildwunsch ablehnt („kann keine Bilder erzeugen“): Der
# Knopf „Mit Bildmodell erzeugen“ unter der Antwort (image_mode.js) braucht eine Ablehnung und
# ein Bildwort in den ersten 400 Zeichen. Wie die Muster oben in Python und JavaScript gleich.
REFUSAL_PATTERN = (
    r"(can(?:no|['\u2019])t|cannot|unable to|not able to|don't have the ability|"
    r"kann\s+(?:leider\s+)?(?:keine?|kein)\s|nicht in der lage|"
    r"kann\b[^.]{0,40}\bnicht\s+(?:erzeugen|erstellen|generieren))"
)
REFUSAL_IMAGE_WORD = r"(image|picture|photo|illustration|artwork|bild|grafik|foto|zeichnung)"
REFUSAL_HEAD = 400
# Ausdrücklich Code gewünscht: kein Hinweis.
CODE_PATTERN = r"\b(svg|ascii|tikz|mermaid|plantuml|graphviz|html|css|canvas|python|code)\b"


class ImageError(Exception):
    """Abgelehnt oder fehlgeschlagen; ``message`` ist ein deutscher Text für Nutzer."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


# Anbieterarten, die ``quality`` auswerten (GPT Image, DALL·E); Eliezer/LM Studio und Google
# ignorieren sie, dort wird das Feld nicht angeboten und nicht in die Antwort geschrieben.
QUALITY_KINDS = (Provider.Kind.OPENAI_COMPAT,)


def supports_quality(ai_model: AIModel) -> bool:
    """Wertet der Anbieter dieses Modells die Qualitätsstufe aus?"""
    return ai_model.provider.kind in QUALITY_KINDS


def supports_custom_size(ai_model: AIModel) -> bool:
    """Nimmt der Anbieter dieses Modells beliebige Bildgrößen?"""
    return ai_model.provider.kind in CUSTOM_SIZE_KINDS


def parse_size(raw) -> tuple[int, int]:
    """``"1920x1080"`` (auch ``×`` und Leerzeichen) -> (Breite, Höhe) innerhalb der Grenzen."""
    match = re.fullmatch(r"\s*(\d{2,5})\s*[x×]\s*(\d{2,5})\s*", str(raw or ""), re.IGNORECASE)
    if not match:
        raise ImageError(MSG_BAD_SIZE)
    width, height = int(match.group(1)), int(match.group(2))
    if not (MIN_SIDE <= width <= MAX_SIDE and MIN_SIDE <= height <= MAX_SIDE):
        raise ImageError(MSG_BAD_SIZE)
    return width, height


def generation_size(width: int, height: int) -> tuple[int, int]:
    """Größe, in der das Modell rechnet: Seitenform des Ziels, höchstens ``GENERATION_MAX_PIXELS``,
    Seiten als Vielfache von ``GENERATION_STEP``."""
    scale = min(1.0, (GENERATION_MAX_PIXELS / (width * height)) ** 0.5)

    def snap(value: float) -> int:
        return max(MIN_SIDE, round(value * scale / GENERATION_STEP) * GENERATION_STEP)

    return snap(width), snap(height)


def fit_to_size(raw: bytes, width: int, height: int) -> bytes:
    """Bild mittig auf die Seitenform zuschneiden und auf genau ``width`` × ``height`` skalieren
    (PNG). Ist es schon so groß, bleibt es unverändert."""
    try:
        with Image.open(io.BytesIO(raw)) as source:
            source.load()
            image = source.convert("RGBA" if "A" in source.mode else "RGB")
    except Exception as exc:  # noqa: BLE001 - kein lesbares Bild
        raise ImageError(MSG_INVALID_IMAGE) from exc
    if image.size == (width, height):
        return raw
    target_ratio = width / height
    ratio = image.width / image.height
    if ratio > target_ratio:  # zu breit: Seiten abschneiden
        crop_width = round(image.height * target_ratio)
        left = (image.width - crop_width) // 2
        image = image.crop((left, 0, left + crop_width, image.height))
    elif ratio < target_ratio:  # zu hoch: oben und unten abschneiden
        crop_height = round(image.width / target_ratio)
        top = (image.height - crop_height) // 2
        image = image.crop((0, top, image.width, top + crop_height))
    image = image.resize((width, height), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


class EditUnsupported(ImageError):
    """Der Anbieter kennt das Bearbeiten von Bildern nicht (Pfad ``/images/edits`` fehlt)."""


# --- Auswahl des Bildmodells ---------------------------------------------------------


def candidate_models(user, edit: bool = False) -> list[AIModel]:
    """Aktive Bildmodelle unterstützter, aktiver Anbieter, die die Rolle erlaubt
    (ohne Budget- und Statusprüfung). Reihenfolge wie in der Modellauswahl."""
    qs = AIModel.objects.filter(
        capability=AIModel.Capability.IMAGE,
        active=True,
        provider__active=True,
        provider__kind__in=SUPPORTED_KINDS,
    ).select_related("provider")
    if edit:
        qs = qs.filter(can_edit_images=True)
    return [m for m in qs if model_permitted(user, m)]


def blocked_reason(user, ai_model: AIModel) -> str:
    """Warum ``ai_model`` gerade nicht nutzbar ist (Budget, offline); leer = frei.

    Nur gespeicherter Status (kein Netzaufruf): Das Werkzeug wird bei jeder
    Antwort geprüft und darf sie nicht verzögern.
    """
    if not can(user, Action.USE_MODEL, ai_model):
        return usage.blocked_reason(user, ai_model) or usage.BUDGET_EXHAUSTED_MESSAGE
    online, available = provider_status.model_state(ai_model)
    if not (online and available):
        return MSG_OFFLINE.format(provider=ai_model.provider.name)
    return ""


def ordered_models(user, edit: bool = False) -> list[AIModel]:
    """Nutzbare Bildmodelle der Rolle, das Standardmodell der Einstellungen zuerst
    (``edit``: nur Modelle, die Bilder bearbeiten können)."""
    models = candidate_models(user, edit)
    default_id = (
        ChatSettings.objects.filter(pk=ChatSettings.SINGLETON_PK)
        .values_list("default_image_model_id", flat=True)
        .first()
    )
    models.sort(key=lambda m: m.pk != default_id)  # stabil: Standard zuerst
    return models


def pick_image_model(
    user, preferred_id: int | None = None, edit: bool = False
) -> tuple[AIModel | None, str]:
    """(Bildmodell, "") oder (None, Grund für Nutzer bzw. Modell).

    ``preferred_id``: das im Chat gewählte Bildmodell; ist es nicht erlaubt oder gerade
    nicht nutzbar, gibt es kein anderes (die Wahl ist ausdrücklich)."""
    if not can(user, Action.IMAGES):
        return None, MSG_NOT_ALLOWED
    models = ordered_models(user, edit)
    if preferred_id is not None:
        models = [m for m in models if m.pk == preferred_id]
        if not models:
            return None, MSG_NO_EDIT_MODEL if edit else MSG_NO_IMAGE_MODEL
    first_reason = ""
    for ai_model in models:
        reason = blocked_reason(user, ai_model)
        if not reason:
            return ai_model, ""
        first_reason = first_reason or reason
    return None, first_reason or (MSG_NO_EDIT_MODEL if edit else MSG_NO_IMAGE_MODEL)


def selectable_models(user) -> list[AIModel]:
    """Bildmodelle, die der Betrachter im Chat wählen kann (Rolle, Budget, online)."""
    if not can(user, Action.IMAGES):
        return []
    return [m for m in ordered_models(user) if not blocked_reason(user, m)]


def reason_status(reason: str) -> int:
    """HTTP-Status zum Grund aus ``pick_image_model``: kein Modell 409, offline
    503, sonst (Recht, Budget) 403."""
    if reason in (MSG_NO_IMAGE_MODEL, MSG_NO_EDIT_MODEL):
        return 409
    if reason.endswith(MSG_OFFLINE.split("}", 1)[1]):
        return 503
    return 403


def tool_needs_confirmation() -> bool:
    """Rückfrage vor jedem Bild über das Werkzeug (Einstellung im Admin)."""
    return bool(
        ChatSettings.objects.filter(pk=ChatSettings.SINGLETON_PK)
        .values_list("image_tool_confirm", flat=True)
        .first()
    )


# --- Erzeugen ----------------------------------------------------------------------


def clean_options(fmt=None, quality=None, transparent=None) -> tuple[str, str, bool]:
    """Format, Qualität und Transparenz prüfen; ungültig -> ``ImageError``."""
    fmt = fmt or DEFAULT_FORMAT
    quality = quality or DEFAULT_QUALITY
    if fmt not in FORMATS or quality not in QUALITIES:
        raise ImageError("Ungültiges Format oder ungültige Qualität.")
    if transparent is not None and not isinstance(transparent, bool):
        raise ImageError("Ungültige Angabe zum transparenten Hintergrund.")
    return fmt, quality, bool(transparent)


def _file_name(prompt: str) -> str:
    stem = slugify(" ".join(prompt.split()[:8]))[:50].strip("-") or "bild"
    return f"bild-{stem}.png"


def _book(attachment: Attachment, ai_model: AIModel, units: dict, image_usage, user) -> None:
    """Buchung je Bild (billing). Fehler verhindern das Bild nicht (nur Log)."""
    try:
        from multigpt.billing import booking

        kwargs = {"user": user}
        if (
            image_usage is not None
            and "usage" in inspect.signature(booking.book_attachment).parameters
        ):
            kwargs["usage"] = image_usage
        booking.book_attachment(attachment, ai_model, units, **kwargs)
    except Exception as exc:  # noqa: BLE001 - Buchung darf das Ergebnis nicht verlieren
        logger.error("Buchung für Bild %s fehlgeschlagen: %s", attachment.pk, type(exc).__name__)


def _store(message, ai_model: AIModel, image, prompt: str, source=None, target=None) -> Attachment:
    """Bild prüfen, ohne Metadaten neu kodieren, Vorschau, als Anhang speichern."""
    if len(image.data) > chat_attachments.max_image_bytes():
        raise ImageError(MSG_IMAGE_TOO_LARGE)
    data = image.data
    if target is not None:
        data = fit_to_size(data, *target)  # eigene Auflösung: genau die Zielgröße
    try:
        result = chat_attachments.process_image(
            io.BytesIO(data), max_edge=max(MAX_GENERATED_EDGE, *(target or (0, 0)))
        )
    except chat_attachments.UploadError as exc:
        raise ImageError(MSG_INVALID_IMAGE) from exc
    attachment = Attachment(
        message=message,
        owner=None,  # erzeugt, nicht hochgeladen
        conversation=message.conversation,
        kind=Attachment.Kind.IMAGE,
        mime_type=result["mime_type"],
        width=result["width"],
        height=result["height"],
        size=len(result["data"]),
        original_name=_file_name(prompt).removesuffix(".png") + result["extension"],
        generated_by_model=ai_model,
        source_image=source,
    )
    try:
        with transaction.atomic():
            attachment.file.save(
                "image" + result["extension"], ContentFile(result["data"]), save=False
            )
            attachment.thumbnail.save("thumb.webp", ContentFile(result["thumbnail"]), save=False)
            attachment.save()
    except Exception:
        chat_attachments.delete_files([attachment], immediately=True)
        raise
    return attachment


def generate_many(
    user,
    message,
    prompt: str,
    *,
    ai_model: AIModel,
    fmt: str = DEFAULT_FORMAT,
    quality: str = DEFAULT_QUALITY,
    transparent: bool = False,
    target: tuple[int, int] | None = None,
    count: int = 1,
) -> tuple[list[Attachment], str]:
    """``count`` Bilder (Varianten) zu ``prompt`` mit ``ai_model`` erzeugen und an ``message``
    hängen.

    Rechte und Modellwahl prüft der Aufrufer (``pick_image_model``); hier
    wird nur das Budget für genau dieses Modell erneut geprüft. Liefert
    (Anhänge, vom Anbieter umgeschriebene Beschreibung des ersten Bildes oder ""). Fehler als
    ``ImageError`` mit deutschem Text (ohne Key, ohne Rohtext des Anbieters).
    """
    count = _clean_count(ai_model, count)
    prompt = (prompt or "").strip()
    if not prompt:
        raise ImageError(MSG_EMPTY_PROMPT)
    if len(prompt) > MAX_PROMPT:
        raise ImageError(MSG_PROMPT_TOO_LONG)
    if not can(user, Action.USE_MODEL, ai_model):
        raise ImageError(usage.blocked_reason(user, ai_model) or MSG_NO_IMAGE_MODEL, 403)
    size = _request_size(fmt, target)
    adapter = registry.get_adapter(ai_model.provider)
    result = _provider_call(
        message,
        ai_model,
        lambda: adapter.generate_image(
            ai_model.model_id,
            prompt,
            size=size,
            quality=quality,
            background="transparent" if transparent else None,
            n=count,
        ),
    )
    attachments = _store_all(
        message, ai_model, result, prompt, quality, size, user, count, target=target
    )
    logger.info(
        "%d Bild(er) erzeugt (Nachricht %s, Modell %s)", len(attachments), message.pk, ai_model.pk
    )
    return attachments, result.images[0].revised_prompt


def generate(user, message, prompt: str, **options) -> tuple[Attachment, str]:
    """Ein Bild erzeugen (wie ``generate_many`` mit ``count=1``): (Anhang, umgeschriebene
    Beschreibung)."""
    attachments, revised = generate_many(user, message, prompt, **options)
    return attachments[0], revised


def max_variants(ai_model: AIModel) -> int:
    """Wie viele Bilder (Varianten) das Modell je Anfrage liefert: DALL·E 3 und Google eins,
    GPT Image und Eliezer/LM Studio bis ``MAX_VARIANTS``."""
    kind = ai_model.provider.kind
    if kind == Provider.Kind.GOOGLE or ai_model.model_id.lower().startswith("dall-e-3"):
        return 1
    return MAX_VARIANTS


def supports_mask(ai_model: AIModel) -> bool:
    """Nimmt der Anbieter beim Bearbeiten eine Maske (GPT Image: ``mask``)? Eliezer lehnt sie ab."""
    return ai_model.provider.kind == Provider.Kind.OPENAI_COMPAT


# „Neu erzeugen“ behält die Maske (LOP C45): verkleinert, als Alphakanal in der Antwort gemerkt.
MASK_KEEP_EDGE = 1024
MASK_KEEP_MAX_CHARS = 200_000


def compact_mask(mask: Attachment | bytes) -> str:
    """Maske zum Aufbewahren an der Bildantwort: nur der Alphakanal, höchstens
    ``MASK_KEEP_EDGE`` Pixel lang, als PNG in Base64. Leer, wenn nicht lesbar oder zu groß."""
    raw = mask if isinstance(mask, bytes) else chat_attachments.read(mask)
    if raw is None:
        return ""
    try:
        with Image.open(io.BytesIO(raw)) as opened:
            alpha = opened.convert("RGBA").getchannel("A")
        if max(alpha.size) > MASK_KEEP_EDGE:
            scale = MASK_KEEP_EDGE / max(alpha.size)
            alpha = alpha.resize(
                (max(1, round(alpha.width * scale)), max(1, round(alpha.height * scale))),
                Image.Resampling.NEAREST,
            )
        out = io.BytesIO()
        alpha.save(out, "PNG", optimize=True)
    except Exception:  # noqa: BLE001 - kein lesbares Bild: dann eben nicht aufbewahren
        return ""
    text = base64.b64encode(out.getvalue()).decode("ascii")
    return text if len(text) <= MASK_KEEP_MAX_CHARS else ""


def expand_mask(kept: str) -> bytes | None:
    """Umkehrung von ``compact_mask``: PNG mit Alphakanal (RGBA), oder ``None``."""
    try:
        with Image.open(io.BytesIO(base64.b64decode(kept))) as opened:
            alpha = opened.convert("L")
        black = Image.new("L", alpha.size, 0)
        out = io.BytesIO()
        Image.merge("RGBA", (black, black, black, alpha)).save(out, "PNG")
    except Exception:  # noqa: BLE001
        return None
    return out.getvalue()


def _mask_payload(mask: Attachment | bytes, source: Attachment) -> tuple[str, str, bytes]:
    """Maske für den Anbieter: PNG mit Alphakanal in der Größe des ersten Ausgangsbilds;
    durchsichtige Pixel sind der Bereich, der geändert wird."""
    raw = mask if isinstance(mask, bytes) else chat_attachments.read(mask)
    source_raw = chat_attachments.read(source)
    if raw is None or source_raw is None:
        raise ImageError(MSG_SOURCE_UNREADABLE)
    try:
        with Image.open(io.BytesIO(raw)) as opened:
            image = opened.convert("RGBA")
        with Image.open(io.BytesIO(source_raw)) as opened:
            size = opened.size
    except Exception as exc:  # noqa: BLE001 - kein lesbares Bild
        raise ImageError(MSG_INVALID_IMAGE) from exc
    if image.size != size:
        image = image.resize(size, Image.Resampling.NEAREST)
    if image.getchannel("A").getextrema()[0] >= 255:
        raise ImageError(MSG_MASK_EMPTY)
    out = io.BytesIO()
    image.save(out, "PNG")
    return "maske.png", "image/png", out.getvalue()


def _clean_count(ai_model: AIModel, count) -> int:
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ImageError(MSG_BAD_COUNT)
    if count > max_variants(ai_model):
        raise ImageError(MSG_BAD_COUNT)
    return count


def _store_all(message, ai_model, result, prompt, quality, size, user, count, **store_kwargs):
    """Ergebnisbilder speichern und buchen. Meldet der Anbieter Tokens für die ganze Anfrage,
    werden sie gleichmäßig auf die Bilder verteilt (die Summe bleibt); sonst zählt jedes Bild
    als Stück."""
    images_out = result.images[:count]
    attachments = []
    usage_parts = _split_usage(result.usage, len(images_out))
    for index, (image, part) in enumerate(zip(images_out, usage_parts, strict=True)):
        attachment = _store(message, ai_model, image, prompt, **store_kwargs)
        _book(attachment, ai_model, {f"image:{quality}:{size}": 1}, part, user)
        attachment.refresh_from_db(fields=["cost"])
        attachments.append(attachment)
        _record(
            user,
            message,
            ai_model,
            attachment,
            prompt,
            quality,
            size,
            count,
            index,
            image,
            store_kwargs,
        )
    return attachments


IMAGE_NOT_REPRODUCIBLE = (
    "Der Bildanbieter meldet keinen Seed; ein neuer Aufruf ergibt ein anderes Bild."
)


def _record(
    user, message, ai_model, attachment, prompt, quality, size, count, index, image, store_kwargs
) -> None:
    """Erzeugungsdatensatz (M11-01) je Bild; ein Fehler hier verhindert das Bild nicht."""
    from django.utils import timezone

    from .models import Generation

    source = store_kwargs.get("source")
    target = store_kwargs.get("target")
    resolved = {"prompt": prompt, "quality": quality, "size": size, "count": count}
    if target:
        resolved["target"] = f"{target[0]}x{target[1]}"
    revised = getattr(image, "revised_prompt", "") or ""
    if revised:
        resolved["revised_prompt"] = revised
    try:
        now = timezone.now()
        Generation.objects.create(
            kind=Generation.Kind.IMAGE,
            status=Generation.Status.DONE,
            user=user,
            message=message,
            attachment=attachment,
            ai_model=ai_model,
            requested={"prompt": prompt, "quality": quality, "size": size, "count": count},
            resolved=resolved,
            engine={
                "provider": ai_model.provider.name,
                "provider_kind": ai_model.provider.kind,
                "model": ai_model.model_id,
            },
            postprocess={"width": attachment.width, "height": attachment.height} if target else {},
            sources=[source.pk] if source is not None else [],
            variant_index=index,
            reproducible=False,
            reproducible_reason=IMAGE_NOT_REPRODUCIBLE,
            started=now,
            finished=now,
        )
    except Exception as exc:  # noqa: BLE001 - der Datensatz ist Zusatz, das Bild zählt
        logger.error("Erzeugungsdatensatz für Bild %s fehlt: %s", attachment.pk, type(exc).__name__)


def _split_usage(usage, parts: int) -> list:
    """Tokens gleichmäßig auf ``parts`` Bilder verteilen (Rest zum ersten); ohne Tokens ``None``."""
    if usage is None or parts <= 1:
        return [usage] * max(parts, 1)
    out = []
    for index in range(parts):
        share_in, rest_in = divmod(usage.tokens_in, parts)
        share_out, rest_out = divmod(usage.tokens_out, parts)
        out.append(
            replace(
                usage,
                tokens_in=share_in + (rest_in if index == 0 else 0),
                tokens_out=share_out + (rest_out if index == 0 else 0),
            )
        )
    return out


def _request_size(fmt: str, target: tuple[int, int] | None) -> str:
    """Größe für den Anbieter: die des Formats, bei eigener Auflösung die Rechengröße."""
    if target is None:
        return FORMATS[fmt]
    width, height = generation_size(*target)
    return f"{width}x{height}"


def _provider_call(message, ai_model: AIModel, call, *, editing: bool = False):
    """Anbieteraufruf mit den deutschen Fehlertexten (Erzeugen und Bearbeiten gleich)."""
    try:
        return call()
    except NotImplementedError:
        raise ImageError(MSG_UNSUPPORTED, 409) from None
    except ContentBlocked as exc:
        logger.info("Bild für Nachricht %s: Inhaltsfilter (Modell %s)", message.pk, ai_model.pk)
        raise ImageError(str(exc), 422) from None
    except ProviderError as exc:
        # Fehlt dem Anbieter nur der Pfad zum Bearbeiten (HTTP 404/405/501), gibt es einen
        # eigenen Fehler, auf den das Weiterarbeiten mit der Beschreibung ausweichen kann.
        if editing and getattr(exc, "status", None) in (404, 405, 501):
            raise EditUnsupported(
                MSG_EDIT_UNSUPPORTED.format(model=ai_model.display_name), 409
            ) from None
        raise _translate(message, ai_model, exc) from None


def _translate(message, ai_model: AIModel, exc: ProviderError) -> ImageError:
    """``ProviderError`` als ``ImageError`` mit deutschem Text (ohne Rohtext des Anbieters)."""
    logger.info(
        "Bild für Nachricht %s fehlgeschlagen (Modell %s, %s)",
        message.pk,
        ai_model.pk,
        type(exc).__name__,
    )
    if getattr(exc, "retryable", False):
        provider_status.invalidate(ai_model.provider_id)
    return ImageError(str(exc) or MSG_FAILED, 502)


def edit_many(
    user,
    message,
    prompt: str,
    sources: list[Attachment],
    *,
    ai_model: AIModel,
    fmt: str = DEFAULT_FORMAT,
    quality: str = DEFAULT_QUALITY,
    transparent: bool = False,
    target: tuple[int, int] | None = None,
    count: int = 1,
    mask: Attachment | bytes | None = None,
) -> tuple[list[Attachment], str]:
    """Hochgeladene Bilder (``sources``) nach ``prompt`` mit ``ai_model`` verändern; ``count``
    Varianten; ``mask``: Entwurf mit durchsichtigem Bereich, der geändert wird.

    Wie ``generate_many``; die Ergebnisse verweisen über ``source_image`` auf das erste
    Ausgangsbild. Das Modell muss „Bilder bearbeiten“ können (Admin), sonst ``ImageError`` 409."""
    count = _clean_count(ai_model, count)
    prompt = (prompt or "").strip()
    if not prompt:
        raise ImageError(MSG_EMPTY_PROMPT)
    if len(prompt) > MAX_PROMPT:
        raise ImageError(MSG_PROMPT_TOO_LONG)
    if not sources or len(sources) > MAX_SOURCES:
        raise ImageError(MSG_NO_SOURCE)
    if not ai_model.can_edit_images:
        raise ImageError(MSG_NO_EDIT_MODEL, 409)
    if not can(user, Action.USE_MODEL, ai_model):
        raise ImageError(usage.blocked_reason(user, ai_model) or MSG_NO_EDIT_MODEL, 403)
    payload = []
    for source in sources:
        raw = chat_attachments.read(source)
        if raw is None:
            raise ImageError(MSG_SOURCE_UNREADABLE)
        payload.append((source.display_name or "bild.png", source.mime_type or "image/png", raw))
    size = _request_size(fmt, target)
    extra = {}
    if mask is not None:
        if not supports_mask(ai_model):
            raise ImageError(MSG_MASK_UNSUPPORTED, 409)
        extra["mask"] = _mask_payload(mask, sources[0])
    adapter = registry.get_adapter(ai_model.provider)
    result = _provider_call(
        message,
        ai_model,
        lambda: adapter.edit_image(
            ai_model.model_id,
            payload,
            prompt,
            size=size,
            quality=quality,
            background="transparent" if transparent else None,
            n=count,
            **extra,
        ),
        editing=True,
    )
    attachments = _store_all(
        message,
        ai_model,
        result,
        prompt,
        quality,
        size,
        user,
        count,
        source=sources[0],
        target=target,
    )
    logger.info(
        "%d Bild(er) bearbeitet (Nachricht %s, Modell %s, %d Vorlagen)",
        len(attachments),
        message.pk,
        ai_model.pk,
        len(sources),
    )
    return attachments, result.images[0].revised_prompt


def edit(user, message, prompt: str, sources: list[Attachment], **options):
    """Bilder verändern (wie ``edit_many`` mit ``count=1``): (Anhang, umgeschriebene
    Beschreibung)."""
    attachments, revised = edit_many(user, message, prompt, sources, **options)
    return attachments[0], revised


def previous_image(parent_id) -> tuple[Attachment, str] | None:
    """Letztes erzeugtes Bild im angezeigten Zweig oberhalb von ``parent_id``: (Bild, Beschreibung).

    Beschreibung = die an das Bildmodell gesendete (``tool_state["image"]["prompt"]``), bei älteren
    Antworten der Text der Nutzerfrage davor. ``None``, wenn es im Zweig noch kein Bild gibt."""
    current = parent_id
    for _ in range(200):
        if not current:
            return None
        msg = Message.objects.filter(pk=current).first()
        if msg is None:
            return None
        state = msg.tool_state if isinstance(msg.tool_state, dict) else {}
        if msg.role == Message.Role.ASSISTANT and isinstance(state.get("image"), dict):
            image = (
                msg.attachments.filter(kind=Attachment.Kind.IMAGE, generated_by_model__isnull=False)
                .order_by("-id")
                .first()
            )
            if image is not None:
                prompt = state["image"].get("prompt") or ""
                if not prompt and msg.parent_id:
                    prompt = (
                        Message.objects.filter(pk=msg.parent_id)
                        .values_list("content", flat=True)
                        .first()
                        or ""
                    )
                return image, str(prompt)
        current = msg.parent_id
    return None


def chain_prompt(previous: str, change: str) -> str:
    """Beschreibung für ein Modell, das nur erzeugen kann: die vorige mit der Änderung am Ende
    (zu lang: der Anfang der vorigen wird gekürzt)."""
    change = change.strip()
    tail = f". Änderung: {change}"
    room = MAX_PROMPT - len(tail)
    previous = previous.strip()
    if len(previous) > room:
        previous = previous[len(previous) - max(room, 0) :]
    return (previous + tail) if previous else change


def generated_count(message) -> int:
    return Attachment.objects.filter(message=message, generated_by_model__isnull=False).count()


# --- Werkzeug generate_image ---------------------------------------------------------


EDIT_HINT = (
    "Soll ein vorhandenes Bild verändert werden (ein angehängtes oder ein eben erzeugtes), "
    "nutze edit_image mit der gewünschten Änderung im Argument „prompt“, statt ein neues Bild "
    "zu erzeugen. Ohne attachment_ids nimmt das Werkzeug die Bilder der letzten Nutzerfrage, "
    "sonst das letzte erzeugte Bild."
)


def system_hint(bindings) -> str:
    """Sätze für den System-Prompt, wenn ``generate_image`` bzw. ``edit_image`` angeboten wird."""
    parts = []
    if TOOL_NAME in (bindings or {}):
        parts.append(HINT)
    if EDIT_TOOL_NAME in (bindings or {}):
        parts.append(EDIT_HINT)
    return " ".join(parts)


def _tool_available(user, ai_model) -> bool:
    model, _ = pick_image_model(user)
    return model is not None


def _tool_run(user, arguments: dict, sources) -> tooling.BuiltinResult:
    """Ergebnis an das Modell: kurze Bestätigung mit Anhang-Nummer und Größe."""
    args = arguments if isinstance(arguments, dict) else {}
    message = sources.message
    image_model, reason = pick_image_model(user)
    if image_model is None:
        return tooling.BuiltinResult(reason, True)
    if generated_count(message) >= MAX_IMAGES_PER_ANSWER:
        return tooling.BuiltinResult(MSG_TOO_MANY, True)
    fmt = args.get("size") if args.get("size") in FORMATS else DEFAULT_FORMAT
    quality = args.get("quality") if args.get("quality") in QUALITIES else DEFAULT_QUALITY
    transparent = args.get("transparent_background") is True
    try:
        attachment, _ = generate(
            user,
            message,
            str(args.get("prompt") or ""),
            ai_model=image_model,
            fmt=fmt,
            quality=quality,
            transparent=transparent,
        )
    except ImageError as exc:
        return tooling.BuiltinResult(exc.message, True)
    return tooling.BuiltinResult(
        f"Bild erzeugt und dem Nutzer in der Antwort angezeigt (Anhang #{attachment.pk}, "
        f"{attachment.width}×{attachment.height} px, Modell {image_model.display_name}). "
        "Das Bild nicht erneut als Code oder Text darstellen. "
        f"{tooling.NOTE_ATTACHMENT_SHOWN}"
    )


TOOL_SPEC = ToolSpec(
    name=TOOL_NAME,
    description=(
        "Erzeugt ein Bild mit einem Bildmodell und zeigt es dem Nutzer direkt in der Antwort. "
        "Nutze dieses Werkzeug immer, wenn der Nutzer ein Bild, eine Zeichnung, ein Foto, ein "
        "Logo oder eine Illustration möchte – zeichne Bilder nicht selbst als SVG, ASCII oder "
        "Code, außer der Nutzer verlangt ausdrücklich Code. Beschreibe im Argument „prompt“ "
        "das gewünschte Bild genau (Motiv, Stil, Farben, Text im Bild). Kostet Geld: je "
        "Wunsch nur ein Bild, außer der Nutzer will mehrere. Nicht für Blätter zum "
        "Ausdrucken (Arbeitsblatt, Lineatur, Brief, Tabelle, Formular)."
    ),
    parameters={
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "description": "Ausführliche Beschreibung des Bildes.",
            },
            "size": {
                "type": "string",
                "enum": list(FORMATS),
                "description": "Format: square (quadratisch), portrait (hoch), "
                "landscape (quer). Standard square.",
            },
            "quality": {
                "type": "string",
                "enum": list(QUALITIES),
                "description": "Qualität; höher kostet mehr. Standard auto.",
            },
            "transparent_background": {
                "type": "boolean",
                "description": "Transparenter Hintergrund (z. B. für Logos), sofern das "
                "Modell es kann.",
            },
        },
        "required": ["prompt"],
    },
)


def _edit_tool_available(user, ai_model) -> bool:
    model, _ = pick_image_model(user, edit=True)
    return model is not None


def _edit_sources(message, requested) -> list[Attachment]:
    """Vorlagen für ``edit_image``: die vom Modell genannten Bilder dieses Chats, sonst die
    Bilder der letzten Nutzerfrage, sonst das letzte erzeugte Bild im Zweig."""
    conversation_id = message.conversation_id
    if requested:
        found = list(
            Attachment.objects.filter(
                pk__in=requested[:MAX_SOURCES],
                kind=Attachment.Kind.IMAGE,
                message__conversation_id=conversation_id,
            ).order_by("created", "id")
        )
        return found
    question_id = message.parent_id
    if question_id:
        own = list(
            Attachment.objects.filter(
                message_id=question_id, kind=Attachment.Kind.IMAGE, tool_call__isnull=True
            ).order_by("created", "id")
        )
        if own:
            return own[:MAX_SOURCES]
        question = (
            Message.objects.filter(pk=question_id).values_list("parent_id", flat=True).first()
        )
        previous = previous_image(question)
        if previous is not None:
            return [previous[0]]
    return []


def _edit_tool_run(user, arguments: dict, sources) -> tooling.BuiltinResult:
    args = arguments if isinstance(arguments, dict) else {}
    message = sources.message
    image_model, reason = pick_image_model(user, edit=True)
    if image_model is None:
        return tooling.BuiltinResult(reason, True)
    if generated_count(message) >= MAX_IMAGES_PER_ANSWER:
        return tooling.BuiltinResult(MSG_TOO_MANY, True)
    raw_ids = args.get("attachment_ids")
    requested = (
        [i for i in raw_ids if isinstance(i, int) and not isinstance(i, bool)]
        if isinstance(raw_ids, list)
        else []
    )
    originals = _edit_sources(message, requested)
    if not originals:
        return tooling.BuiltinResult(MSG_NO_SOURCE, True)
    fmt = args.get("size") if args.get("size") in FORMATS else DEFAULT_FORMAT
    quality = args.get("quality") if args.get("quality") in QUALITIES else DEFAULT_QUALITY
    try:
        attachment, _ = edit(
            user,
            message,
            str(args.get("prompt") or ""),
            originals,
            ai_model=image_model,
            fmt=fmt,
            quality=quality,
        )
    except ImageError as exc:
        return tooling.BuiltinResult(exc.message, True)
    return tooling.BuiltinResult(
        f"Bild bearbeitet und dem Nutzer in der Antwort angezeigt (Anhang #{attachment.pk}, "
        f"{attachment.width}×{attachment.height} px, Modell {image_model.display_name}). "
        "Das Bild nicht erneut als Code oder Text darstellen. "
        f"{tooling.NOTE_ATTACHMENT_SHOWN}"
    )


EDIT_TOOL_SPEC = ToolSpec(
    name=EDIT_TOOL_NAME,
    description=(
        "Verändert ein vorhandenes Bild (ein vom Nutzer angehängtes oder ein vorher erzeugtes) "
        "nach der Anweisung und zeigt das Ergebnis direkt in der Antwort. Nutze es, wenn der "
        "Nutzer ein Bild ändern will („Mach den Himmel blau“, „Entferne den Text“). Beschreibe "
        "im Argument „prompt“ nur die Änderung. Kostet Geld: je Wunsch nur ein Bild."
    ),
    parameters={
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "description": "Die gewünschte Änderung am Bild."},
            "attachment_ids": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "Nummern der Bilder (Anhang #…); ohne Angabe die Bilder der "
                "letzten Nutzerfrage, sonst das letzte erzeugte Bild.",
            },
            "size": {
                "type": "string",
                "enum": list(FORMATS),
                "description": "Format: square, portrait, landscape. Standard square.",
            },
            "quality": {
                "type": "string",
                "enum": list(QUALITIES),
                "description": "Qualität; höher kostet mehr. Standard auto.",
            },
        },
        "required": ["prompt"],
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
    tooling.register_builtin(
        tooling.BuiltinTool(
            name=EDIT_TOOL_NAME,
            label=EDIT_TOOL_LABEL,
            spec=EDIT_TOOL_SPEC,
            available=_edit_tool_available,
            run=_edit_tool_run,
            confirm=tool_needs_confirmation,
        )
    )


register()
