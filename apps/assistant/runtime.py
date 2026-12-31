import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from time import monotonic

from django.conf import settings
from django.db import DatabaseError
from django.db.models import F

from apps.catalog.embeddings import (
    CLOUDFLARE_MODEL, CLOUDFLARE_NAMESPACE, FAKE_NAMESPACE, EmbeddingUnavailable, FakeEmbedder,
)
from apps.catalog.models import CatalogEmbedding
from apps.catalog.sync import embedding_input

from .providers import (
    CloudflareProvider, FakeProvider, GroqProvider, ProviderError, ProviderOutputError,
    ProviderRateLimited, ProviderTimeout, ProviderUnavailable,
)
from .quota import DEFAULT_LIMITS, QuotaDenied, QuotaLimits, QuotaUnavailable, open_circuit, quota_status, reconcile, reserve

MAX_GENERATION_ATTEMPTS = 3
DEADLINE_SECONDS = 15
PROVIDER_TIMEOUT_SECONDS = 5
CLOUDFLARE_GENERATION_TIMEOUT_SECONDS = 10
ATTESTATION_DAYS = 7
ATTESTATION_MAX_BYTES = 8192
ACCOUNT_ID = re.compile(r"[a-zA-Z0-9_-]{8,128}\Z")


class BrokerUnavailable(ProviderUnavailable):
    message = "Free AI quota reached or unavailable. Try again later."

    def __init__(self, reset_at=None, *, configured=True):
        super().__init__()
        self.reset_at = reset_at
        self.configured = configured


@dataclass(frozen=True)
class VerifiedAccount:
    account: str
    limits: QuotaLimits | None = None


@dataclass(frozen=True)
class Attempt:
    provider: str
    model: str
    outcome: str
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True)
class ProviderSlot:
    client: object = field(repr=False)
    verification: VerifiedAccount | None = None


