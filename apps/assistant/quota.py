"""Account-wide usage reservations for the project's verified free-only providers."""

from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from math import isfinite

from django.db import connection, transaction
from django.db.models import Sum

from .models import QuotaAccount, QuotaReservation

CLOUDFLARE_GENERATION_MODEL = "@cf/openai/gpt-oss-120b"
CLOUDFLARE_EMBEDDING_MODEL = "@cf/baai/bge-base-en-v1.5"
GROQ_GENERATION_MODEL = "openai/gpt-oss-120b"

CLOUDFLARE_RATES = {
    CLOUDFLARE_GENERATION_MODEL: (31_818, 68_182),
    CLOUDFLARE_EMBEDDING_MODEL: (6_058, 0),
}
DEFAULT_LIMITS = {
    QuotaAccount.Provider.CLOUDFLARE: {"neurons_per_day": 8_000},
    QuotaAccount.Provider.GROQ: {
        "requests_per_minute": 8, "requests_per_day": 80, "tokens_per_minute": 6_400, "tokens_per_day": 160_000,
    },
}
MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)


class QuotaUnavailable(Exception):
    """A quota operation could not establish a safe accounting boundary."""


class QuotaDenied(QuotaUnavailable):
    def __init__(self, reason: str, reset_at: datetime | None):
        self.reason = reason
        self.reset_at = reset_at
        super().__init__("The provider is temporarily unavailable." if reason == "circuit" else "The free quota is unavailable.")


@dataclass(frozen=True)
class QuotaLimits:
    neurons_per_day: int | None = None
    requests_per_minute: int | None = None
    requests_per_day: int | None = None
    tokens_per_minute: int | None = None
    tokens_per_day: int | None = None


@dataclass(frozen=True)
class QuotaWindow:
    label: str
    remaining: int
    limit: int


@dataclass(frozen=True)
class QuotaStatus:
    windows: tuple[QuotaWindow, ...]
    blocked_until: datetime | None
    reset_at: datetime | None


def quota_status(provider, account, *, limits=None) -> QuotaStatus:
    """Read the application ledger without reserving usage or contacting a provider."""
    provider, fingerprint = _provider_key(provider, account)
    configured = _validated_limits(provider, limits)
    stored = QuotaAccount.objects.filter(provider=provider, account_fingerprint=fingerprint).first()
    caps = {key: min(limit, stored.limits.get(key, limit)) if stored else limit for key, limit in configured.items()}
    now = _now()
    blocked = stored.blocked_until if stored and stored.blocked_until and stored.blocked_until > now else None

    if provider == QuotaAccount.Provider.CLOUDFLARE:
        start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        reset = start + DAY
        used = stored.reservations.filter(placed_at__gte=start, placed_at__lt=reset).aggregate(
            total=Sum("charged_units", default=0),
        )["total"] if stored else 0
        cap = caps["neurons_per_day"]
        return QuotaStatus((QuotaWindow("Neurons today", max(0, cap - used), cap),), blocked, reset)

    reservations = tuple(stored.reservations.filter(placed_at__gt=now - DAY).order_by("placed_at", "pk").values_list(
        "placed_at", "charged_units",
    )) if stored else ()
    windows = []
    resets = []
    for span, duration in (("minute", MINUTE), ("day", DAY)):
        active = [(at, charge) for at, charge in reservations if at > now - duration]
        requests, tokens = caps[f"requests_per_{span}"], caps[f"tokens_per_{span}"]
        windows.extend((
            QuotaWindow(f"Requests per {span}", max(0, requests - len(active)), requests),
            QuotaWindow(f"Tokens per {span}", max(0, tokens - sum(charge for _, charge in active)), tokens),
        ))
        if requests and tokens and (reset := _rolling_reset(active, now, duration, 1, requests, tokens)):
            resets.append(reset)
    return QuotaStatus(tuple(windows), blocked, max(resets, default=None))


def _provider_key(provider, account):
    if not isinstance(provider, str) or provider not in DEFAULT_LIMITS:
        raise QuotaUnavailable("A supported provider and stable account identifier are required.")
    if not isinstance(account, str) or not account.strip() or len(account) > 255:
        raise QuotaUnavailable("A supported provider and stable account identifier are required.")
    return provider, sha256(account.strip().encode()).hexdigest()


def _validated_limits(provider, limits):
    defaults = DEFAULT_LIMITS[provider]
    configured = dict(defaults)
    if limits is not None:
        if not isinstance(limits, QuotaLimits):
            raise QuotaUnavailable("The configured quota limits are invalid.")
        for key, limit in asdict(limits).items():
            if limit is not None:
                if key not in defaults or type(limit) is not int or not 0 <= limit <= defaults[key]:
                    raise QuotaUnavailable("Configured quota limits can only lower the free provider caps.")
                configured[key] = limit
    return configured


def _units(provider, model, input_tokens, output_tokens, *, reservation):
    if any(type(tokens) is not int or not 0 <= tokens <= 2_147_483_647 for tokens in (input_tokens, output_tokens)):
        raise QuotaUnavailable("Usage must contain bounded whole token counts.")
    if reservation and not input_tokens:
        raise QuotaUnavailable("A reservation must include estimated input tokens.")
    if not input_tokens and not output_tokens:
        raise QuotaUnavailable("A response must contain measured token usage to reconcile a reservation.")
    if not isinstance(model, str):
        raise QuotaUnavailable("The model is unavailable under the free provider policy.")
    if reservation and model in (CLOUDFLARE_GENERATION_MODEL, GROQ_GENERATION_MODEL) and not output_tokens:
        raise QuotaUnavailable("A generation reservation must include a maximum output token budget.")
    if provider == QuotaAccount.Provider.CLOUDFLARE:
        if model not in CLOUDFLARE_RATES or (model == CLOUDFLARE_EMBEDDING_MODEL and output_tokens != 0):
            raise QuotaUnavailable("The model is unavailable under the free provider policy.")
        input_rate, output_rate = CLOUDFLARE_RATES[model]
        return (input_tokens * input_rate + output_tokens * output_rate + 999_999) // 1_000_000
    if provider == QuotaAccount.Provider.GROQ and model == GROQ_GENERATION_MODEL:
        return input_tokens + output_tokens
    raise QuotaUnavailable("The model is unavailable under the free provider policy.")


