import json
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from io import StringIO
from time import monotonic

import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.assistant.models import QuotaAccount, QuotaReservation
from apps.assistant.providers import (
    CLOUDFLARE_GENERATION_MODEL, CloudflareProvider, EmbeddingReply,
    GenerationReply, GenerationRequest, GroqProvider, Message, ProviderRateLimited, ProviderTimeout, ProviderUnavailable,
)
from apps.assistant.quota import QuotaLimits
from apps.assistant.runtime import (
    Broker, BrokerUnavailable, CloudflareCatalogEmbedder, ProviderSlot, VerifiedAccount, start_broker, verified_account,
)
from apps.catalog.embeddings import CLOUDFLARE_MODEL, EMBEDDING_DIMENSIONS


REQUEST = GenerationRequest((Message("user", "Count completed lines."),), {"type": "object"})


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("budget, expected", [(15, 10), (3, 3)])
def test_cloudflare_generation_timeout_respects_deadline_and_keeps_reservation(budget, expected, monkeypatch):
    monkeypatch.setattr("apps.assistant.runtime.monotonic", lambda: 100.0)
    timeouts = []

    def slow(*args, timeout, **kwargs):
        timeouts.append(timeout)
        raise ProviderTimeout()

    account = "d" * 32
    client = CloudflareProvider(account, "dummy", free_verified=True, transport=slow)
    slot = ProviderSlot(client, VerifiedAccount(account))
    broker = Broker((slot,), deadline=100 + budget)
    with pytest.raises(BrokerUnavailable):
        broker.generate(REQUEST)
    assert timeouts == [expected]
    assert broker.attempts[0].outcome == "timed out"
    assert QuotaReservation.objects.get().settled_at is None
    paused = Broker((slot,))
    with pytest.raises(BrokerUnavailable):
        paused.generate(REQUEST)
    assert paused.attempts[0].outcome == "circuit" and paused.generation_calls == 0


@pytest.mark.django_db(transaction=True)
def test_rate_limit_commits_usage_and_falls_back_to_groq_once():
    calls = []

    def primary(*args, **kwargs):
        calls.append("cloudflare")
        assert QuotaReservation.objects.filter(account__provider="cloudflare", settled_at__isnull=True).exists()
        raise ProviderRateLimited(120)

    def fallback(*args, **kwargs):
        calls.append("groq")
        assert QuotaReservation.objects.filter(account__provider="groq", settled_at__isnull=True).exists()
        return {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 7}}

    broker = Broker((
        ProviderSlot(CloudflareProvider("a" * 32, "dummy-cloudflare", free_verified=True, transport=primary), VerifiedAccount("a" * 32)),
        ProviderSlot(GroqProvider("dummy-groq", free_verified=True, transport=fallback), VerifiedAccount("org-synthetic")),
    ))
    assert broker.generate(REQUEST) == GenerationReply("{}", 20, 7)
    with pytest.raises(BrokerUnavailable) as unavailable:
        broker.generate(REQUEST)
    assert unavailable.value.reset_at > timezone.now() + timedelta(seconds=110)
    assert calls == ["cloudflare", "groq"]
    assert QuotaAccount.objects.get(provider="cloudflare").blocked_until == unavailable.value.reset_at
    estimate = QuotaReservation.objects.get(account__provider="cloudflare")
    assert estimate.settled_at is None and estimate.charged_units > 0
    used = QuotaReservation.objects.get(account__provider="groq")
    assert used.charged_units == 27 and used.settled_at


@pytest.mark.django_db(transaction=True)
def test_two_exhausted_budgets_prevent_all_model_calls():
    def blocked(*args, **kwargs):
        pytest.fail("An exhausted provider received a call.")

    broker = Broker((
        ProviderSlot(CloudflareProvider("b" * 32, "dummy-cloudflare", free_verified=True, transport=blocked),
                     VerifiedAccount("b" * 32, QuotaLimits(neurons_per_day=0))),
        ProviderSlot(GroqProvider("dummy-groq", free_verified=True, transport=blocked),
                     VerifiedAccount("org-disabled", QuotaLimits(requests_per_minute=0))),
    ))
    for _ in range(2):
        with pytest.raises(BrokerUnavailable):
            broker.generate(REQUEST)
    assert broker.generation_calls == 0
    assert [event.outcome for event in broker.attempts] == ["quota", "quota"]
    assert not QuotaReservation.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_catalog_embeddings_and_generation_use_one_cloudflare_account():
    class ResponseStub:
        available = True
        provider = "cloudflare"
        model = CLOUDFLARE_GENERATION_MODEL

        def embed(self, texts, *, timeout):
            return EmbeddingReply(((1.0,) * EMBEDDING_DIMENSIONS,), 15)

        def generation_input_bound(self, request):
            return 300

        def generate(self, request, *, timeout):
            raise ProviderUnavailable()

    slot = ProviderSlot(ResponseStub(), VerifiedAccount("c" * 32))
    adapter = CloudflareCatalogEmbedder(slot)
    assert adapter.reserve_budget(CLOUDFLARE_MODEL, 90)
    assert len(adapter.embed_batch(["metadata"])[0]) == EMBEDDING_DIMENSIONS
    with pytest.raises(BrokerUnavailable):
        Broker((slot,)).generate(REQUEST)
    assert QuotaAccount.objects.count() == 1
    assert set(QuotaReservation.objects.values_list("model_name", flat=True)) == {
        CLOUDFLARE_MODEL, CLOUDFLARE_GENERATION_MODEL,
    }


