"""Запуск изолированной индексации из PyInstaller EXE."""

from __future__ import annotations

import json
import subprocess
import sys

from application.use_cases.knowledge.knowledge_service import KnowledgeService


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
    from infrastructure.knowledge import document_store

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
