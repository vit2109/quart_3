"""Join двух наборов данных по ключу → новый dataset."""

from __future__ import annotations

import asyncio
import io
import json
from typing import Any, Dict, List, Optional, Union

import polars as pl

from core.config import settings
from core.exceptions import NotFoundError, ValidationError
from application.use_cases.analysis.analysis_service import _to_py
from infrastructure.storage import dataset_store
from infrastructure.storage.schema_reader import read_dataframe

JOIN_HOW = {"inner", "left", "right", "full", "cross", "semi", "anti"}


class DatasetJoinService:
    """Объединение таблиц Polars join с сохранением результата."""

    async def preview(
        self,
        left_id: int,
        right_id: int,
        left_on: Union[str, List[str]],
        right_on: Union[str, List[str]],
        how: str = "inner",
        limit: int = 20,
        left_sheet: Optional[str] = None,
        right_sheet: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await asyncio.to_thread(
            self._preview_blocking,
            left_id,
            right_id,
            left_on,
            right_on,
            how,
            limit,
            left_sheet,
            right_sheet,
        )

    async def join_and_save(
        self,
        left_id: int,
        right_id: int,
        left_on: Union[str, List[str]],
        right_on: Union[str, List[str]],
        how: str = "inner",
        name: Optional[str] = None,
        left_sheet: Optional[str] = None,
        right_sheet: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await asyncio.to_thread(
            self._join_and_save_blocking,
            left_id,
            right_id,
            left_on,
            right_on,
            how,
            name,
            left_sheet,
            right_sheet,
        )

    def _load_pair(
        self, left_id: int, right_id: int, left_sheet: Optional[str] = None,
        right_sheet: Optional[str] = None,
    ) -> tuple[pl.DataFrame, pl.DataFrame, Dict[str, Any], Dict[str, Any]]:
        if left_id == right_id:
            raise ValidationError("left_id and right_id must differ")
        left_meta = dataset_store.get_dataset(left_id)
        right_meta = dataset_store.get_dataset(right_id)
        if not left_meta:
            raise NotFoundError(f"Left dataset {left_id} not found")
        if not right_meta:
            raise NotFoundError(f"Right dataset {right_id} not found")
        left_path = dataset_store.get_dataset_path(left_id)
        right_path = dataset_store.get_dataset_path(right_id)
        if not left_path or not right_path:
            raise NotFoundError("Dataset file not found")
        return (
            read_dataframe(left_path, sheet_name=left_sheet),
            read_dataframe(right_path, sheet_name=right_sheet),
            left_meta,
            right_meta,
        )

    @staticmethod
    def _normalize_keys(keys: Union[str, List[str]]) -> List[str]:
        if isinstance(keys, str):
            return [keys]
        return [k for k in keys if k]

    def _prepare_join(
        self,
        left: pl.DataFrame,
        right: pl.DataFrame,
        left_on: List[str],
        right_on: List[str],
        how: str,
    ) -> tuple[str, pl.DataFrame]:
        how = (how or "inner").lower()
        if how not in JOIN_HOW:
            raise ValidationError(f"how must be one of: {', '.join(sorted(JOIN_HOW))}")
        if how == "cross":
            right_on = []
            left_on = []
        if how != "cross" and (not left_on or not right_on):
            raise ValidationError("left_on and right_on are required")
        if len(left_on) != len(right_on):
            raise ValidationError("left_on and right_on must have the same length")
        if len(set(left_on)) != len(left_on) or len(set(right_on)) != len(right_on):
            raise ValidationError("Поля ключа не должны повторяться")

        for col in left_on:
            if col not in left.columns:
                raise ValidationError(f"Column '{col}' not in left dataset")
        for col in right_on:
            if col not in right.columns:
                raise ValidationError(f"Column '{col}' not in right dataset")

        for lcol, rcol in zip(left_on, right_on):
            if left.schema[lcol] != right.schema[rcol]:
                raise ValidationError(f"Ключи «{lcol}» и «{rcol}» имеют разные типы: {left.schema[lcol]} и {right.schema[rcol]}")

        used = set(left.columns) | set(right.columns)
        renamed = {}
        for column in right.columns:
            if column not in left.columns or column in right_on:
                continue
            new_name = f"{column}__right"
            while new_name in used:
                new_name += "_"
            used.add(new_name)
            renamed[column] = new_name
        return how, right.rename(renamed)

    @staticmethod
    def _join_estimate(left, right, left_on, right_on, how) -> Dict[str, Any]:
        if how == "cross":
            return {"expected_rows": left.height * right.height, "cardinality": "cross"}

        keys = [f"key_{i}" for i in range(len(left_on))]
        left_counts = left.select(pl.col(col).alias(key) for col, key in zip(left_on, keys)).drop_nulls().group_by(keys).len("n_left")
        right_counts = right.select(pl.col(col).alias(key) for col, key in zip(right_on, keys)).drop_nulls().group_by(keys).len("n_right")
        matched = left_counts.join(right_counts, on=keys)
        n_left = int(matched["n_left"].sum())
        n_right = int(matched["n_right"].sum())
        pairs = int((matched["n_left"].cast(pl.UInt64) * matched["n_right"].cast(pl.UInt64)).sum())
        left_dupes = left_counts.filter(pl.col("n_left") > 1).height
        right_dupes = right_counts.filter(pl.col("n_right") > 1).height
        left_many = (matched["n_left"].max() or 0) > 1
        right_many = (matched["n_right"].max() or 0) > 1
        unmatched_left = left.height - n_left
        unmatched_right = right.height - n_right
        return {
            "expected_rows": {
                "inner": pairs, "left": pairs + unmatched_left, "right": pairs + unmatched_right,
                "full": pairs + unmatched_left + unmatched_right, "semi": n_left, "anti": unmatched_left,
            }[how],
            "cardinality": f"{'N' if left_many else '1'}:{'N' if right_many else '1'}" if matched.height else None,
            "left_duplicate_keys": left_dupes,
            "right_duplicate_keys": right_dupes,
            "left_matched_rows": n_left,
            "right_matched_rows": n_right,
        }

    @staticmethod
    def _join_frame(left, right, left_on, right_on, how) -> pl.LazyFrame:
        if how == "cross":
            return left.lazy().join(right.lazy(), how=how)
        used = set(left.columns) | set(right.columns)
        suffix = "_r"
        while any(f"{col}{suffix}" in used for col in set(left.columns) & set(right.columns)):
            suffix += "_"
        return left.lazy().join(
            right.lazy(),
            left_on=left_on,
            right_on=right_on,
            how=how,
            suffix=suffix,
        )

    def _preview_blocking(
        self,
        left_id: int,
        right_id: int,
        left_on: Union[str, List[str]],
        right_on: Union[str, List[str]],
        how: str,
        limit: int,
        left_sheet: Optional[str],
        right_sheet: Optional[str],
    ) -> Dict[str, Any]:
        left, right, lmeta, rmeta = self._load_pair(left_id, right_id, left_sheet, right_sheet)
        left_keys, right_keys = self._normalize_keys(left_on), self._normalize_keys(right_on)
        how, right = self._prepare_join(left, right, left_keys, right_keys, how)
        estimate = self._join_estimate(left, right, left_keys, right_keys, how)
        joined = self._join_frame(left, right, left_keys, right_keys, how)
        limit = max(1, min(int(limit or 20), 200))
        over_limit = estimate["expected_rows"] > settings.JOIN_MAX_ROWS
        columns = joined.collect_schema().names()
        sample_rows = [] if over_limit else joined.limit(limit).collect().to_dicts()
        return {
            "left_id": left_id,
            "right_id": right_id,
            "left_name": lmeta.get("name"),
            "right_name": rmeta.get("name"),
            "how": how,
            "left_on": self._normalize_keys(left_on),
            "right_on": self._normalize_keys(right_on),
            "left_sheet": left_sheet or lmeta.get("selected_sheet"),
            "right_sheet": right_sheet or rmeta.get("selected_sheet"),
            "left_rows": left.height,
            "right_rows": right.height,
            "joined_rows": estimate["expected_rows"],
            "joined_columns": columns,
            "sample_columns": columns,
            "over_limit": over_limit,
            "row_limit": settings.JOIN_MAX_ROWS,
            **estimate,
            "sample_rows": [
                {k: _to_py(v) for k, v in row.items()} for row in sample_rows
            ],
        }

    def _join_and_save_blocking(
        self,
        left_id: int,
        right_id: int,
        left_on: Union[str, List[str]],
        right_on: Union[str, List[str]],
        how: str,
        name: Optional[str],
        left_sheet: Optional[str],
        right_sheet: Optional[str],
    ) -> Dict[str, Any]:
        left, right, lmeta, rmeta = self._load_pair(left_id, right_id, left_sheet, right_sheet)
        left_keys, right_keys = self._normalize_keys(left_on), self._normalize_keys(right_on)
        how, right = self._prepare_join(left, right, left_keys, right_keys, how)
        estimate = self._join_estimate(left, right, left_keys, right_keys, how)
        if estimate["expected_rows"] > settings.JOIN_MAX_ROWS:
            raise ValidationError(f"Ожидается {estimate['expected_rows']} строк при лимите {settings.JOIN_MAX_ROWS}. Уточните ключи или тип объединения.")
        joined = self._join_frame(left, right, left_keys, right_keys, how).collect()
        if joined.height == 0:
            raise ValidationError("Join produced zero rows")

        buf = io.BytesIO()
        joined.write_csv(buf)
        content = buf.getvalue()

        join_meta = {
            "type": "join",
            "left_id": left_id,
            "right_id": right_id,
            "left_on": self._normalize_keys(left_on),
            "right_on": self._normalize_keys(right_on),
            "how": how,
            "left_sheet": left_sheet or lmeta.get("selected_sheet"),
            "right_sheet": right_sheet or rmeta.get("selected_sheet"),
        }
        default_name = f"{lmeta.get('name', left_id)} ⋈ {rmeta.get('name', right_id)}"
        record = dataset_store.save_dataset(
            original_filename=f"join_{left_id}_{right_id}.csv",
            content=content,
            name=name or default_name,
            description=json.dumps(join_meta, ensure_ascii=False),
            content_type="text/csv",
            allow_duplicate=True,
        )
        dataset_store.patch_dataset_meta(record["id"], join_meta=join_meta)
        return {
            "dataset": record,
            "join_meta": join_meta,
            "joined_rows": joined.height,
            "joined_columns": list(joined.columns),
        }
