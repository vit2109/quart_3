"""Расширенные стратегии очистки пропусков и дубликатов."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, List, Optional

import polars as pl
from core.polars_utils import NUMERIC_DTYPES


class DataCleaner:
    @staticmethod
    def clean_missing_values(
        df: pl.DataFrame,
        strategy: str = "drop",
        fill_value: Optional[Any] = None,
    ) -> pl.DataFrame:
        strategy = (strategy or "drop").lower()
        if strategy == "drop":
            return df.drop_nulls()
        if strategy == "fill" and fill_value is not None:
            return df.fill_null(fill_value)
        if strategy in {"fill_zero", "zero"}:
            exprs = []
            for col in df.columns:
                if df[col].dtype in NUMERIC_DTYPES:
                    exprs.append(pl.col(col).fill_null(0).alias(col))
                else:
                    exprs.append(pl.col(col))
            return df.select(exprs) if exprs else df
        if strategy in {"fill_mean", "mean"}:
            exprs = []
            for col in df.columns:
                if df[col].dtype in NUMERIC_DTYPES:
                    mean_val = df[col].mean()
                    exprs.append(pl.col(col).fill_null(mean_val).alias(col))
                else:
                    exprs.append(pl.col(col))
            return df.select(exprs) if exprs else df
        if strategy in {"fill_median", "median"}:
            exprs = []
            for col in df.columns:
                if df[col].dtype in NUMERIC_DTYPES:
                    med = df[col].median()
                    exprs.append(pl.col(col).fill_null(med).alias(col))
                else:
                    exprs.append(pl.col(col))
            return df.select(exprs) if exprs else df
        if strategy in {"fill_unknown", "unknown"}:
            exprs = []
            for col in df.columns:
                if df[col].dtype == pl.String:
                    exprs.append(pl.col(col).fill_null("Unknown").alias(col))
                elif df[col].dtype in NUMERIC_DTYPES:
                    exprs.append(pl.col(col).fill_null(0).alias(col))
                elif df[col].dtype == pl.Boolean:
                    exprs.append(pl.col(col).fill_null(False).alias(col))
                else:
                    exprs.append(pl.col(col))
            return df.select(exprs) if exprs else df
        if strategy in {"forward_fill", "ffill"}:
            return df.fill_null(strategy="forward")
        # legacy fill with type defaults
        if strategy == "fill":
            for col in df.columns:
                if df[col].dtype == pl.String:
                    df = df.with_columns(pl.col(col).fill_null(""))
                elif df[col].dtype in [pl.Float64, pl.Int64]:
                    df = df.with_columns(pl.col(col).fill_null(0))
                elif df[col].dtype == pl.Datetime:
                    df = df.with_columns(pl.col(col).fill_null(datetime.now()))
        return df

    @staticmethod
    def remove_duplicates(df: pl.DataFrame, subset: Optional[List[str]] = None) -> pl.DataFrame:
        return df.unique(subset=subset, maintain_order=True)

    @staticmethod
    def clean_string_columns(df: pl.DataFrame) -> pl.DataFrame:
        for col in df.columns:
            if df[col].dtype == pl.String:
                df = df.with_columns(
                    pl.col(col)
                    .str.strip_chars()
                    .str.replace_all(r"\s+", " ")
                    .str.to_lowercase()
                    .alias(col)
                )
        return df

    @staticmethod
    def remove_outliers(
        df: pl.DataFrame,
        columns: List[str],
        method: str = "iqr",
        threshold: float = 1.5,
        *,
        skipped_columns: Optional[List[str]] = None,
    ) -> pl.DataFrame:
        if method == "iqr":
            for col in columns:
                valid = df[col].filter(df[col].is_finite())
                q1 = valid.quantile(0.25)
                q3 = valid.quantile(0.75)
                if q1 is None or q3 is None:
                    if skipped_columns is not None:
                        skipped_columns.append(col)
                    continue
                iqr = q3 - q1
                lower_bound = q1 - threshold * iqr
                upper_bound = q3 + threshold * iqr
                value = pl.col(col)
                df = df.filter(value.is_null() | (value.is_finite() & value.is_between(lower_bound, upper_bound)))
        return df

    @staticmethod
    def sample_cell_diffs(
        before: pl.DataFrame,
        after: pl.DataFrame,
        max_rows: int = 5,
        max_cells: int = 20,
        *,
        row_id: Optional[str] = None,
    ) -> List[dict]:
        """Сопоставить сохранённые строки по техническому ID, без ложных сдвигов."""
        changes: List[dict] = []
        cols = [c for c in before.columns if c in after.columns and c != row_id]
        if row_id:
            sampled = after.head(max_rows)
            originals = {
                row[row_id]: row for row in before.filter(
                    pl.col(row_id).is_in(sampled[row_id].implode())
                ).iter_rows(named=True)
            }
            pairs = (
                (row[row_id] + 1, originals[row[row_id]], row)
                for row in sampled.iter_rows(named=True)
                if row[row_id] in originals
            )
        else:
            pairs = (
                (i + 1, original, changed)
                for i, (original, changed) in enumerate(zip(
                    before.head(max_rows).iter_rows(named=True),
                    after.head(max_rows).iter_rows(named=True),
                ))
            )
        for row_number, original, changed in pairs:
            for col in cols:
                if len(changes) >= max_cells:
                    return changes
                b_val = original[col]
                a_val = changed[col]
                if b_val != a_val and not (b_val is None and a_val is None):
                    changes.append(
                        {
                            "row": row_number,
                            "column": col,
                            "before": b_val,
                            "after": a_val,
                        }
                    )
        return changes
