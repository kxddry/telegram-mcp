import inspect
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import types

from telegram_mcp import runtime
from telegram_mcp.tools import media

_get_document_info = inspect.unwrap(media.get_document_info)


def _make_document(size: int, filename: str, mime_type: str) -> types.Document:
    return types.Document(
        id=99,
        access_hash=1,
        file_reference=b"",
        date=None,
        mime_type=mime_type,
        size=size,
        dc_id=2,
        attributes=[types.DocumentAttributeFilename(filename)],
    )


class _Client:
    def __init__(self, message):
        self.message = message
        self.download_media = AsyncMock()

    async def get_messages(self, entity, ids):
        return self.message


def test_get_document_info_is_registered_and_read_only():
    registered = {tool.name: tool for tool in runtime.mcp._tool_manager.list_tools()}
    assert "get_document_info" in registered
    assert registered["get_document_info"].annotations.readOnlyHint is True


@pytest.mark.asyncio
async def test_get_document_info_returns_metadata_and_size_without_downloading(monkeypatch):
    doc = _make_document(
        size=43_520,
        filename="contract.docx",
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    msg = SimpleNamespace(
        id=10,
        media=SimpleNamespace(document=doc),
        file=SimpleNamespace(name="contract.docx", mime_type=doc.mime_type, size=doc.size),
        noforwards=False,
    )
    client = _Client(msg)
    monkeypatch.setattr(media, "get_client", lambda account=None: client)
    monkeypatch.setattr(
        media, "resolve_entity", AsyncMock(return_value=SimpleNamespace(noforwards=False))
    )

    raw = await _get_document_info(123, 10)
    data = json.loads(raw)

    assert data["message_id"] == 10
    assert data["filename"] == "contract.docx"
    assert data["extension"] == ".docx"
    assert data["mime_type"] == doc.mime_type
    assert data["size_bytes"] == 43_520
    assert data["size_human"] == "42.5 KB"
    assert data["exceeds_download_limit"] is False
    assert data["downloadable"] is True
    assert data["restriction_reason"] is None
    client.download_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_document_info_reports_oversize_and_noforwards(monkeypatch):
    doc = _make_document(size=100, filename="big.zip", mime_type="application/zip")
    msg = SimpleNamespace(
        id=11,
        media=SimpleNamespace(document=doc),
        file=SimpleNamespace(name="big.zip", mime_type="application/zip", size=100),
        noforwards=False,
    )
    monkeypatch.setattr(media, "get_client", lambda account=None: _Client(msg))
    monkeypatch.setattr(
        media, "resolve_entity", AsyncMock(return_value=SimpleNamespace(noforwards=False))
    )
    monkeypatch.setitem(media.MAX_FILE_BYTES, "download_media", 50)

    data = json.loads(await _get_document_info(123, 11))
    assert data["exceeds_download_limit"] is True
    assert data["downloadable"] is False
    assert data["restriction_reason"] == "exceeds_download_limit"

    monkeypatch.setattr(
        media, "resolve_entity", AsyncMock(return_value=SimpleNamespace(noforwards=True))
    )
    protected = json.loads(await _get_document_info(123, 11))
    assert protected["downloadable"] is False
    assert protected["restriction_reason"] == "chat_noforwards"


@pytest.mark.asyncio
async def test_get_document_info_reports_self_destructing_and_missing_media(monkeypatch):
    ttl_msg = SimpleNamespace(
        id=12,
        media=SimpleNamespace(ttl_seconds=10),
        file=SimpleNamespace(name="secret.jpg", mime_type="image/jpeg", size=1024),
        noforwards=False,
    )
    monkeypatch.setattr(media, "get_client", lambda account=None: _Client(ttl_msg))
    monkeypatch.setattr(
        media, "resolve_entity", AsyncMock(return_value=SimpleNamespace(noforwards=False))
    )

    ttl_data = json.loads(await _get_document_info(123, 12))
    assert ttl_data["downloadable"] is False
    assert ttl_data["restriction_reason"] == "self_destructing"
    assert ttl_data["size_human"] == "1.0 KB"

    empty_msg = SimpleNamespace(id=13, media=None)
    monkeypatch.setattr(media, "get_client", lambda account=None: _Client(empty_msg))
    assert await _get_document_info(123, 13) == "No media found in the specified message."


@pytest.mark.asyncio
async def test_get_document_info_supports_rich_message_documents(monkeypatch):
    doc = _make_document(size=2048, filename="spec.pdf", mime_type="application/pdf")
    msg = SimpleNamespace(id=14, media=None, noforwards=False)
    monkeypatch.setattr(media, "get_client", lambda account=None: _Client(msg))
    monkeypatch.setattr(
        media, "resolve_entity", AsyncMock(return_value=SimpleNamespace(noforwards=False))
    )
    monkeypatch.setattr(
        media, "rich_message_media", lambda m: [{"id": 999999999999, "media": doc}]
    )

    data = json.loads(await _get_document_info(123, 14))
    assert data["message_id"] == 14
    assert len(data["rich_media"]) == 1
    assert data["rich_media"][0]["media_id"] == "999999999999"
    assert data["rich_media"][0]["filename"] == "spec.pdf"
    assert data["rich_media"][0]["size_bytes"] == 2048
    assert data["rich_media"][0]["size_human"] == "2.0 KB"
