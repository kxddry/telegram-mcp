import asyncio
import sys
import types
from types import SimpleNamespace

import httpx
import pytest
from telethon.errors import AuthKeyDuplicatedError

from telegram_mcp import runtime, transcription


def _clear_proxy_env(monkeypatch):
    for key in list(runtime.os.environ):
        if key.startswith("TELEGRAM_PROXY_") or key.startswith("TELEGRAM_DIRECT_CONNECT_TIMEOUT"):
            monkeypatch.delenv(key, raising=False)
    for key in (
        "HTTP_PROXY",
        "http_proxy",
        "HTTPS_PROXY",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
    ):
        monkeypatch.delenv(key, raising=False)


def _stub_python_socks(monkeypatch):
    stub = types.ModuleType("python_socks")
    monkeypatch.setitem(sys.modules, "python_socks", stub)


class _FakeFallbackClient:
    def __init__(self, session, api_id, api_hash, **kwargs):
        self.session = session
        self.api_id = api_id
        self.api_hash = api_hash
        self.kwargs = kwargs
        self._proxy = kwargs.get("proxy")
        self._connection = kwargs.get("connection")
        self.proxy_history = []
        self.connect_calls = []
        self.disconnect_calls = 0
        self.connect_outcomes = []
        self.authorized = True
        self.catch_up_calls = 0

    def set_proxy(self, proxy):
        self._proxy = proxy
        self.proxy_history.append((proxy, self._connection))

    async def connect(self):
        self.connect_calls.append((self._proxy, self._connection))
        if self.connect_outcomes:
            outcome = self.connect_outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            if callable(outcome):
                await outcome()

    async def disconnect(self):
        self.disconnect_calls += 1

    async def is_user_authorized(self):
        return self.authorized

    async def catch_up(self):
        self.catch_up_calls += 1


def test_proxy_mode_validation(monkeypatch):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setenv("TELEGRAM_PROXY_MODE", "invalid")
    with pytest.raises(runtime.ValidationError, match="Invalid TELEGRAM_PROXY_MODE"):
        runtime._get_proxy_mode("default")


def test_direct_connect_timeout_validation(monkeypatch):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setenv("TELEGRAM_DIRECT_CONNECT_TIMEOUT", "0")
    with pytest.raises(runtime.ValidationError, match="TELEGRAM_DIRECT_CONNECT_TIMEOUT"):
        runtime._get_direct_connect_timeout("default")

    monkeypatch.setenv("TELEGRAM_DIRECT_CONNECT_TIMEOUT", "abc")
    with pytest.raises(runtime.ValidationError, match="TELEGRAM_DIRECT_CONNECT_TIMEOUT"):
        runtime._get_direct_connect_timeout("default")


@pytest.mark.asyncio
async def test_fallback_mode_connects_direct_first_when_available(monkeypatch):
    _clear_proxy_env(monkeypatch)
    _stub_python_socks(monkeypatch)
    monkeypatch.setenv("TELEGRAM_PROXY_TYPE", "http")
    monkeypatch.setenv("TELEGRAM_PROXY_HOST", "127.0.0.1")
    monkeypatch.setenv("TELEGRAM_PROXY_PORT", "17891")
    monkeypatch.setenv("TELEGRAM_PROXY_MODE", "fallback")
    monkeypatch.setattr(runtime, "TelegramClient", _FakeFallbackClient)

    client = runtime._build_client(":memory:", "personal")
    assert "proxy" not in client.kwargs

    await runtime.connect_client(client, label="personal")

    assert len(client.connect_calls) == 1
    assert client.connect_calls[0][0] is None
    assert client.disconnect_calls == 0
    runtime._client_proxy_fallbacks.pop(id(client), None)


@pytest.mark.asyncio
async def test_fallback_mode_switches_to_proxy_when_direct_fails(monkeypatch):
    _clear_proxy_env(monkeypatch)
    _stub_python_socks(monkeypatch)
    monkeypatch.setenv("TELEGRAM_PROXY_TYPE", "socks5")
    monkeypatch.setenv("TELEGRAM_PROXY_HOST", "127.0.0.1")
    monkeypatch.setenv("TELEGRAM_PROXY_PORT", "17891")
    monkeypatch.setenv("TELEGRAM_PROXY_MODE", "fallback")
    monkeypatch.setenv("TELEGRAM_DIRECT_CONNECT_TIMEOUT", "0.05")
    monkeypatch.setattr(runtime, "TelegramClient", _FakeFallbackClient)

    client = runtime._build_client(":memory:", "work")
    client.connect_outcomes = [OSError("network unreachable"), None]

    await runtime.connect_client(client, label="work")

    assert len(client.connect_calls) == 2
    assert client.connect_calls[0][0] is None
    assert client.connect_calls[1][0] == {
        "proxy_type": "socks5",
        "addr": "127.0.0.1",
        "port": 17891,
        "rdns": True,
    }
    assert client.disconnect_calls == 1
    runtime._client_proxy_fallbacks.pop(id(client), None)


