from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


class PredictionHistory:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path

    def _connect(self) -> sqlite3.Connection:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS ocr_predictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                features_json TEXT NOT NULL,
                prediction TEXT NOT NULL CHECK (prediction IN ('extractable', 'needs_review')),
                probability REAL NOT NULL,
                model_version TEXT NOT NULL,
                actual_label TEXT CHECK (actual_label IS NULL OR actual_label IN ('extractable', 'needs_review')),
                labeled_at TEXT
            )
            """
        )
        return connection

    def record(
        self,
        features: dict[str, int],
        prediction: str,
        probability: float,
        model_version: str,
    ) -> int:
        with closing(self._connect()) as connection:
            with connection:
                cursor = connection.execute(
                    """
                    INSERT INTO ocr_predictions
                        (created_at, features_json, prediction, probability, model_version)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        datetime.now(timezone.utc).isoformat(),
                        json.dumps(features, sort_keys=True),
                        prediction,
                        probability,
                        model_version,
                    ),
                )
                return int(cursor.lastrowid)

    def record_label(self, prediction_id: int, actual_label: str) -> bool:
        with closing(self._connect()) as connection:
            with connection:
                cursor = connection.execute(
                    """
                    UPDATE ocr_predictions
                    SET actual_label = ?, labeled_at = ?
                    WHERE id = ?
                    """,
                    (actual_label, datetime.now(timezone.utc).isoformat(), prediction_id),
                )
                return cursor.rowcount == 1

    def recent(self, limit: int = 500) -> list[dict[str, object]]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT features_json, prediction, probability, model_version, actual_label
                FROM ocr_predictions
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            {
                "features": json.loads(row["features_json"]),
                "prediction": row["prediction"],
                "probability": row["probability"],
                "model_version": row["model_version"],
                "actual_label": row["actual_label"],
            }
            for row in rows
        ]
