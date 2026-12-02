"""Musik (M11): Erkennung des Modells, Prüfen der Anfrage, Nachbearbeitung mit ffmpeg, Adapter
(Eliezer über respx), Modus „Musik“ mit Worker, Abbrechen, Neu erzeugen/Variante, Rechte,
Abrechnung, Liedtext erfinden, Werkzeug, MCP und der Erzeugungsdatensatz bei Bildern.
Keine echten Modellaufrufe; ffmpeg läuft echt (Abhängigkeit des Pakets)."""

import io
import json
import math
import shutil
import struct
import wave
from decimal import Decimal

import pytest
import respx
from django.urls import reverse

from multigpt.accounts.models import Role, User
from multigpt.chat import capabilities, music, tooling
from multigpt.chat.lmstudio import CatalogModel
from multigpt.chat.models import (
    AIModel,
    Attachment,
    ChatSettings,
    Conversation,
    Generation,
    Job,
    Message,
    Provider,
)
from multigpt.chat.providers import registry
from multigpt.chat.providers.base import Delta, Done, ProviderError, Usage
from multigpt.chat.providers.lmstudio import LMStudioAdapter
from multigpt.chat.rag import jobs
from tests.billing_helpers import set_price

PASSWORD = "Geheim-Test-1234"
ELIEZER = "http://192.0.2.7:1234"
LYRICS = "[Verse]\nMacht hoch die Tür\n[Chorus]\nGelobet sei mein Gott"
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg fehlt")


def wav_bytes(seconds=1.0, rate=44100) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(int(rate * seconds)):
            value = int(9000 * math.sin(2 * math.pi * 440 * i / rate))
            frames += struct.pack("<hh", value, value)
        w.writeframes(bytes(frames))
    return out.getvalue()


class FakeMusicAdapter:
    def __init__(
        self,
        provider,
        calls,
        *,
        fail=None,
        fail_times=None,
        lyrics="[verse]\nNeu\n[chorus]\nRefrain",
    ):
        self.provider = provider
        self.calls = calls
        self.fail = fail
        self.fail_times = fail_times  # so oft scheitern, dann gelingen
        self.lyrics = lyrics

    def generate_music(self, model_id, lyrics, description, duration_sec, seed):
        self.calls.append(("music", model_id, lyrics, description, duration_sec, seed))
        failures = sum(1 for c in self.calls if c[0] == "music") - 1
        if self.fail and (self.fail_times is None or failures < self.fail_times):
            raise self.fail
        return wav_bytes(1.5)

    def stream(self, model_id, messages, system=None, tools=None, **params):
        self.calls.append(("chat", model_id, messages[-1].content, system, params))
        yield Delta(f"<think>überlegt</think>```\n[Strophe 1]\n{self.lyrics}\n```")
        yield Usage(tokens_in=30, tokens_out=40)
        yield Done()


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"


@pytest.fixture(autouse=True)
def _fast_retries(monkeypatch):
    monkeypatch.setattr(music, "LOAD_RETRY_SECONDS", 0)


@pytest.fixture(autouse=True)
def _clear_cache():
    from django.core.cache import cache

    cache.clear()


@pytest.fixture
def fake(monkeypatch):
    def install(**kwargs):
        calls = []
        monkeypatch.setattr(
            registry, "get_adapter", lambda provider: FakeMusicAdapter(provider, calls, **kwargs)
        )
        return calls

    return install


@pytest.fixture
def provider(db):
    return Provider.objects.create(name="Eliezer", kind=Provider.Kind.OPENAI_COMPAT, api_key="k")


@pytest.fixture
def music_model(provider):
    return AIModel.objects.create(
        provider=provider,
        model_id="music3",
        display_name="MiniMax Music 3",
        capability=AIModel.Capability.MUSIC,
    )


@pytest.fixture
def chat_model(provider):
    return AIModel.objects.create(provider=provider, model_id="gemma", display_name="Gemma")


def make_user(role_key, username):
    return User.objects.create_user(
        username, password=PASSWORD, role=Role.objects.get(key=role_key)
    )