def _read_attestations():
    try:
        if settings.AI_FREE_VERIFICATION_JSON:
            payload = settings.AI_FREE_VERIFICATION_JSON.encode()
        elif settings.AI_FREE_VERIFICATION_FILE:
            with Path(settings.AI_FREE_VERIFICATION_FILE).open("rb") as evidence:
                payload = evidence.read(ATTESTATION_MAX_BYTES + 1)
        else:
            return {}
        if len(payload) > ATTESTATION_MAX_BYTES:
            return {}
        attestations = json.loads(payload)
        return attestations if isinstance(attestations, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def verified_account(record, *, provider, account, credential, today=None):
    if not isinstance(record, dict) or not ACCOUNT_ID.fullmatch(account) or not credential:
        return None
    plan = "workers-free" if provider == "cloudflare" else "free"
    if record.get("plan") != plan or record.get("account") != account:
        return None
    configured_digest = record.get("credential_sha256")
    if not isinstance(configured_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", configured_digest):
        return None
    if not compare_digest(configured_digest, sha256(credential.encode()).hexdigest()):
        return None
    try:
        verified_on = date.fromisoformat(record["verified_on"])
        today = today or datetime.now(UTC).date()
        if not 0 <= (today - verified_on).days < ATTESTATION_DAYS:
            return None
        overrides = record.get("limits")
        valid_fields = DEFAULT_LIMITS[provider]
        if overrides is not None and (
            not isinstance(overrides, dict) or not overrides.keys() <= valid_fields.keys()
            or any(type(value) is not int or not 0 <= value <= valid_fields[key] for key, value in overrides.items())
        ):
            return None
        return VerifiedAccount(account, QuotaLimits(**overrides) if overrides else None)
    except (KeyError, TypeError, ValueError):
        return None


def _live_slots():
    attestations = _read_attestations()
    cloudflare = verified_account(
        attestations.get("cloudflare"), provider="cloudflare", account=settings.CLOUDFLARE_ACCOUNT_ID,
        credential=settings.CLOUDFLARE_API_TOKEN,
    )
    groq = verified_account(
        attestations.get("groq"), provider="groq", account=settings.GROQ_ORGANIZATION_ID,
        credential=settings.GROQ_API_KEY,
    )
    return (
        ProviderSlot(CloudflareProvider(
            settings.CLOUDFLARE_ACCOUNT_ID, settings.CLOUDFLARE_API_TOKEN, free_verified=cloudflare is not None,
        ), cloudflare),
        ProviderSlot(GroqProvider(settings.GROQ_API_KEY, free_verified=groq is not None), groq),
    )


def live_quota_overview():
    if not settings.AI_ENABLED:
        return ()
    providers = []
    for slot in _live_slots():
        verified = bool(slot.client.available and slot.verification)
        estimate = None
        if verified:
            try:
                estimate = quota_status(slot.client.provider, slot.verification.account, limits=slot.verification.limits)
            except (DatabaseError, QuotaUnavailable):
                pass
        providers.append((slot.client.provider, verified, estimate))
    return tuple(providers)


class Broker:
    def __init__(self, slots, *, deadline_seconds=DEADLINE_SECONDS, deadline=None):
        self.slots = slots
        self.deadline = monotonic() + deadline_seconds
        if deadline is not None:
            self.deadline = min(self.deadline, deadline)
        self.attempts: list[Attempt] = []
        self.generation_calls = 0
        self.groq_attempted = False
        self.embedding_attempted = False
        self.blocked = set()
        self.resets = []

    @property
    def has_live_generation(self):
        return any(slot.client.available and slot.verification is not None for slot in self.slots)

    def _timeout(self, limit=PROVIDER_TIMEOUT_SECONDS):
        return min(limit, self.deadline - monotonic())

    def _reservation(self, slot, model, input_tokens, output_tokens=0):
        return reserve(
            slot.client.provider, slot.verification.account, model, input_tokens,
            output_tokens, limits=slot.verification.limits,
        )

    @staticmethod
    def _reconcile(reservation, result, *, embedding=False):
        if reservation is None:
            return
        input_tokens = result.input_tokens
        output_tokens = 0 if embedding else result.output_tokens
        if type(input_tokens) is int and type(output_tokens) is int and min(input_tokens, output_tokens) >= 0:
            try:
                reconcile(reservation, input_tokens, output_tokens)
            except (DatabaseError, QuotaUnavailable):
                # The conservative reservation was committed before the request.
                return

    def _pause(self, slot, delay):
        self.blocked.add(slot.client.provider)
        if slot.verification:
            try:
                self.resets.append(open_circuit(slot.client.provider, slot.verification.account, delay))
            except (DatabaseError, QuotaUnavailable):
                return

    def generate(self, request):
        for slot in self.slots:
            client = slot.client
            provider, model = client.provider, client.model
            if self._timeout() <= 0 or self.generation_calls >= MAX_GENERATION_ATTEMPTS:
                break
            if provider in self.blocked or (provider == "groq" and self.groq_attempted):
                continue
            if not client.available or (provider != "fake" and slot.verification is None):
                self.blocked.add(provider)
                self.attempts.append(Attempt(provider, model, "unavailable"))
                continue
            reservation = None
            if provider != "fake":
                try:
                    reservation = self._reservation(slot, model, client.generation_input_bound(request), request.max_output_tokens)
                except QuotaDenied as denied:
                    self.blocked.add(provider)
                    if denied.reset_at is not None:
                        self.resets.append(denied.reset_at)
                    self.attempts.append(Attempt(provider, model, denied.reason))
                    continue
                except (DatabaseError, QuotaUnavailable):
                    self.attempts.append(Attempt(provider, model, "quota unavailable"))
                    raise BrokerUnavailable() from None
            timeout = self._timeout(
                CLOUDFLARE_GENERATION_TIMEOUT_SECONDS if provider == "cloudflare" else PROVIDER_TIMEOUT_SECONDS
            )
            if timeout <= 0:
                break
            self.generation_calls += 1
            if provider == "groq":
                self.groq_attempted = True
            try:
                response = client.generate(request, timeout=timeout)
            except ProviderRateLimited as error:
                self._pause(slot, error.retry_after if error.retry_after is not None else 60)
                self.attempts.append(Attempt(provider, model, "rate limited"))
            except ProviderUnavailable as error:
                self._pause(slot, 30)
                outcome = "timed out" if isinstance(error, ProviderTimeout) else "unavailable"
                self.attempts.append(Attempt(provider, model, outcome))
            except ProviderError as error:
                self._reconcile(reservation, error)
                outcome = "invalid response" if isinstance(error, ProviderOutputError) else "rejected"
                self.attempts.append(Attempt(provider, model, outcome, error.input_tokens, error.output_tokens))
                raise
            else:
                self._reconcile(reservation, response)
                self.attempts.append(Attempt(provider, model, "completed", response.input_tokens, response.output_tokens))
                return response
        configured = any(
            slot.client.available and (slot.client.provider == "fake" or slot.verification is not None)
            for slot in self.slots
        )
        raise BrokerUnavailable(min(self.resets, default=None), configured=configured)

    def embed_question(self, text):
        return self._embed_question(
            text, fake_namespace=FAKE_NAMESPACE, has_live_vectors=lambda: CatalogEmbedding.objects.filter(
                namespace=CLOUDFLARE_NAMESPACE, fingerprint=F("entry__fingerprint"),
            ).exists(),
        )

    def embed_policy_question(self, text, **scope):
        from apps.knowledge.ingestion import POLICY_FAKE_NAMESPACE
        from apps.knowledge.retrieval import has_current_embeddings

        return self._embed_question(
            text, fake_namespace=POLICY_FAKE_NAMESPACE,
            has_live_vectors=lambda: has_current_embeddings(namespace=CLOUDFLARE_NAMESPACE, **scope),
        )

    def _embed_question(self, text, *, fake_namespace, has_live_vectors):
        if self.embedding_attempted or self._timeout() <= 0:
            return None
        self.embedding_attempted = True
        for slot in self.slots:
            client = slot.client
            if client.provider == "fake":
                return fake_namespace, FakeEmbedder.vector(embedding_input(text))
            if client.provider != "cloudflare" or not client.available or slot.verification is None:
                continue
            try:
                if not has_live_vectors():
                    return None
                texts = [embedding_input(text)]
                reservation = self._reservation(slot, CLOUDFLARE_MODEL, client.embedding_input_bound(texts))
            except (QuotaUnavailable, DatabaseError, ProviderError):
                self.attempts.append(Attempt(client.provider, CLOUDFLARE_MODEL, "embedding unavailable"))
                return None
            try:
                timeout = self._timeout()
                if timeout <= 0:
                    return None
                response = client.embed(texts, timeout=timeout)
            except ProviderRateLimited as error:
                self._pause(slot, error.retry_after if error.retry_after is not None else 60)
                self.attempts.append(Attempt(client.provider, CLOUDFLARE_MODEL, "rate limited"))
            except ProviderError as error:
                self._reconcile(reservation, error, embedding=True)
                self.attempts.append(Attempt(client.provider, CLOUDFLARE_MODEL, "embedding unavailable"))
            else:
                self._reconcile(reservation, response, embedding=True)
                self.attempts.append(Attempt(client.provider, CLOUDFLARE_MODEL, "completed", response.input_tokens, 0))
                return CLOUDFLARE_NAMESPACE, response.vectors[0]
        return None


def start_broker(*, synthetic, deadline=None):
    if settings.AI_ENABLED:
        return Broker(_live_slots(), deadline=deadline)
    if settings.AI_FAKE_ENABLED and synthetic:
        return Broker((ProviderSlot(FakeProvider()),), deadline=deadline)
    return Broker((), deadline=deadline)


class CloudflareCatalogEmbedder:
    namespace = CLOUDFLARE_NAMESPACE

    def __init__(self, slot):
        if not slot.client.available or slot.verification is None:
            raise EmbeddingUnavailable("Verified free Cloudflare credentials are required for live indexing.")
        self.slot = slot
        self._pending = None

    def input_bound(self, texts):
        return self.slot.client.embedding_input_bound(texts)

    def reserve_budget(self, model, input_tokens):
        if model != CLOUDFLARE_MODEL:
            return False
        verification = self.slot.verification
        try:
            self._pending = reserve("cloudflare", verification.account, model, input_tokens, limits=verification.limits)
        except (DatabaseError, QuotaUnavailable):
            return False
        return True

    def embed_batch(self, texts):
        reservation = self._pending
        self._pending = None
        if reservation is None:
            raise EmbeddingUnavailable("The catalog batch has no free-budget reservation.")
        try:
            result = self.slot.client.embed(texts, timeout=PROVIDER_TIMEOUT_SECONDS)
        except ProviderRateLimited as error:
            try:
                open_circuit("cloudflare", self.slot.verification.account, error.retry_after)
            except (DatabaseError, QuotaUnavailable):
                pass
            raise EmbeddingUnavailable("Cloudflare embedding is temporarily rate limited.") from None
        except ProviderError as error:
            Broker._reconcile(reservation, error, embedding=True)
            raise EmbeddingUnavailable("Cloudflare embedding is unavailable.") from None
        Broker._reconcile(reservation, result, embedding=True)
        return result.vectors


def cloudflare_catalog_embedder():
    if not settings.AI_ENABLED:
        raise EmbeddingUnavailable("Live Cloudflare embedding is disabled.")
    cloudflare, _groq = _live_slots()
    return CloudflareCatalogEmbedder(cloudflare)
