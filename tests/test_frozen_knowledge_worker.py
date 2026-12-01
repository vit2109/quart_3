"""Запуск изолированной индексации из PyInstaller EXE."""

from __future__ import annotations

import io
import json
import subprocess
import sys

import pytest
from docx import Document

from application.use_cases.knowledge.knowledge_service import KnowledgeService
from core.config import settings
from infrastructure.knowledge import document_store


def test_frozen_executable_uses_worker_flag(monkeypatch):
    captured: dict = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=json.dumps({"chunks_indexed": 2}),
            stderr="",
        )

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(
        "application.use_cases.knowledge.knowledge_service.ensure_min_free_ram",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "application.use_cases.knowledge.knowledge_service.chroma_client.invalidate_client_cache",
        lambda: None,
    )

    result = KnowledgeService()._index_via_subprocess("doc-1", "quart_knowledge")

    assert result == {"chunks_indexed": 2}
    assert captured["command"] == [
        sys.executable,
        "--knowledge-index-worker",
        "doc-1",
        "--collection",
        "quart_knowledge",
    ]
    assert captured["kwargs"]["capture_output"] is True
    assert captured["kwargs"]["encoding"] == "utf-8"
    assert captured["kwargs"]["env"]["PYTHONIOENCODING"] == "utf-8"


def test_reindex_legacy_dataset_snapshot_uses_text_instead_of_tabular_parser(monkeypatch, tmp_path):
    path = tmp_path / "legacy_dataset.xlsx"
    path.write_text("Строка 1: Количество: 25", encoding="utf-8")
    doc = {"id": "doc-dataset", "source_type": "dataset", "extra": {"dataset_id": 4}}
    monkeypatch.setattr(document_store, "get_document", lambda _: doc)
    monkeypatch.setattr(document_store, "get_document_path", lambda _: path)
    service = KnowledgeService()
    monkeypatch.setattr(service, "_index_text", lambda **args: args)

    result = service.index_document_inprocess("doc-dataset")

    assert result["text"] == "Строка 1: Количество: 25"
    assert result["parse_meta"]["dataset_id"] == 4


@pytest.mark.asyncio
async def test_ingest_long_docx_filename_preserves_original_name(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "KNOWLEDGE_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "KNOWLEDGE_USE_SUBPROCESS", False)
    service = KnowledgeService()
    monkeypatch.setattr(service, "_index_text", lambda **args: {"text": args["text"]})
    filename = "Д" * 240 + ".DOCX"
    document = Document()
    document.add_paragraph("Проверка чтения документа")
    content = io.BytesIO()
    document.save(content)

    result = await service.ingest_upload(filename=filename, content=content.getvalue())

    saved = result["document"]
    path = document_store.get_document_path(saved["id"])
    assert saved["filename"] == filename
    assert saved["index_status"] == "completed"
    assert path is not None and path.name == f'{saved["id"]}.docx'
    assert result["text"] == "Проверка чтения документа"