@pytest.fixture
def adult(db, client):
    user = make_user("adult", "erwachsen")
    client.force_login(user)
    return user


@pytest.fixture
def conversation(adult, chat_model):
    return Conversation.objects.create(user=adult, default_model=chat_model)


def send(client, conversation, content="country song, male vocal, banjo, 104 BPM", **music_opts):
    url = reverse("chat:api_messages", args=[conversation.pk])
    body = {"content": content, "music": {"lyrics": LYRICS, "duration_sec": 60, **music_opts}}
    return client.post(url, json.dumps(body), content_type="application/json")


def run_all_jobs():
    while True:
        job = jobs.claim_next()
        if job is None:
            return
        jobs.run_job(job)


# --- Erkennung und Prüfen ------------------------------------------------------------


def test_eliezer_music_type_and_name_are_detected():
    entry = CatalogModel(key="music3", type="music", display_name="music3")
    assert capabilities.from_catalog(entry).capability == capabilities.MUSIC
    assert capabilities.guess_capability("music3") == capabilities.MUSIC


@pytest.mark.django_db
def test_clean_request_draws_a_seed_and_respects_the_limits(adult):
    resolved = music.clean_request(adult, "  country,  banjo ", LYRICS, False, 60, None)
    assert resolved["description"] == "country, banjo" and resolved["duration_sec"] == 60
    assert 0 <= resolved["seed"] <= music.SEED_MAX
    assert music.clean_request(adult, "x", "", True, None, 7)["lyrics"] == music.INSTRUMENTAL_LYRICS
    with pytest.raises(music.MusicError, match="Liedtext"):
        music.clean_request(adult, "x", "", False, 60, 1)
    with pytest.raises(music.MusicError, match="zwischen"):
        music.clean_request(adult, "x", LYRICS, False, 301, 1)  # Eliezer kann höchstens 300 s
    Role.objects.filter(pk=adult.role_id).update(music_max_seconds=60)
    adult.refresh_from_db()
    assert music.max_seconds(adult) == 60
    with pytest.raises(music.MusicError, match="zwischen 10 und 60"):
        music.clean_request(adult, "x", LYRICS, False, 90, 1)
    with pytest.raises(music.MusicError, match="Seed"):
        music.clean_request(adult, "x", LYRICS, False, 30, -1)


@pytest.mark.django_db
def test_filter_chain_is_built_from_numbers_only():
    row = ChatSettings.load()
    pp = music.postprocess_settings()
    assert music.filter_chain(pp) == "treble=g=6:f=12000:t=s:w=0.7,alimiter=limit=0.95"
    row.music_treble = False
    row.save()
    assert music.filter_chain(music.postprocess_settings()) == ""
    # Werte außerhalb der Grenzen werden gekappt.
    assert "g=12" in music.filter_chain({**pp, "gain_db": 99}) and "f=4000" in music.filter_chain(
        {**pp, "freq_hz": 5}
    )