def test_verified_configuration_binds_plan_account_date_and_credential(settings, tmp_path):
    day = date(2026, 12, 31)
    account = "org-synthetic"
    key = "dummy-credential"
    record = {"account": account, "plan": "free", "verified_on": day.isoformat(),
              "credential_sha256": sha256(key.encode()).hexdigest(), "limits": {"requests_per_day": 20}}
    verify = {"provider": "groq", "account": account, "credential": key, "today": day}
    assert verified_account(record, **verify).limits.requests_per_day == 20
    assert verified_account({**record, "plan": "developer"}, **verify) is None
    assert verified_account({**record, "account": "other-org"}, **verify) is None
    assert verified_account({**record, "limits": {"requests_per_day": 81}}, **verify) is None
    assert verified_account(record, **{**verify, "credential": "different-key"}) is None
    assert verified_account(record, **{**verify, "today": day + timedelta(days=7)}) is None
    settings.AI_ENABLED = True
    settings.AI_FREE_VERIFICATION_FILE = str(tmp_path / "missing.json")
    settings.GROQ_API_KEY = key
    assert start_broker(synthetic=True).embed_question("sales") is None
    with pytest.raises(BrokerUnavailable):
        start_broker(synthetic=True).generate(REQUEST)


def test_cloudflare_verification_command_enables_the_configured_token_without_exposing_it(settings, tmp_path):
    settings.AI_ENABLED = True
    settings.CLOUDFLARE_ACCOUNT_ID = "a" * 32
    settings.CLOUDFLARE_API_TOKEN = "dummy-cloudflare"
    today = datetime.now(UTC).date()
    stdout = StringIO()
    call_command("cloudflare_verification", "--verified-on", today.isoformat(), stdout=stdout)
    payload = stdout.getvalue()
    assert settings.CLOUDFLARE_API_TOKEN not in payload
    assert json.loads(payload)["cloudflare"]["account"] == settings.CLOUDFLARE_ACCOUNT_ID

    settings.AI_FREE_VERIFICATION_JSON = payload
    cloudflare, groq = start_broker(synthetic=True).slots
    assert cloudflare.client.available and cloudflare.verification.account == settings.CLOUDFLARE_ACCOUNT_ID
    assert groq.verification is None
    settings.CLOUDFLARE_API_TOKEN = "rotated-dummy-token"
    assert not start_broker(synthetic=True).slots[0].client.available
    settings.CLOUDFLARE_API_TOKEN = "dummy-cloudflare"

    evidence = tmp_path / "free-providers.json"
    evidence.write_text(payload, encoding="utf-8")
    settings.AI_FREE_VERIFICATION_FILE = str(evidence)
    settings.AI_FREE_VERIFICATION_JSON = ""
    assert start_broker(synthetic=True).slots[0].client.available
    settings.AI_FREE_VERIFICATION_JSON = "{"
    assert not start_broker(synthetic=True).slots[0].client.available
    settings.AI_FREE_VERIFICATION_JSON = " " * 8192 + payload
    assert not start_broker(synthetic=True).slots[0].client.available


def test_fake_mode_is_limited_to_synthetic_workspaces(settings):
    settings.AI_ENABLED = False
    settings.AI_FAKE_ENABLED = True
    assert start_broker(synthetic=True).slots[0].client.provider == "fake"
    expired = start_broker(synthetic=True, deadline=monotonic())
    with pytest.raises(BrokerUnavailable):
        expired.generate(REQUEST)
    assert expired.generation_calls == 0
    with pytest.raises(BrokerUnavailable):
        start_broker(synthetic=False).generate(REQUEST)
