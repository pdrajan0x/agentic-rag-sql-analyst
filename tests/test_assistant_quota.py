from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from django.db import close_old_connections, connection, transaction

from apps.assistant import quota
from apps.assistant.models import QuotaAccount, QuotaReservation
from apps.assistant.quota import (
    CLOUDFLARE_EMBEDDING_MODEL,
    CLOUDFLARE_GENERATION_MODEL,
    GROQ_GENERATION_MODEL,
    QuotaDenied,
    QuotaLimits,
    QuotaUnavailable,
    open_circuit,
    quota_status,
    reconcile,
    reserve,
)

pytestmark = pytest.mark.django_db(transaction=True)
DAY_END = datetime(2026, 12, 31, 23, 59, 55, tzinfo=UTC)


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = DAY_END

    clock = Clock()
    monkeypatch.setattr(quota, "_now", lambda: clock.now)
    return clock


def test_cloudflare_models_share_persistent_account_budget_and_reset_at_utc_midnight(clock):
    account = "dedicated-cloudflare-account"
    embedding = reserve(
        "cloudflare", account, CLOUDFLARE_EMBEDDING_MODEL, 165, limits=QuotaLimits(neurons_per_day=3),
    )
    generation = reserve("cloudflare", account, CLOUDFLARE_GENERATION_MODEL, 20, 3)
    assert (embedding.charged_units, generation.charged_units) == (1, 1)

    connection.close()
    account_state = QuotaAccount.objects.get()
    assert account_state.account_fingerprint != account and account_state.limits == {"neurons_per_day": 3}
    with pytest.raises(QuotaDenied) as denied:
        reserve("cloudflare", account, CLOUDFLARE_EMBEDDING_MODEL, 166)
    assert denied.value.reason == "quota"
    midnight = datetime(2027, 1, 1, tzinfo=UTC)
    assert denied.value.reset_at == midnight and QuotaReservation.objects.count() == 2

    other = reserve("cloudflare", "another-account", CLOUDFLARE_EMBEDDING_MODEL, 166)
    assert other.charged_units == 2
    clock.now = midnight
    again = reserve("cloudflare", account, CLOUDFLARE_EMBEDDING_MODEL, 166)
    assert again.charged_units == 2
    assert QuotaReservation.objects.get(pk=generation.pk).settled_at is None


def test_groq_uses_minute_request_count_and_rolling_day(clock):
    account = "dedicated-groq-org"
    for _ in range(8):
        reserve("groq", account, GROQ_GENERATION_MODEL, 80, 20)
    with pytest.raises(QuotaDenied) as denied:
        reserve("groq", account, GROQ_GENERATION_MODEL, 80, 20)
    assert denied.value.reset_at == DAY_END + timedelta(minutes=1)
    clock.now += timedelta(minutes=1)
    reserve("groq", account, GROQ_GENERATION_MODEL, 80, 20)

    other = "daily-cap-org"
    reserve("groq", other, GROQ_GENERATION_MODEL, 5, 1, limits=QuotaLimits(requests_per_day=2))
    first = clock.now
    clock.now += timedelta(seconds=45)
    reserve("groq", other, GROQ_GENERATION_MODEL, 5, 1)
    clock.now += timedelta(seconds=30)
    with pytest.raises(QuotaDenied) as denied:
        reserve("groq", other, GROQ_GENERATION_MODEL, 5, 1)
    assert denied.value.reset_at == first + timedelta(days=1)
    clock.now = denied.value.reset_at
    reserve("groq", other, GROQ_GENERATION_MODEL, 5, 1)


def test_quota_estimates_honor_reservations_resets_and_verified_caps(clock):
    account = "settings-verified-account"
    initial = quota_status("cloudflare", account, limits=QuotaLimits(neurons_per_day=4))
    assert initial.windows[0].remaining == 4 and QuotaAccount.objects.count() == 0
    reserve("cloudflare", account, CLOUDFLARE_EMBEDDING_MODEL, 165, limits=QuotaLimits(neurons_per_day=3))
    reserve("cloudflare", account, CLOUDFLARE_GENERATION_MODEL, 20, 3)
    reopened = open_circuit("cloudflare", account, 15)
    estimate = quota_status("cloudflare", account)
    assert estimate.windows[0].remaining == 1 and estimate.blocked_until == reopened
    assert estimate.reset_at == datetime(2027, 1, 1, tzinfo=UTC)
    clock.now = estimate.reset_at
    assert quota_status("cloudflare", account).windows[0].remaining == 3

    org = "settings-groq-org"
    reserve("groq", org, GROQ_GENERATION_MODEL, 4, 1, limits=QuotaLimits(requests_per_minute=1, tokens_per_minute=6))
    estimate = quota_status("groq", org)
    assert [window.remaining for window in estimate.windows[:2]] == [0, 1]
    assert estimate.reset_at == clock.now + timedelta(minutes=1)


