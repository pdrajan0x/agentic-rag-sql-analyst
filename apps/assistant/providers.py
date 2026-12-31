"""Bounded, locally testable transports for the Phase 6 assistant."""

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from typing import Literal, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


CLOUDFLARE_GENERATION_MODEL = "@cf/openai/gpt-oss-120b"
CLOUDFLARE_EMBEDDING_MODEL = "@cf/baai/bge-base-en-v1.5"
GROQ_GENERATION_MODEL = "openai/gpt-oss-120b"
EMBEDDING_DIMENSIONS = 768
MAX_OUTPUT_TOKENS = 768
MAX_REQUEST_BYTES = 24 * 1024
MAX_GENERATION_RESPONSE_BYTES = 64 * 1024
MAX_EMBEDDING_RESPONSE_BYTES = 1024 * 1024


@dataclass(frozen=True)
class Message:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class GenerationRequest:
    messages: tuple[Message, ...]
    schema: Mapping[str, object] | None = None
    max_output_tokens: int = 512


@dataclass(frozen=True)
class GenerationReply:
    content: str
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True)
class EmbeddingReply:
    vectors: tuple[tuple[float, ...], ...]
    input_tokens: int | None = None


class ProviderError(Exception):
    message = "The model provider is unavailable."

    def __init__(self, message: str | None = None, *, input_tokens=None, output_tokens=None):
        super().__init__(message or self.message)
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class ProviderUnavailable(ProviderError):
    pass


class ProviderTimeout(ProviderUnavailable):
    message = "The model request timed out."


class ProviderRateLimited(ProviderUnavailable):
    message = "The model provider is rate limited."

    def __init__(self, retry_after: int | None = None):
        super().__init__()
        self.retry_after = retry_after


class ProviderOutputError(ProviderError):
    message = "The model provider returned an invalid result."


class ProviderRejected(ProviderError):
    message = "The model provider declined the request."


class ProviderRequestError(ProviderError):
    message = "The model request exceeds supported limits."


class Transport(Protocol):
    def __call__(
        self, url: str, *, api_key: str, body: bytes, timeout: float, max_response_bytes: int,
    ) -> Mapping[str, object]: ...


class _NoRedirects(HTTPRedirectHandler):
    # Keep authorization headers on the pinned provider origin.
    def redirect_request(self, *args, **kwargs):
        return None


