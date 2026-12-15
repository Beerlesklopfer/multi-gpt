"""Demodaten für die Sichtprüfungen (nach docs/website/tools/demo_seed.py ausführen).

    DATABASE_URL=postgres:///multigpt_demo python manage.py shell < scripts/sichtpruefung/seed_ui.py

Legt den Anbieter „Fake“ (scripts/sichtpruefung/fake_provider.py auf Port 8099) mit Chat-,
zwei Bild-, Erkennungs- und Vorlesemodell an, gibt den Rollen die nötigen Rechte, setzt die
Standardmodelle, legt sieben MCP-Server (Werkzeugauswahl mit Suchfeld) und für Anna ein
geteiltes Projekt an. Nur gegen eine Demo-Datenbank.
"""

from django.conf import settings
from django.contrib.auth import get_user_model

from multigpt.accounts.models import Role
from multigpt.chat.models import (
    AIModel,
    ChatSettings,
    Conversation,
    McpServer,
    Project,
    Provider,
    Share,
)
from multigpt.chat.services import append_message

if "demo" not in settings.DATABASES["default"]["NAME"]:
    raise SystemExit("Abbruch: keine Demo-Datenbank.")

User = get_user_model()
anna, ben = User.objects.get(username="anna"), User.objects.get(username="ben")

fake, _ = Provider.objects.update_or_create(
    name="Fake",
    defaults={
        "kind": "openai_compat",
        "base_url": "http://127.0.0.1:8099/v1",
        "is_local": True,
        "check_status": False,
        "active": True,
    },
)


def model(model_id, name, capability, **extra):
    obj, _ = AIModel.objects.update_or_create(
        provider=fake,
        model_id=model_id,
        defaults={"display_name": name, "capability": capability, "active": True, **extra},
    )
    return obj


chat = model(
    "fake-chat",
    "Fake Chat",
    "chat",
    supports_tools=True,
    supports_vision=True,
    sort_order=0,
    mcp_access="all",
)
image = model(
    "fake-image", "Fake Bild", "image", can_edit_images=True, image_continue_max_chars=None
)
image2 = model(
    "fake-image-2", "Fake Bild 2", "image", can_edit_images=True, image_continue_max_chars=50
)
stt = model("fake-stt", "Fake Erkennung", "stt")
tts = model("fake-tts", "Fake Vorlesen", "tts")
song = model("fake-music", "Fake Musik", "music")

for key in ("admin", "adult"):
    Role.objects.filter(key=key).update(
        can_images=True,
        can_voice=True,
        can_share=True,
        can_compute=True,
        can_create_documents=True,
        all_models=True,
        can_music=True,
    )

cs = ChatSettings.load() if hasattr(ChatSettings, "load") else ChatSettings.objects.first()
cs.default_image_model = image
cs.default_stt_model = stt
cs.default_tts_model = tts
cs.image_tool_confirm = False
cs.save()

for i in range(1, 8):
    McpServer.objects.update_or_create(
        name=f"Werkzeuge {i}",
        defaults={"transport": "http", "url": f"http://127.0.0.1:{8200 + i}/mcp", "active": True},
    )

project, _ = Project.objects.get_or_create(owner=anna, name="Haus und Garten")
Share.objects.get_or_create(project=project, user=ben, defaults={"can_write": True})
garden = Conversation.objects.filter(user=anna, project=project).first()
if garden is None:
    garden = Conversation.objects.create(user=anna, title="Garten im Herbst", project=project)
    append_message(garden, role="user", content="Was pflanze ich im Herbst?", author=anna)
    append_message(
        garden, role="assistant", content="Tulpen und Narzissen.", model=chat, status="complete"
    )

refusal = Conversation.objects.filter(user=anna, title="Bildwunsch abgelehnt").first()
if refusal is None:
    refusal = Conversation.objects.create(
        user=anna, title="Bildwunsch abgelehnt", default_model=chat
    )
    append_message(refusal, role="user", content="Mal mir eine Katze", author=anna)
    append_message(
        refusal,
        role="assistant",
        model=chat,
        status="complete",
        content="Ich kann leider keine Bilder erzeugen. Ich bin ein Textmodell und kann dir nur "
        "beschreiben, wie das Bild aussehen könnte.",
    )

print("Sichtprüfung: Daten angelegt.", "Projekt", project.pk, "Ablehnung", refusal.pk)