@pytest.mark.asyncio
async def test_fallback_mode_switches_to_proxy_on_direct_timeout(monkeypatch):
    _clear_proxy_env(monkeypatch)
    _stub_python_socks(monkeypatch)
    monkeypatch.setenv("TELEGRAM_PROXY_TYPE", "http")
    monkeypatch.setenv("TELEGRAM_PROXY_HOST", "127.0.0.1")
    monkeypatch.setenv("TELEGRAM_PROXY_PORT", "17891")
    monkeypatch.setenv("TELEGRAM_PROXY_MODE", "fallback")
    monkeypatch.setenv("TELEGRAM_DIRECT_CONNECT_TIMEOUT", "0.02")
    monkeypatch.setattr(runtime, "TelegramClient", _FakeFallbackClient)

    async def _hang():
        await asyncio.sleep(5)

    client = runtime._build_client(":memory:", "agency")
    client.connect_outcomes = [_hang, None]

    await runtime.connect_client(client, label="agency")

    assert len(client.connect_calls) == 2
    assert client.connect_calls[0][0] is None
    assert client.connect_calls[1][0]["addr"] == "127.0.0.1"
    assert client.connect_calls[1][0]["port"] == 17891
    assert client.disconnect_calls == 1
    runtime._client_proxy_fallbacks.pop(id(client), None)


@pytest.mark.asyncio
async def test_fallback_mode_uses_env_proxy_when_explicit_proxy_unset(monkeypatch):
    _clear_proxy_env(monkeypatch)
    _stub_python_socks(monkeypatch)
    monkeypatch.setenv("TELEGRAM_PROXY_MODE", "fallback")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:17891")
    monkeypatch.setattr(runtime, "TelegramClient", _FakeFallbackClient)

    client = runtime._build_client(":memory:", "default")
    client.connect_outcomes = [ConnectionError("refused"), None]

    await runtime.connect_client(client, label="default")

    assert len(client.connect_calls) == 2
    assert client.connect_calls[0][0] is None
    assert client.connect_calls[1][0] == {
        "proxy_type": "http",
        "addr": "127.0.0.1",
        "port": 17891,
        "rdns": True,
    }
    runtime._client_proxy_fallbacks.pop(id(client), None)


@pytest.mark.asyncio
async def test_fallback_mode_propagates_auth_key_duplicated(monkeypatch):
    _clear_proxy_env(monkeypatch)
    _stub_python_socks(monkeypatch)
    monkeypatch.setenv("TELEGRAM_PROXY_TYPE", "http")
    monkeypatch.setenv("TELEGRAM_PROXY_HOST", "127.0.0.1")
    monkeypatch.setenv("TELEGRAM_PROXY_PORT", "17891")
    monkeypatch.setenv("TELEGRAM_PROXY_MODE", "fallback")
    monkeypatch.setattr(runtime, "TelegramClient", _FakeFallbackClient)

    client = runtime._build_client(":memory:", "default")
    client.connect_outcomes = [AuthKeyDuplicatedError(request=None)]

    with pytest.raises(AuthKeyDuplicatedError):
        await runtime.connect_client(client, label="default")

    assert len(client.connect_calls) == 1
    runtime._client_proxy_fallbacks.pop(id(client), None)


@pytest.mark.asyncio
async def test_force_reconnect_reprobes_direct_then_falls_back(monkeypatch):
    _clear_proxy_env(monkeypatch)
    _stub_python_socks(monkeypatch)
    monkeypatch.setenv("TELEGRAM_PROXY_TYPE", "http")
    monkeypatch.setenv("TELEGRAM_PROXY_HOST", "127.0.0.1")
    monkeypatch.setenv("TELEGRAM_PROXY_PORT", "17891")
    monkeypatch.setenv("TELEGRAM_PROXY_MODE", "fallback")
    monkeypatch.setattr(runtime, "TelegramClient", _FakeFallbackClient)

    client = runtime._build_client(":memory:", "default")
    client.connect_outcomes = [OSError("direct down"), None]

    await runtime._force_reconnect(client)

    assert len(client.connect_calls) == 2
    assert client.connect_calls[0][0] is None
    assert client.connect_calls[1][0]["proxy_type"] == "http"
    assert client.catch_up_calls == 1
    runtime._client_proxy_fallbacks.pop(id(client), None)


@pytest.mark.asyncio
async def test_transcription_post_audio_direct_then_proxy_fallback(monkeypatch):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setenv("TELEGRAM_PROXY_TYPE", "http")
    monkeypatch.setenv("TELEGRAM_PROXY_HOST", "127.0.0.1")
    monkeypatch.setenv("TELEGRAM_PROXY_PORT", "17891")
    monkeypatch.setenv("TELEGRAM_PROXY_MODE", "fallback")

    seen_kwargs = []

    class _FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"text": "hello"}

    class _FakeClient:
        def __init__(self, **kwargs):
            seen_kwargs.append(kwargs)
            self._kwargs = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            if "proxy" not in self._kwargs:
                raise httpx.ConnectError("direct blocked")
            return _FakeResp()

    monkeypatch.setattr(transcription.httpx, "AsyncClient", _FakeClient)
    cfg = SimpleNamespace(
        url="https://api.openai.com/v1/audio/transcriptions",
        api_key="sk-test",
        model="gpt-4o-mini-transcribe",
        timeout=10.0,
        response_format="json",
    )

    result = await transcription._post_audio(cfg, b"ogg", "v.ogg", "audio/ogg", "json", None)

    assert result == {"text": "hello"}
    assert len(seen_kwargs) == 2
    assert seen_kwargs[0]["trust_env"] is False
    assert "proxy" not in seen_kwargs[0]
    assert seen_kwargs[1]["trust_env"] is False
    assert seen_kwargs[1]["proxy"] == "http://127.0.0.1:17891"