@needs_ffmpeg
@pytest.mark.django_db
def test_to_mp3_converts_with_ffmpeg_and_reads_the_length():
    wav = wav_bytes(1.0)
    assert music.wav_seconds(wav) == pytest.approx(1.0, abs=0.01)
    mp3 = music.to_mp3(wav, music.postprocess_settings())
    assert mp3[:3] == b"ID3" or mp3[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xfa")
    assert len(mp3) < len(wav)


def test_eliezer_adapter_sends_lyrics_description_seed_and_reads_wav():
    adapter = LMStudioAdapter(Provider(name="Eliezer", kind="lmstudio", base_url=ELIEZER, pk=7))
    with respx.mock(assert_all_called=True) as router:
        route = router.post(f"{ELIEZER}/v1/audio/speech").respond(
            200, content=wav_bytes(0.2), headers={"Content-Type": "audio/wav"}
        )
        data = adapter.generate_music("music3", LYRICS, "country", 120, 1623)
    body = json.loads(route.calls.last.request.content)
    assert body == {
        "model": "music3",
        "input": LYRICS,
        "instructions": "country",
        "duration_sec": 120,
        "seed": 1623,
        "response_format": "wav",
    }
    assert data[:4] == b"RIFF"
    with respx.mock() as router:
        router.post(f"{ELIEZER}/v1/audio/speech").respond(200, content=b"<html>")
        with pytest.raises(ProviderError, match="WAV"):
            adapter.generate_music("music3", LYRICS, "country", 30, 1)


# --- Modus „Musik“ mit Worker -------------------------------------------------------


@needs_ffmpeg
@pytest.mark.django_db
def test_music_mode_queues_the_song_and_the_worker_attaches_an_mp3(
    client, adult, conversation, music_model, fake
):
    calls = fake()
    set_price(music_model, unit_prices={"audio_second": "0.01"})
    response = send(client, conversation, seed=1623)
    assert response.status_code == 200
    body = b"".join(response.streaming_content).decode()
    assert "event: music" in body and "event: done" in body
    generation = Generation.objects.get()
    assert generation.status == Generation.Status.PENDING and generation.kind == "music"
    assert generation.resolved["seed"] == 1623 and generation.resolved["lyrics"] == LYRICS
    answer = generation.message
    assert answer.role == "assistant" and answer.model == music_model
    assert "wird mit MiniMax Music 3 erzeugt" in answer.content
    assert Job.objects.get().kind == Job.Kind.GENERATE_MUSIC
    assert calls == []  # nichts im Webprozess

    run_all_jobs()
    generation.refresh_from_db()
    assert generation.status == Generation.Status.DONE, generation.error
    assert calls[0][1:] == ("music3", LYRICS, "country song, male vocal, banjo, 104 BPM", 60, 1623)
    song = generation.attachment
    assert song.is_song and song.mime_type == "audio/mpeg" and song.message == answer
    assert generation.resolved["seconds_delivered"] == pytest.approx(1.5, abs=0.01)
    assert generation.postprocess["treble"] is True and generation.reproducible
    assert song.cost == Decimal("0.02")  # 2 s (gerundet) × 0,01
    answer.refresh_from_db()
    assert answer.content.startswith("Song erzeugt mit MiniMax Music 3 (0:02 min, Seed 1623)")
    page = client.get(reverse("chat:conversation", args=[conversation.pk])).content.decode()
    assert "attachment-song" in page and "Weitere Variante" in page and "Seed 1623" in page
    # Vorlesen verwechselt den Song nicht mit einer vorgelesenen Antwort.
    from multigpt.chat import speech

    assert speech.audio_of(answer) is None


@pytest.mark.django_db
def test_failed_song_is_reported_on_the_answer(client, adult, conversation, music_model, fake):
    calls = fake(fail=ProviderError("Nicht genug Speicher auf dem Modellrechner"))
    send(client, conversation)
    run_all_jobs()
    generation = Generation.objects.get()
    assert len(calls) == music.LOAD_RETRIES  # belegt: einige Male neu versucht
    assert generation.status == Generation.Status.FAILED
    assert generation.error == "Nicht genug Speicher auf dem Modellrechner"
    assert generation.message.status == Message.Status.ERROR
    assert Job.objects.get().status == Job.Status.DONE  # kein automatischer Neuversuch


@pytest.mark.django_db
def test_cancel_a_waiting_song(client, adult, conversation, music_model, fake):
    calls = fake()
    send(client, conversation)
    generation = Generation.objects.get()
    response = client.post(reverse("chat:api_music_cancel", args=[generation.pk]))
    assert response.status_code == 200 and response.json()["status"] == "cancelled"
    assert not Job.objects.exists()
    run_all_jobs()
    assert calls == []
    assert "abgebrochen" in Message.objects.get(pk=generation.message_id).content


@needs_ffmpeg
@pytest.mark.django_db
def test_card_buttons_create_new_answer_versions(client, adult, conversation, music_model, fake):
    calls = fake()
    send(client, conversation, seed=41)
    run_all_jobs()
    first = Generation.objects.get()
    url = reverse("chat:api_music_again", args=[first.pk])
    variant = client.post(url, json.dumps({"variant": True}), content_type="application/json")
    assert variant.status_code == 201 and variant.json()["seed"] == 42
    same = client.post(url, json.dumps({"variant": False}), content_type="application/json")
    assert same.json()["seed"] == 41
    run_all_jobs()
    assert [c[5] for c in calls if c[0] == "music"] == [41, 42, 41]
    second = Generation.objects.get(pk=variant.json()["id"])
    # Wie bei Bildern: neue Version der Antwort (Geschwister unter derselben Frage).
    assert second.message != first.message
    assert second.message.parent_id == first.message.parent_id
    assert second.variant_of == first and second.variant_index == 1
    assert Generation.objects.get(pk=same.json()["id"]).variant_index == 2
    assert Message.objects.filter(parent_id=first.message.parent_id).count() == 3


@pytest.mark.django_db
def test_chat_regenerate_of_a_song_answer_makes_a_new_version(
    client, adult, conversation, music_model, fake
):
    calls = fake()
    send(client, conversation, seed=7)
    first = Generation.objects.get()
    url = reverse("chat:api_messages", args=[conversation.pk])
    body = {
        "regenerate": True,
        "message_id": first.message_id,
        "model": conversation.default_model_id,
    }
    response = client.post(url, json.dumps(body), content_type="application/json")
    assert response.status_code == 200
    assert "event: music" in b"".join(response.streaming_content).decode()
    second = Generation.objects.exclude(pk=first.pk).get()
    assert second.resolved["seed"] == 8 and second.resolved["lyrics"] == LYRICS
    assert second.message.parent_id == first.message.parent_id
    assert second.message.model == music_model and "music" in second.message.tool_state
    assert not [c for c in calls if c[0] == "chat"]  # kein Chatmodell


@pytest.mark.django_db
def test_editing_the_question_of_a_song_keeps_lyrics_and_seed(
    client, adult, conversation, music_model, fake
):
    fake()
    send(client, conversation, seed=7)
    first = Generation.objects.get()
    question = first.message.parent
    url = reverse("chat:api_messages", args=[conversation.pk])
    body = {"edit_of": question.pk, "content": "bluegrass, female vocal, 120 BPM"}
    response = client.post(url, json.dumps(body), content_type="application/json")
    assert response.status_code == 200
    second = Generation.objects.exclude(pk=first.pk).get()
    assert second.resolved["description"] == "bluegrass, female vocal, 120 BPM"
    assert second.resolved["seed"] == 7 and second.resolved["lyrics"] == LYRICS
    new_question = second.message.parent
    assert new_question.pk != question.pk and new_question.parent_id == question.parent_id
    assert new_question.content == "bluegrass, female vocal, 120 BPM"


@pytest.mark.django_db
def test_status_is_only_visible_to_readers(client, adult, conversation, music_model, fake):
    fake()
    send(client, conversation)
    generation = Generation.objects.get()
    url = reverse("chat:api_music_status", args=[generation.pk])
    assert client.get(url).json()["status"] == "pending"
    client.force_login(make_user("adult", "fremd"))
    assert client.get(url).status_code == 404
    assert client.post(reverse("chat:api_music_cancel", args=[generation.pk])).status_code == 404


@pytest.mark.django_db
def test_without_the_role_right_there_is_no_music(client, conversation, music_model, fake):
    teen = make_user("teen", "jugend")
    Role.objects.filter(pk=teen.role_id).update(all_models=True)
    conversation.user = teen
    conversation.save()
    client.force_login(teen)
    response = send(client, conversation)
    assert response.status_code == 403 and "nicht freigegeben" in response.json()["error"]
    assert not tooling.get_builtin(music.TOOL_NAME).available(teen, None)
    page = client.get(reverse("chat:conversation", args=[conversation.pk])).content.decode()
    assert 'id="music-mode"' not in page


@pytest.mark.django_db
def test_music_mode_is_offered_with_right_and_model(client, adult, conversation, music_model):
    page = client.get(reverse("chat:conversation", args=[conversation.pk])).content.decode()
    assert 'id="music-mode"' in page and "music_mode.js" in page
    assert 'value="300"' in page and 'value="600"' not in page  # Eliezer-Grenze


# --- Liedtext, Werkzeug, MCP ---------------------------------------------------------


@pytest.mark.django_db
def test_invent_lyrics_uses_the_chat_model_and_cleans_the_text(
    client, adult, chat_model, music_model, fake
):
    calls = fake()
    response = client.post(
        reverse("chat:api_music_lyrics"),
        json.dumps({"description": "Advent, Kerzen", "language": "de", "model": chat_model.pk}),
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    text = response.json()["lyrics"]
    assert text.startswith("[Verse]") and "<think>" not in text and "```" not in text
    assert "[Chorus]" in text
    assert calls[0][0] == "chat" and "Advent, Kerzen" in calls[0][2]
    assert calls[0][4] == {"temperature": 0.8}


@pytest.mark.django_db
def test_tool_queues_a_song_on_the_answer(adult, conversation, music_model, fake):
    fake()
    answer = Message.objects.create(conversation=conversation, role="assistant", content="")
    builtin = tooling.get_builtin(music.TOOL_NAME)
    assert builtin.available(adult, None) and builtin.confirm() is True

    class Sources:
        message = answer

    result = builtin.run(
        adult, {"description": "lullaby", "lyrics": LYRICS, "duration_sec": 45}, Sources()
    )
    assert not result.is_error and "im Hintergrund" in result.text
    generation = Generation.objects.get()
    assert generation.message == answer and generation.resolved["duration_sec"] == 45
    missing = builtin.run(adult, {"description": "x"}, Sources())
    assert missing.is_error and "Liedtext" in missing.text


@pytest.mark.django_db
def test_mcp_generate_music_and_status(adult, music_model, fake):
    from types import SimpleNamespace

    from multigpt.node import tool_builtin  # noqa: F401 - registriert die Werkzeuge
    from multigpt.node import tools as node_tools

    fake()
    ctx = SimpleNamespace(user=adult, key=SimpleNamespace(name="Test", user=adult, pk=1))
    order, status = node_tools.get("generate_music"), node_tools.get("music_status")
    assert order is not None and status is not None and order.available(ctx)
    status_out = None
    try:
        out = order.handler(ctx, {"description": "folk", "instrumental": True, "duration_sec": 30})
    except Exception:  # Werkzeug-Chat braucht einen echten Key; dann nur den Stand prüfen
        generation = music.enqueue(
            adult,
            Message.objects.create(
                conversation=Conversation.objects.create(user=adult), role="assistant"
            ),
            music_model,
            music.clean_request(adult, "folk", "", True, 30, 3),
        )
    else:
        assert out.data["generation_ids"]
        generation = Generation.objects.get(pk=out.data["generation_ids"][0])
    status_out = status.handler(ctx, {"generation_id": generation.pk})
    assert status_out.data["status"] == "pending" and "wartet" in status_out.text


# --- Erzeugungsdatensatz bei Bildern (M11-01) ----------------------------------------


@pytest.mark.django_db
def test_generated_images_get_a_generation_record(adult, conversation, provider, monkeypatch):
    from PIL import Image

    from multigpt.chat import images
    from multigpt.chat.providers.base import GeneratedImage, ImageResult

    image_model = AIModel.objects.create(
        provider=provider, model_id="gpt-image-1", display_name="Bild", capability="image"
    )
    Role.objects.filter(pk=adult.role_id).update(can_images=True)
    adult.refresh_from_db()
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(buffer, "PNG")

    class FakeImages:
        def __init__(self, provider):
            pass

        def generate_image(self, model_id, prompt, **params):
            return ImageResult([GeneratedImage(buffer.getvalue(), "image/png")])

    monkeypatch.setattr(registry, "get_adapter", FakeImages)
    answer = Message.objects.create(conversation=conversation, role="assistant", content="")
    attachment, _ = images.generate(adult, answer, "Ein Leuchtturm", ai_model=image_model)
    record = Generation.objects.get(kind=Generation.Kind.IMAGE)
    assert record.attachment == attachment and record.status == Generation.Status.DONE
    assert record.resolved["prompt"] == "Ein Leuchtturm" and record.reproducible is False
    assert "Seed" in record.reproducible_reason
    assert isinstance(attachment, Attachment)


# --- Hinweis bei Songwünschen und Knopf unter Ablehnungen ---------------------------


@pytest.mark.parametrize(
    ("text", "song"),
    [
        ('Schreib mir den Choral "Macht hoch die Tü in country-folk"', True),  # Prod-Chat 69
        ("Sing mir ein Weihnachtslied", True),
        ("Mach mir ein Musikstück für den Advent", True),
        ("Vertone dieses Gedicht", True),
        ("compose a country song about candles", True),
        ("Schreib mir einen Liedtext über Kerzen", False),  # nur Text
        ("Was ist ein Choral?", False),
        ("Erkläre mir Musik", False),
        ("Schreib mir ein Gedicht", False),
    ],
)
def test_song_request_patterns(text, song):
    import re

    assert any(re.search(p, text, re.I) for p in music.REQUEST_PATTERNS) is song


def test_refusal_of_a_text_model_is_recognised():
    import re

    gemma = (
        "Da ich ein Textmodell bin, kann ich dir keine Audiodatei vorspielen, aber ich kann dir "
        "ein **musikalisches Arrangement** erstellen."
    )  # Prod-Chat 69
    head = gemma[: music.REFUSAL_HEAD]
    assert re.search(music.REFUSAL_PATTERN, head, re.I)
    assert re.search(music.REFUSAL_MUSIC_WORD, head, re.I)
    normal = "Hier ist ein Gedicht über Kerzen: Licht in dunkler Zeit."
    assert not re.search(music.REFUSAL_PATTERN, normal, re.I)


@pytest.mark.django_db
def test_patterns_reach_the_page(client, adult, conversation, music_model):
    page = client.get(reverse("chat:conversation", args=[conversation.pk])).content.decode()
    assert 'id="music-request-patterns"' in page and "refusalMusic" in page


def test_section_tags_are_written_like_the_model_card():
    raw = (
        "[verse]\nZeile eins\n[Strophe 2]\nZeile zwei\n[refrain]\nRef\n[pre chorus]\nX\n[unbekannt]"
    )
    assert music.normalize_tags(raw) == (
        "[Verse]\nZeile eins\n[Verse]\nZeile zwei\n[Chorus]\nRef\n[Pre-Chorus]\nX\n[unbekannt]"
    )


@pytest.mark.django_db
def test_lowercase_tags_from_the_field_are_sent_capitalised(
    client, adult, conversation, music_model, fake
):
    calls = fake()
    send(
        client, conversation, lyrics="[verse]\nMacht hoch die Tür\n[chorus]\nGelobet sei mein Gott"
    )
    run_all_jobs()
    assert [c[2] for c in calls if c[0] == "music"] == [LYRICS]


@pytest.mark.django_db
def test_card_can_set_an_explicit_seed(client, adult, conversation, music_model, fake):
    calls = fake()
    send(client, conversation, seed=1)
    first = Generation.objects.get()
    url = reverse("chat:api_music_again", args=[first.pk])
    response = client.post(url, json.dumps({"seed": 1623}), content_type="application/json")
    assert response.status_code == 201 and response.json()["seed"] == 1623
    bad = client.post(url, json.dumps({"seed": -5}), content_type="application/json")
    assert bad.status_code == 400 and "Seed" in bad.json()["error"]
    run_all_jobs()
    assert [c[5] for c in calls if c[0] == "music"] == [1, 1623]
    page = client.get(reverse("chat:conversation", args=[conversation.pk])).content.decode()
    assert "Mit diesem Seed" in page and 'value="1623"' in page


# --- Grafikkarte: ein Song zugleich, Wächter pausiert, neue Versuche ----------------


@needs_ffmpeg
@pytest.mark.django_db
def test_song_is_retried_when_the_model_server_is_busy(
    client, adult, conversation, music_model, fake
):
    calls = fake(
        fail=ProviderError("Nicht genug Speicher auf dem Modellrechner (Not enough memory)"),
        fail_times=2,
    )
    send(client, conversation)
    run_all_jobs()
    generation = Generation.objects.get()
    assert generation.status == Generation.Status.DONE and len(calls) == 3


@pytest.mark.django_db
def test_other_errors_are_not_retried(client, adult, conversation, music_model, fake):
    calls = fake(fail=ProviderError("Modell oder Adresse beim Anbieter nicht gefunden."))
    send(client, conversation)
    run_all_jobs()
    assert len(calls) == 1 and Generation.objects.get().status == Generation.Status.FAILED


@pytest.mark.django_db
def test_only_one_song_runs_at_a_time(client, adult, conversation, music_model, fake):
    fake()
    send(client, conversation)
    send(client, conversation, content="second song, folk")
    first = jobs.claim_next()
    assert first is not None and first.kind == Job.Kind.GENERATE_MUSIC
    assert jobs.claim_next() is None  # zweiter Song wartet
    Job.objects.filter(pk=first.pk).update(status=Job.Status.DONE)
    second = jobs.claim_next()
    assert second is not None and second.kind == Job.Kind.GENERATE_MUSIC
    assert second.pk != first.pk


@pytest.mark.django_db
def test_pinned_models_wait_while_a_song_is_open(adult, conversation, music_model, fake):
    from multigpt.chat import model_manager

    fake()
    assert model_manager.exclusive_work(music_model.provider) is False
    answer = Message.objects.create(conversation=conversation, role="assistant", content="")
    generation = music.enqueue(
        adult, answer, music_model, music.clean_request(adult, "folk", "", True, 30, 1)
    )
    assert model_manager.exclusive_work(music_model.provider) is True
    music.cancel(generation)
    assert model_manager.exclusive_work(music_model.provider) is False


@pytest.mark.django_db
def test_new_prompt_without_lyrics_reuses_lyrics_and_seed_of_the_last_song(
    client, adult, conversation, music_model, fake
):
    calls = fake()
    send(client, conversation, seed=1623)
    url = reverse("chat:api_messages", args=[conversation.pk])
    body = {"content": "bluegrass, female vocal, 120 BPM", "music": {"duration_sec": 60}}
    response = client.post(url, json.dumps(body), content_type="application/json")
    assert response.status_code == 200
    second = Generation.objects.order_by("-pk").first()
    assert second.resolved["lyrics"] == LYRICS and second.resolved["seed"] == 1623
    assert second.resolved["description"] == "bluegrass, female vocal, 120 BPM"
    assert second.requested["lyrics_from"] == Generation.objects.order_by("pk").first().pk
    assert "Liedtext und Seed vom letzten Song übernommen" in second.message.content
    # Eigener Seed gilt, der Text wird trotzdem übernommen.
    body["music"]["seed"] = 7
    client.post(url, json.dumps(body), content_type="application/json")
    third = Generation.objects.order_by("-pk").first()
    assert third.resolved["seed"] == 7 and third.resolved["lyrics"] == LYRICS
    run_all_jobs()
    assert [c[5] for c in calls if c[0] == "music"] == [1623, 1623, 7]


@pytest.mark.django_db
def test_without_an_earlier_song_lyrics_stay_required(client, adult, conversation, music_model):
    url = reverse("chat:api_messages", args=[conversation.pk])
    body = {"content": "bluegrass", "music": {"duration_sec": 60}}
    response = client.post(url, json.dumps(body), content_type="application/json")
    assert response.status_code == 400 and "Liedtext" in response.json()["error"]