def _retry_delay(header: str) -> int | None:
    if re.fullmatch(r"[0-9]{1,8}", header):
        return int(header)
    try:
        instant = parsedate_to_datetime(header)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=UTC)
        return max(0, math.ceil((instant - datetime.now(UTC)).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return None


def _provider_http_error(error: HTTPError) -> ProviderError:
    if error.code in {408, 504}:
        return ProviderTimeout()
    if error.code == 429:
        wait = _retry_delay(error.headers.get("Retry-After", "") if error.headers else "")
        if wait is None and _error_code(error) == 3036:
            now = datetime.now(UTC)
            next_window = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            wait = math.ceil((next_window - now).total_seconds())
        return ProviderRateLimited(wait)
    if error.code in {400, 422}:
        code = _error_code(error)
        if code in {"content_policy_violation", "content_filter"}:
            return ProviderRejected()
        if code in {"json_validate_failed", "json_schema_validation_failed"}:
            return ProviderOutputError()
    return ProviderUnavailable()


def _error_code(error: HTTPError) -> str | int | None:
    try:
        payload = json.loads(error.read(4096))
        if isinstance(payload, dict):
            items = payload.get("errors")
            nested = payload.get("error")
            if isinstance(items, list) and items:
                nested = items[0]
            if isinstance(nested, dict):
                value = nested.get("code")
                return value if type(value) in {str, int} else None
    except (OSError, HTTPException, UnicodeError, ValueError, RecursionError):
        pass
    return None


def _post_json(url, *, api_key, body, timeout, max_response_bytes):
    request = Request(
        url, data=body, method="POST",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with build_opener(_NoRedirects()).open(request, timeout=timeout) as response:
            raw = response.read(max_response_bytes + 1)
    except HTTPError as error:
        with error:
            raise _provider_http_error(error) from None
    except (URLError, OSError, HTTPException) as error:
        if isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError):
            raise ProviderTimeout() from None
        raise ProviderUnavailable() from None
    if len(raw) > max_response_bytes:
        raise ProviderOutputError()
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise ProviderOutputError() from None
    if not isinstance(payload, dict):
        raise ProviderOutputError()
    return payload


def _json_body(payload: Mapping[str, object]) -> bytes:
    return json.dumps(payload, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _generation_body(request: GenerationRequest, *, model: str, options: Mapping[str, object]) -> bytes:
    limit = request.max_output_tokens
    if type(limit) is not int or not 1 <= limit <= MAX_OUTPUT_TOKENS or not 1 <= len(request.messages) <= 8:
        raise ProviderRequestError()
    if any(message.role not in {"system", "user", "assistant"} or not message.content.strip() for message in request.messages):
        raise ProviderRequestError()
    try:
        body = _json_body({
            "model": model,
            "messages": [{"role": message.role, "content": message.content} for message in request.messages],
            "stream": False,
            **options,
        })
    except (TypeError, ValueError, RecursionError):
        raise ProviderRequestError() from None
    if len(body) > MAX_REQUEST_BYTES:
        raise ProviderRequestError()
    return body


def _usage(payload) -> tuple[int | None, int | None]:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None, None
    inp = usage.get("prompt_tokens")
    out = usage.get("completion_tokens")
    def token_count(value):
        return value if type(value) is int and 0 <= value < 2**31 else None

    return token_count(inp), token_count(out)


def _generation_reply(payload) -> GenerationReply:
    inp, out = _usage(payload)
    try:
        choice = payload["choices"][0]
        message = choice["message"]
        content = message.get("content")
        finish_reason = choice.get("finish_reason")
        if finish_reason == "content_filter" or message.get("refusal"):
            raise ProviderRejected(input_tokens=inp, output_tokens=out)
        if finish_reason not in {None, "stop"} or not isinstance(content, str) or not content.strip():
            raise ProviderOutputError(input_tokens=inp, output_tokens=out)
    except (AttributeError, KeyError, IndexError, TypeError):
        raise ProviderOutputError(input_tokens=inp, output_tokens=out) from None
    return GenerationReply(content=content, input_tokens=inp, output_tokens=out)


def _valid_token(token: str | None) -> bool:
    return isinstance(token, str) and bool(re.fullmatch(r"[!-~]+", token))


def _require_timeout(timeout: float) -> None:
    if not math.isfinite(timeout) or timeout <= 0:
        raise ProviderUnavailable()


def _embedding_limit(texts) -> int:
    if isinstance(texts, (str, bytes)) or not 1 <= len(texts) <= 16:
        raise ProviderRequestError()
    try:
        lengths = [len(text.encode("utf-8")) + 8 for text in texts if isinstance(text, str) and text.strip()]
    except UnicodeError:
        raise ProviderRequestError() from None
    if len(lengths) != len(texts) or max(lengths) > 512:
        raise ProviderRequestError()
    return sum(lengths)


def _embedding_reply(payload, length) -> EmbeddingReply:
    body = payload.get("result")
    if payload.get("success") is not True or not isinstance(body, dict):
        raise ProviderOutputError()
    usage, _ = _usage(body)
    if usage is None:
        usage, _ = _usage(payload)
    data = body.get("data")
    if not isinstance(data, list) or len(data) != length:
        raise ProviderOutputError(input_tokens=usage)
    vectors = []
    for row in data:
        if not isinstance(row, list) or len(row) != EMBEDDING_DIMENSIONS:
            raise ProviderOutputError(input_tokens=usage)
        if not all(type(value) in {int, float} and abs(value) <= 3.4e38 for value in row):
            raise ProviderOutputError(input_tokens=usage)
        if not any(abs(value) >= 1.18e-38 for value in row):
            raise ProviderOutputError(input_tokens=usage)
        vectors.append(tuple(map(float, row)))
    return EmbeddingReply(tuple(vectors), usage)


class _ChatProvider:
    provider: str
    model: str

    def _body(self, request):
        raise NotImplementedError

    def generation_input_bound(self, request: GenerationRequest) -> int:
        # Count the serialized body, plus provider-side template and conversation markers.
        return len(self._body(request)) + 128 + 16 * len(request.messages)

    def generate(self, request: GenerationRequest, *, timeout: float) -> GenerationReply:
        if not self.available:
            raise ProviderUnavailable()
        _require_timeout(timeout)
        return _generation_reply(self._transport(
            self._chat_url, api_key=self._api_key, body=self._body(request), timeout=timeout,
            max_response_bytes=MAX_GENERATION_RESPONSE_BYTES,
        ))


class CloudflareProvider(_ChatProvider):
    provider = "cloudflare"
    model = CLOUDFLARE_GENERATION_MODEL
    embedding_model = CLOUDFLARE_EMBEDDING_MODEL

    def __init__(self, account_id: str | None, api_token: str | None, *, free_verified: bool, transport: Transport = _post_json):
        valid_account = isinstance(account_id, str) and bool(re.fullmatch(r"[a-fA-F0-9]{32}", account_id))
        self.available = free_verified is True and valid_account and _valid_token(api_token)
        self._api_key = api_token
        self._transport = transport
        self._api_url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai"
        self._chat_url = self._api_url + "/v1/chat/completions"

    def _body(self, request):
        options = {
            "max_tokens": request.max_output_tokens,
            "reasoning_effort": "low",
            "options": {"rejectIfBusy": True},
        }
        if request.schema is not None:
            options["response_format"] = {"type": "json_schema", "json_schema": request.schema}
        return _generation_body(request, model=self.model, options=options)

    def embedding_input_bound(self, texts: Sequence[str]) -> int:
        return _embedding_limit(texts)

    def embed(self, texts: Sequence[str], *, timeout: float) -> EmbeddingReply:
        if not self.available:
            raise ProviderUnavailable()
        _require_timeout(timeout)
        _embedding_limit(texts)
        payload = self._transport(
            self._api_url + f"/run/{self.embedding_model}", api_key=self._api_key,
            body=_json_body({"text": list(texts), "pooling": "mean", "options": {"rejectIfBusy": True}}),
            timeout=timeout, max_response_bytes=MAX_EMBEDDING_RESPONSE_BYTES,
        )
        return _embedding_reply(payload, len(texts))


class GroqProvider(_ChatProvider):
    provider = "groq"
    model = GROQ_GENERATION_MODEL
    _chat_url = "https://api.groq.com/openai/v1/chat/completions"

    def __init__(self, api_key: str | None, *, free_verified: bool, transport: Transport = _post_json):
        self.available = free_verified is True and _valid_token(api_key)
        self._api_key = api_key
        self._transport = transport

    def _body(self, request):
        options = {
            "max_completion_tokens": request.max_output_tokens,
            "reasoning_effort": "low",
            "reasoning_format": "hidden",
        }
        if request.schema is not None:
            options["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "analysis_plan", "strict": True, "schema": request.schema,
            }}
        return _generation_body(request, model=self.model, options=options)


class FakeProvider:
    provider = "fake"
    model = "fake:analysis:v1"
    available = True

    def generation_input_bound(self, request: GenerationRequest) -> int:
        return len(_generation_body(request, model=self.model, options={"schema": request.schema}))

    def generate(self, request: GenerationRequest, *, timeout: float) -> GenerationReply:
        _require_timeout(timeout)
        self.generation_input_bound(request)
        question = next((message.content for message in reversed(request.messages) if message.role == "user"), "")
        try:
            parsed = json.loads(question)
            if isinstance(parsed, dict) and isinstance(parsed.get("question"), str):
                question = parsed["question"]
        except (ValueError, RecursionError):
            pass
        question = question.casefold()
        words = set(re.findall(r"\w+", question))
        plan = {"route": "query", "sql": None, "parameters": [], "claims": [], "narrative": None, "clarification": None}
        has_unhandled_filter = (
            bool(re.search(r"\b(?:20[0-9]{2}|january|february|march|april|may|june|july|august|september|october|november|december)\b", question))
            or bool(words & {"between", "only", "last", "yesterday", "today", "failed", "pending", "cancelled", "supplier", "suppliers", "purchases"})
        )
        if not has_unhandled_filter and words & {"refund", "refunds", "refunded"}:
            function = "COALESCE(SUM(amount), 0) AS refund_amount" if words & {"amount", "value", "total"} else "COUNT(*) AS refund_count"
            plan["sql"] = f"SELECT {function} FROM reporting.refund_allocations"
        elif not has_unhandled_filter and words & {"line", "lines", "item", "items", "quantity", "unit", "units"}:
            function = "COALESCE(SUM(quantity), 0) AS unit_count" if words & {"quantity", "units"} else "COUNT(*) AS line_count"
            dimension = "city" if "by city" in question else "category_slug" if "by category" in question else None
            group = f" GROUP BY {dimension} ORDER BY {dimension}" if dimension else ""
            projection = f"{dimension}, " if dimension else ""
            filters = ""
            if "completed" in words:
                filters = " WHERE order_status = :status"
                plan["parameters"] = [{"name": "status", "kind": "text", "value": "completed"}]
            plan["sql"] = f"SELECT {projection}{function} FROM reporting.order_lines{filters}{group}"
        else:
            plan["route"] = "clarification"
            plan["clarification"] = "Which measure should I use, such as order lines or successful refunds?"
        return GenerationReply(content=json.dumps(plan))

    def embedding_input_bound(self, texts: Sequence[str]) -> int:
        return _embedding_limit(texts)

    def embed(self, texts: Sequence[str], *, timeout: float) -> EmbeddingReply:
        from apps.catalog.embeddings import FakeEmbedder

        _require_timeout(timeout)
        _embedding_limit(texts)
        return EmbeddingReply(tuple(tuple(FakeEmbedder.vector(text)) for text in texts))
