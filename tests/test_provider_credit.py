"""Statusprüfung: DeepSeek ohne Guthaben gilt als offline, obwohl die Modellliste antwortet."""

from decimal import Decimal

import pytest

from multigpt.billing import provider_costs
from multigpt.chat import status as provider_status
from multigpt.chat.models import Provider
from multigpt.chat.providers import registry
from multigpt.chat.providers.base import CheckResult


class OnlineAdapter:
    def __init__(self, provider):
        pass

    def check(self, timeout=5):
        return CheckResult(online=True, models=["deepseek-v4-pro"])


@pytest.fixture
def deepseek(db, monkeypatch):
    monkeypatch.setattr(registry, "get_adapter", OnlineAdapter)
    return Provider.objects.create(
        name="DeepSeek",
        kind=Provider.Kind.OPENAI_COMPAT,
        base_url="https://api.deepseek.com/v1",
        api_key="sk-test",
        check_status=True,
    )


def test_deepseek_without_balance_is_offline_with_the_reason(deepseek, monkeypatch):
    monkeypatch.setattr(provider_costs, "fetch_balance", lambda key: (Decimal("0"), "USD", False))
    result = provider_status.check_provider(deepseek)
    assert result.online is True  # die Modellliste antwortet
    deepseek.refresh_from_db()
    assert deepseek.online is False
    assert (
        deepseek.last_error == "Kein Guthaben: Kontostand 0,00 USD. Bitte beim Anbieter aufladen."
    )


def test_deepseek_with_balance_and_failing_balance_query_stay_online(deepseek, monkeypatch):
    monkeypatch.setattr(provider_costs, "fetch_balance", lambda key: (Decimal("4.2"), "USD", True))
    provider_status.check_provider(deepseek)
    deepseek.refresh_from_db()
    assert deepseek.online is True and deepseek.last_error == ""

    def broken(key):
        raise provider_costs.CostError("Netz weg")

    monkeypatch.setattr(provider_costs, "fetch_balance", broken)
    provider_status.check_provider(deepseek)
    deepseek.refresh_from_db()
    assert deepseek.online is True


def test_other_providers_are_not_asked_for_a_balance(db, monkeypatch):
    monkeypatch.setattr(registry, "get_adapter", OnlineAdapter)
    calls = []
    monkeypatch.setattr(provider_costs, "fetch_balance", lambda key: calls.append(key))
    other = Provider.objects.create(
        name="OpenAI", kind=Provider.Kind.OPENAI_COMPAT, api_key="sk", check_status=True
    )
    provider_status.check_provider(other)
    assert calls == []
