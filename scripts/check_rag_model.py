"""Smoke-test real local LLM weights with a small, synthetic Russian source."""

import asyncio
import json
import re
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from application.use_cases.knowledge.knowledge_service import KnowledgeService
from core.config import settings


async def main():
    sys.stdout.reconfigure(encoding="utf-8")
    settings.LLM_TIMEOUT = 120
    service = KnowledgeService()
    service._search_blocking = lambda *args: {
        "results": [{"id": "smoke-1", "text": "По договору №42 сумма оплаты составляет 15000 рублей. Срок оплаты — 10 декабря.",
                     "metadata": {"document_title": "Договор №42"}}],
        "retrieval": {"mode": "synthetic", "warnings": []},
    }
    started = time.perf_counter()
    result = await service.ask("Какая сумма и срок оплаты по договору №42?")
    normalized = re.sub(r"\s+", "", result["answer"]).casefold()
    facts_verified = all(value in normalized for value in ("15000", "10декабря", "[k1]"))
    print(json.dumps({"seconds": round(time.perf_counter() - started, 2),
                      "model": settings.TRANSFORMERS_MODEL_ID,
                      "llm_status": result["llm_status"], "answer": result["answer"],
                      "error": result.get("llm_error"), "inference": result.get("inference"),
                      "facts_verified": facts_verified},
                     ensure_ascii=False, indent=2), flush=True)
    if result["llm_status"] != "completed" or not facts_verified:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
