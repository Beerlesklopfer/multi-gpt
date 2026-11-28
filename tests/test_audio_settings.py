# ruff: noqa: F401, F811 - Fixtures aus tests/test_speech.py
"""Einstellungen › Audio: Erkennungssprache als Auswahl, Stilleprüfung, Werte für den Chat."""

import pytest
from django.urls import reverse

from multigpt.chat import speech
from multigpt.chat.models import SpeechPreference
from tests.test_speech import (
    _clear_cache,
    adult,
    fake,
    make_user,
    provider,
    stt_model,
    tts_model,
)

BASE = {"citation_style": "apa", "citation_locator": "on", "context_menu": "on"}


@pytest.mark.django_db
def test_audio_section_shows_microphone_check_and_silence_fields(client, adult, stt_model, fake):
    fake()
    page = client.get(reverse("settings")).content.decode()
    assert 'id="audio"' in page and 'id="sprache"' in page  # alter Anker bleibt
    assert 'id="audio-test"' in page and "settings_audio.js" in page and "audio_tools.js" in page
    assert 'name="speech-silence_check"' in page and 'name="speech-min_level_db"' in page
    assert '<option value="de" selected>Deutsch</option>' in page
    assert reverse("chat:api_speech_transcribe") in page


@pytest.mark.django_db
def test_microphone_check_needs_speech_recognition(client, adult, tts_model, fake):
    fake()
    page = client.get(reverse("settings")).content.decode()
    assert 'id="audio"' in page  # Vorlesen ja
    assert 'id="audio-test"' not in page and "settings_audio.js" not in page


@pytest.mark.django_db
def test_silence_settings_are_saved_and_reach_the_chat(client, adult, stt_model, fake):
    fake()
    url = reverse("settings")
    response = client.post(url, {**BASE, "speech-stt_language": "", "speech-min_level_db": "-55"})
    assert response.status_code == 302, response.content.decode()[:400]
    pref = SpeechPreference.objects.get(user=adult)
    assert (pref.stt_language, pref.silence_check, pref.min_level_db) == ("", False, -55)
    assert speech.silence(adult) == {"check": False, "min_db": -55, "min_seconds": 0.8}
    chat = client.get(reverse("chat:index")).content.decode()
    assert 'data-speech-silence-check="false"' in chat and 'data-speech-min-db="-55"' in chat
    assert "audio_tools.js" in chat

    client.post(url, {**BASE, "speech-stt_language": "de-DE", "speech-silence_check": "on"})
    pref.refresh_from_db()
    assert (pref.stt_language, pref.silence_check, pref.min_level_db) == ("de", True, -45)


@pytest.mark.django_db
def test_defaults_without_preference(adult):
    assert speech.silence(adult) == {"check": True, "min_db": -45, "min_seconds": 0.8}


@pytest.mark.django_db
def test_a_custom_language_code_stays_selectable(client, adult, stt_model, fake):
    fake()
    SpeechPreference.objects.create(user=adult, stt_language="sv")
    page = client.get(reverse("settings")).content.decode()
    assert '<option value="sv" selected>sv (eigener Code)</option>' in page
    response = client.post(reverse("settings"), {**BASE, "speech-stt_language": "sv"})
    assert response.status_code == 302


@pytest.mark.django_db
def test_unknown_level_is_rejected(client, adult, stt_model, fake):
    fake()
    response = client.post(reverse("settings"), {**BASE, "speech-min_level_db": "-3"})
    assert response.status_code == 200
    assert not SpeechPreference.objects.filter(user=adult).exists()
