"""Изолированный процесс индексации — защита основного сервера от OOM/reboot."""

from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description="Index a knowledge document by id")
    parser.add_argument("document_id", help="Document id in knowledge store")
    parser.add_argument(
        "--collection",
        default="quart_knowledge",
        help="Chroma collection name",
    )
    args = parser.parse_args()

    import core.env_bootstrap  # noqa: F401 — до torch/transformers

    from core.config import settings
    from core.memory_guard import ensure_min_free_ram
    from core.task_progress import progress_sink
    from application.use_cases.knowledge.knowledge_service import KnowledgeService

    logging.basicConfig(level=getattr(logging, settings.LOG_LEVEL, logging.INFO))
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    progress_path = os.environ.get("QUART_INDEX_PROGRESS_FILE")

    def report(info):
        with Path(progress_path).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(info, ensure_ascii=False) + "\n")

    if progress_path:
        progress_sink.set(report)

    try:
        ensure_min_free_ram(
            int(settings.KNOWLEDGE_MIN_FREE_RAM_MB or 0),
            operation="индексации документа",
        )
        svc = KnowledgeService()
        result = svc.index_document_inprocess(
            args.document_id,
            collection=args.collection,
        )
        sys.stdout.write("\n" + json.dumps(result, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return 0
    except Exception as exc:
        sys.stderr.write(str(exc))
        sys.stderr.flush()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
