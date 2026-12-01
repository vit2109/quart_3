"""Smoke-test local LLM weights on synthetic document and table questions."""

import asyncio
import json
import re
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from application.use_cases.knowledge.knowledge_service import KnowledgeService
from core.config import settings
from infrastructure.knowledge.document_store import save_document


async def main():
    sys.stdout.reconfigure(encoding="utf-8")
    settings.LLM_TIMEOUT = 120
    service = KnowledgeService()
    service._search_blocking = lambda *args, **kwargs: {
        "results": [{"id": "smoke-1", "text": "По договору №42 сумма оплаты составляет 15000 рублей. Срок оплаты — 10 декабря.",
                     "metadata": {"document_title": "Договор №42"}}],
        "retrieval": {"mode": "synthetic", "warnings": []},
    }
    started = time.perf_counter()
    with TemporaryDirectory(prefix="quart-knowledge-smoke-") as directory:
        settings.KNOWLEDGE_DIR = directory
        result = await service.ask("Какая сумма и срок оплаты по договору №42?")
        source = save_document(
            original_filename="Звонки.csv", title="Журнал звонков", source_type="tabular",
            content="Дата,ID звонка\n2026-10-01,1\n2026-10-31,2\n2026-11-01,3\n".encode(),
            extra_meta={"columns": ["Дата", "ID звонка"]},
        )
        table = await service.ask(
            "Сколько было звонков в октябре 2026 года?", document_id=source["id"], allow_tables=True
        )
    normalized = re.sub(r"\s+", "", result["answer"]).casefold()
    facts_verified = all(value in normalized for value in ("15000", "10декабря", "[k1]"))
    calculated = table.get("table_result") or {}
    table_verified = (calculated.get("filtered_rows") == 2
                      and list(calculated["rows"][0].values()) == [2])
    print(json.dumps({"seconds": round(time.perf_counter() - started, 2),
                      "model": settings.TRANSFORMERS_MODEL_ID,
                      "llm_status": result["llm_status"], "answer": result["answer"],
                      "error": result.get("llm_error"), "inference": result.get("inference"),
                      "facts_verified": facts_verified, "table_status": table["llm_status"],
                      "table_answer": table["answer"], "table_plan": calculated.get("plan"),
                      "table_verified": table_verified, "table_warnings": table.get("pipeline", {}).get("warnings")},
                     ensure_ascii=False, indent=2), flush=True)
    if result["llm_status"] != "completed" or not facts_verified or not table_verified:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