def test_groq_reconciliation_shrinks_or_increases_real_usage_and_is_idempotent(clock):
    account = "measured-usage-org"
    first = reserve("groq", account, GROQ_GENERATION_MODEL, 4, 1, limits=QuotaLimits(tokens_per_minute=5))
    with pytest.raises(QuotaUnavailable):
        reconcile(first, 0, 0)
    with pytest.raises(QuotaDenied) as denied:
        reserve("groq", account, GROQ_GENERATION_MODEL, 1, 1)
    assert denied.value.reset_at == clock.now + timedelta(minutes=1)

    recorded = reconcile(first, 1, 1)
    assert recorded.charged_units == 2 and recorded.settled_at == clock.now
    clock.now += timedelta(seconds=15)
    assert reconcile(first, 1, 1).settled_at == recorded.settled_at
    with pytest.raises(QuotaUnavailable, match="already recorded"):
        reconcile(first, 1, 0)

    second = reserve("groq", account, GROQ_GENERATION_MODEL, 2, 1)
    assert reconcile(second, 3, 3).charged_units == 6
    with pytest.raises(QuotaDenied) as denied:
        reserve("groq", account, GROQ_GENERATION_MODEL, 1, 1)
    assert denied.value.reset_at == clock.now + timedelta(minutes=1)


def test_circuit_is_account_specific_persistent_and_cannot_be_shortened(clock):
    account = "provider-retry-after"
    expected = open_circuit("groq", account, 85)
    connection.close()
    assert open_circuit("groq", account, 1) == expected
    with pytest.raises(QuotaDenied) as denied:
        reserve("groq", account, GROQ_GENERATION_MODEL, 40, 20)
    assert (denied.value.reason, denied.value.reset_at) == ("circuit", expected)
    assert not QuotaReservation.objects.exists()
    reserve("groq", "separate-org", GROQ_GENERATION_MODEL, 40, 20)
    clock.now = expected
    reserve("groq", account, GROQ_GENERATION_MODEL, 40, 20)


def test_disallowed_limits_and_calls_without_a_committed_reservation_fail_closed(clock):
    account = "test-org"
    with pytest.raises(QuotaUnavailable, match="only lower"):
        reserve("groq", account, GROQ_GENERATION_MODEL, 20, 10, limits=QuotaLimits(requests_per_day=81))
    with pytest.raises(QuotaUnavailable, match="model is unavailable"):
        reserve("groq", account, "unsupported-model", 20, 10)
    with pytest.raises(QuotaUnavailable, match="maximum output token budget"):
        reserve("groq", account, GROQ_GENERATION_MODEL, 20)
    with transaction.atomic(), pytest.raises(QuotaUnavailable, match="Complete the database transaction"):
        reserve("groq", account, GROQ_GENERATION_MODEL, 20, 10)
    assert not QuotaReservation.objects.exists()

    # A tightened cap persists even when the operation that applied it was denied.
    with pytest.raises(QuotaDenied) as denied:
        reserve("groq", account, GROQ_GENERATION_MODEL, 20, 10, limits=QuotaLimits(tokens_per_minute=10))
    assert denied.value.reset_at is None
    with pytest.raises(QuotaDenied):
        reserve("groq", account, GROQ_GENERATION_MODEL, 20, 10)


def test_concurrent_workers_cannot_both_reserve_the_same_remaining_capacity(clock):
    barrier = Barrier(2, timeout=10)

    def attempt():
        close_old_connections()
        try:
            barrier.wait()
            reserve("groq", "concurrent-org", GROQ_GENERATION_MODEL, 3_500, 1_000)
            return "reserved"
        except QuotaDenied:
            return "denied"
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(lambda _: attempt(), range(2)))
    assert sorted(outcomes) == ["denied", "reserved"]
    assert QuotaAccount.objects.count() == QuotaReservation.objects.count() == 1
