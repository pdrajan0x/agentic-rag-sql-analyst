import io
import json
from email.message import Message as HttpHeaders
from urllib.error import HTTPError, URLError

import pytest

from apps.assistant import providers


ACCOUNT = "a" * 32
REQUEST = providers.GenerationRequest(
    (providers.Message("system", "Return the requested JSON object."), providers.Message("user", "Count orders.")),
    {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    max_output_tokens=256,
)


def completion(content="{}", *, finish="stop", refusal=None):
    return {
        "choices": [{"finish_reason": finish, "message": {"content": content, "refusal": refusal}}],
        "usage": {"prompt_tokens": 800, "completion_tokens": 30},
    }


@pytest.mark.parametrize("provider_type", [providers.CloudflareProvider, providers.GroqProvider])
def test_chat_payload_and_usage_match_provider_contract(provider_type):
    calls = []

    def transport(url, **kwargs):
        calls.append((url, kwargs))
        return completion()

    args = (ACCOUNT, "demo-cf-token") if provider_type is providers.CloudflareProvider else ("demo-groq-token",)
    client = provider_type(*args, free_verified=True, transport=transport)
    assert client.generate(REQUEST, timeout=4) == providers.GenerationReply("{}", 800, 30)
    assert len(calls) == 1
    url, request = calls[0]
    payload = json.loads(request["body"])
    assert request["timeout"] == 4
    assert request["api_key"] == args[-1]
    assert client.generation_input_bound(REQUEST) > len(request["body"])
    assert payload["model"] == client.model
    assert payload["messages"][1]["content"] == "Count orders."
    assert payload["stream"] is False
    if client.provider == "cloudflare":
        assert url == f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/ai/v1/chat/completions"
        assert payload["max_tokens"] == 256
        assert payload["reasoning_effort"] == "low"
        assert payload["response_format"]["json_schema"] == REQUEST.schema
        assert payload["options"] == {"rejectIfBusy": True}
    else:
        assert url == "https://api.groq.com/openai/v1/chat/completions"
        assert payload["max_completion_tokens"] == 256
        assert payload["reasoning_format"] == "hidden"
        assert payload["response_format"]["json_schema"] == {
            "name": "analysis_plan", "strict": True, "schema": REQUEST.schema,
        }


@pytest.mark.parametrize("client", [
    providers.CloudflareProvider(ACCOUNT, "demo-cf-token", free_verified=False),
    providers.CloudflareProvider("bad/account", "demo-cf-token", free_verified=True),
    providers.CloudflareProvider(ACCOUNT, "", free_verified=True),
    providers.GroqProvider(None, free_verified=True),
    providers.GroqProvider("demo-groq-token", free_verified=False),
])
def test_free_verification_and_credentials_gate_before_transport(client, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Disabled provider called its transport.")

    monkeypatch.setattr(client, "_transport", forbidden)
    assert not client.available
    with pytest.raises(providers.ProviderUnavailable):
        client.generate(REQUEST, timeout=3)
    if client.provider == "cloudflare":
        with pytest.raises(providers.ProviderUnavailable):
            client.embed(("test",), timeout=3)


@pytest.mark.parametrize("payload,error_type", [
    (completion(None, finish="length"), providers.ProviderOutputError),
    (completion(None, finish="content_filter"), providers.ProviderRejected),
    (completion(None, refusal="provider details"), providers.ProviderRejected),
])
def test_malformed_or_refused_output_preserves_only_accounting(payload, error_type):
    client = providers.GroqProvider("demo-groq-token", free_verified=True, transport=lambda *args, **kwargs: payload)
    with pytest.raises(error_type) as error:
        client.generate(REQUEST, timeout=3)
    assert error.value.input_tokens == 800
    assert error.value.output_tokens == 30
    assert "provider details" not in str(error.value)


@pytest.mark.parametrize("status,payload,headers,error_type", [
    (429, {}, {"Retry-After": "12"}, providers.ProviderRateLimited),
    (400, {"error": {"code": "json_validate_failed"}}, {}, providers.ProviderOutputError),
    (400, {"error": {"code": "content_policy_violation"}}, {}, providers.ProviderRejected),
    (503, {}, {}, providers.ProviderUnavailable),
    (408, {}, {}, providers.ProviderTimeout),
    (504, {}, {}, providers.ProviderTimeout),
    (302, {}, {}, providers.ProviderUnavailable),
])
def test_http_status_classification_is_redacted(monkeypatch, status, payload, headers, error_type):
    class StubOpener:
        def open(self, request, *, timeout):
            header_message = HttpHeaders()
            for key, value in headers.items():
                header_message[key] = value
            raise HTTPError(request.full_url, status, "raw-private-detail", header_message,
                            io.BytesIO(json.dumps(payload).encode()))

    def opener(redirect_handler):
        assert isinstance(redirect_handler, providers._NoRedirects)
        return StubOpener()

    monkeypatch.setattr(providers, "build_opener", opener)
    client = providers.GroqProvider("demo-groq-token", free_verified=True)
    with pytest.raises(error_type) as error:
        client.generate(REQUEST, timeout=3)
    assert "raw-private-detail" not in str(error.value)
    if status == 429:
        assert error.value.retry_after == 12


@pytest.mark.parametrize("failure", [TimeoutError("private"), URLError(TimeoutError("private"))])
def test_cloudflare_transport_timeout_is_distinct_and_redacted(monkeypatch, failure):
    class StubOpener:
        def open(self, request, *, timeout):
            raise failure

    monkeypatch.setattr(providers, "build_opener", lambda handler: StubOpener())
    client = providers.CloudflareProvider(ACCOUNT, "test-token", free_verified=True)
    with pytest.raises(providers.ProviderTimeout) as error:
        client.generate(REQUEST, timeout=3)
    assert "private" not in str(error.value)


def test_cloudflare_embeddings_use_pinned_model_and_validate_shape():
    result = {"data": [[1.0] + [0.0] * 767], "usage": {"prompt_tokens": 4}}
    calls = []

    def transport(url, **kwargs):
        calls.append((url, kwargs))
        return {"success": True, "result": result}

    client = providers.CloudflareProvider(ACCOUNT, "demo-cf-token", free_verified=True, transport=transport)
    reply = client.embed(("city sales",), timeout=3)
    assert reply.input_tokens == 4 and len(reply.vectors[0]) == 768
    url, request = calls[0]
    assert url == f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/ai/run/@cf/baai/bge-base-en-v1.5"
    assert json.loads(request["body"]) == {"text": ["city sales"], "pooling": "mean", "options": {"rejectIfBusy": True}}
    assert client.embedding_input_bound(("city sales",)) == 18
    result["data"][0][8] = float("nan")
    with pytest.raises(providers.ProviderOutputError):
        client.embed(("city sales",), timeout=3)
    with pytest.raises(providers.ProviderRequestError):
        client.embed(("é" * 260,), timeout=3)
    assert len(calls) == 2


def test_fake_provider_emits_deterministic_plan_envelope_and_local_embedding():
    client = providers.FakeProvider()
    request = providers.GenerationRequest((providers.Message("user", '{"question":"Count completed order lines by city"}'),), REQUEST.schema)
    reply = client.generate(request, timeout=3)
    assert reply == client.generate(request, timeout=3)
    assert json.loads(reply.content) == {
        "route": "query",
        "sql": "SELECT city, COUNT(*) AS line_count FROM reporting.order_lines WHERE order_status = :status GROUP BY city ORDER BY city",
        "parameters": [{"name": "status", "kind": "text", "value": "completed"}],
        "claims": [], "narrative": None, "clarification": None,
    }
    assert len(client.embed(("order lines",), timeout=3).vectors[0]) == 768