def _require_autocommit():
    if not transaction.get_autocommit():
        raise QuotaUnavailable("Complete the database transaction before reserving or settling provider usage.")


def _now():
    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        return cursor.fetchone()[0]


def _lock_account(provider, fingerprint):
    account, _ = QuotaAccount.objects.get_or_create(provider=provider, account_fingerprint=fingerprint)
    return QuotaAccount.objects.select_for_update().get(pk=account.pk)


def _cloudflare_denial(account, now, units, limit):
    if units > limit:
        return QuotaDenied("quota", None)
    start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + DAY
    used = account.reservations.filter(placed_at__gte=start, placed_at__lt=end).aggregate(
        total=Sum("charged_units", default=0),
    )["total"]
    return QuotaDenied("quota", end) if used + units > limit else None


def _rolling_reset(rows, now, duration, units, request_limit, token_limit):
    active = [(created, charge) for created, charge in rows if created > now - duration]
    count = len(active) + 1
    usage = sum(charge for _, charge in active) + units
    if count <= request_limit and usage <= token_limit:
        return None
    for created, charge in active:
        count -= 1
        usage -= charge
        if count <= request_limit and usage <= token_limit:
            return created + duration


def _groq_denial(account, now, units, limits):
    windows = (
        (MINUTE, limits["requests_per_minute"], limits["tokens_per_minute"]),
        (DAY, limits["requests_per_day"], limits["tokens_per_day"]),
    )
    if any(request_limit == 0 or units > token_limit for _, request_limit, token_limit in windows):
        return QuotaDenied("quota", None)
    rows = list(account.reservations.filter(placed_at__gt=now - DAY).order_by("placed_at", "pk").values_list(
        "placed_at", "charged_units",
    ))
    resets = [
        reset for duration, request_limit, token_limit in windows
        if (reset := _rolling_reset(rows, now, duration, units, request_limit, token_limit)) is not None
    ]
    return QuotaDenied("quota", max(resets)) if resets else None


def reserve(provider, account, model, input_tokens, output_tokens=0, *, limits=None) -> QuotaReservation:
    """Commit a usage reservation before the caller attempts a provider request."""
    _require_autocommit()
    provider, fingerprint = _provider_key(provider, account)
    units = _units(provider, model, input_tokens, output_tokens, reservation=True)
    configured = _validated_limits(provider, limits)
    with transaction.atomic(durable=True):
        account = _lock_account(provider, fingerprint)
        now = _now()
        effective = {key: min(limit, account.limits.get(key, limit)) for key, limit in configured.items()}
        if effective != account.limits:
            account.limits = effective
            account.save(update_fields=("limits",))
        if account.blocked_until and account.blocked_until > now:
            denial = QuotaDenied("circuit", account.blocked_until)
        elif provider == QuotaAccount.Provider.CLOUDFLARE:
            denial = _cloudflare_denial(account, now, units, effective["neurons_per_day"])
        else:
            denial = _groq_denial(account, now, units, effective)
        if denial is None:
            return QuotaReservation.objects.create(
                account=account, model_name=model, placed_at=now, reserved_input_tokens=input_tokens,
                reserved_output_tokens=output_tokens, charged_units=units,
            )
    raise denial


def reconcile(reservation, input_tokens, output_tokens=0) -> QuotaReservation:
    """Replace an estimate with measured usage. A timed-out request keeps its estimate."""
    _require_autocommit()
    with transaction.atomic(durable=True):
        account = QuotaAccount.objects.select_for_update().get(pk=reservation.account_id)
        current = account.reservations.get(pk=reservation.pk)
        units = _units(account.provider, current.model_name, input_tokens, output_tokens, reservation=False)
        if current.settled_at is not None:
            if (current.actual_input_tokens, current.actual_output_tokens) != (input_tokens, output_tokens):
                raise QuotaUnavailable("Measured usage was already recorded for this reservation.")
            return current
        current.actual_input_tokens = input_tokens
        current.actual_output_tokens = output_tokens
        current.charged_units = units
        current.settled_at = _now()
        current.save(update_fields=("actual_input_tokens", "actual_output_tokens", "charged_units", "settled_at"))
        return current


def open_circuit(provider, account, retry_after=30) -> datetime:
    """Persist a provider's Retry-After so other workers observe the same pause."""
    _require_autocommit()
    provider, fingerprint = _provider_key(provider, account)
    if retry_after is None:
        retry_after = 30
    if type(retry_after) not in (int, float) or retry_after < 0 or (type(retry_after) is float and not isfinite(retry_after)):
        raise QuotaUnavailable("Invalid provider retry interval.")
    with transaction.atomic(durable=True):
        account = _lock_account(provider, fingerprint)
        try:
            reset_at = _now() + timedelta(seconds=max(1, retry_after))
        except OverflowError:
            reset_at = datetime.max.replace(tzinfo=UTC)
        if account.blocked_until is None or account.blocked_until < reset_at:
            account.blocked_until = reset_at
            account.save(update_fields=("blocked_until",))
        return account.blocked_until
