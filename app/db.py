"""SQLite 持久化层：档案、段测次、盲测批次、盲号、读数与解盲快照。

设计要点：
- ``codes`` 是全局盲号表，``code UNIQUE``，作废只置 ``retired_at`` 不删除，
  所以任何用过的号（含作废号）都不会再分配。
- 补发不新建试样，只是给同一 (batch, specimen, round) 位置换新号；
  旧号置 ``retired_at``，其读数因过滤 ``retired_at IS NULL`` 退出本轮。
- 每个位置同时只有一个有效号（部分唯一索引）；解盲时按有效号固化快照。
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

from .parser import ParsedCSV

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "quality.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS datasets (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    is_sample   INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS segments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id  INTEGER NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    seg_key     TEXT NOT NULL,
    sort_order  INTEGER NOT NULL,
    UNIQUE (dataset_id, seg_key)
);

CREATE TABLE IF NOT EXISTS measurements (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    segment_id  INTEGER NOT NULL REFERENCES segments(id) ON DELETE CASCADE,
    meas_no     INTEGER NOT NULL,
    deviation   TEXT NOT NULL,
    UNIQUE (segment_id, meas_no)
);

CREATE TABLE IF NOT EXISTS batches (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id   INTEGER NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    segment_id   INTEGER NOT NULL REFERENCES segments(id) ON DELETE CASCADE,
    seg_key      TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    unblinded_at TEXT
);

CREATE TABLE IF NOT EXISTS specimens (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id  INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    seg_key   TEXT NOT NULL,
    meas_no   INTEGER NOT NULL,
    UNIQUE (batch_id, meas_no)
);

CREATE TABLE IF NOT EXISTS codes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    code        TEXT NOT NULL UNIQUE,
    batch_id    INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    specimen_id INTEGER NOT NULL REFERENCES specimens(id) ON DELETE CASCADE,
    round_no    INTEGER NOT NULL CHECK (round_no IN (1, 2)),
    issued_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    retired_at  TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_active_code_per_position
    ON codes (batch_id, specimen_id, round_no) WHERE retired_at IS NULL;

CREATE TABLE IF NOT EXISTS readings (
    code_id      INTEGER PRIMARY KEY REFERENCES codes(id) ON DELETE CASCADE,
    batch_id     INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    value_micron TEXT NOT NULL,
    received_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS unblind_snapshots (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id     INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    seg_key      TEXT NOT NULL,
    meas_no      INTEGER NOT NULL,
    round1_code  TEXT NOT NULL,
    round2_code  TEXT NOT NULL,
    round1_value TEXT NOT NULL,
    round2_value TEXT NOT NULL,
    diff_micron  TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (batch_id, meas_no)
);
"""


def db_path() -> Path:
    return Path(os.environ.get("QUALITY_DB", str(DEFAULT_DB_PATH)))


def init_db() -> None:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def get_db() -> sqlite3.Connection:
    from flask import g

    if "db" not in g:
        conn = sqlite3.connect(db_path())
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def close_db(_exc: BaseException | None = None) -> None:
    from flask import g

    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


# ---------------------------------------------------------------------------
# 只读查询
# ---------------------------------------------------------------------------


def list_datasets() -> list[sqlite3.Row]:
    return list(
        get_db().execute(
            """
            SELECT d.*,
                   (SELECT COUNT(*) FROM segments s WHERE s.dataset_id = d.id) AS segment_count,
                   (SELECT COUNT(*) FROM measurements m JOIN segments s ON m.segment_id = s.id
                     WHERE s.dataset_id = d.id) AS measurement_count,
                   (SELECT COUNT(*) FROM batches b WHERE b.dataset_id = d.id) AS batch_count
            FROM datasets d
            ORDER BY d.id DESC
            """
        )
    )


def get_dataset(dataset_id: int) -> sqlite3.Row | None:
    return get_db().execute("SELECT * FROM datasets WHERE id = ?", (dataset_id,)).fetchone()


def get_segments(dataset_id: int) -> list[sqlite3.Row]:
    return list(
        get_db().execute(
            "SELECT * FROM segments WHERE dataset_id = ? ORDER BY sort_order, id",
            (dataset_id,),
        )
    )


def get_segment(segment_id: int) -> sqlite3.Row | None:
    return get_db().execute("SELECT * FROM segments WHERE id = ?", (segment_id,)).fetchone()


def get_measurements(segment_id: int) -> list[sqlite3.Row]:
    return list(
        get_db().execute(
            "SELECT meas_no, deviation FROM measurements WHERE segment_id = ? "
            "ORDER BY meas_no",
            (segment_id,),
        )
    )


def get_batch(batch_id: int) -> sqlite3.Row | None:
    return get_db().execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()


def list_batches(dataset_id: int | None = None) -> list[sqlite3.Row]:
    if dataset_id is None:
        return list(get_db().execute("SELECT * FROM batches ORDER BY id DESC"))
    return list(
        get_db().execute(
            "SELECT * FROM batches WHERE dataset_id = ? ORDER BY id DESC", (dataset_id,)
        )
    )


def get_open_batch_id(segment_id: int) -> int | None:
    row = get_db().execute(
        "SELECT id FROM batches WHERE segment_id = ? AND unblinded_at IS NULL",
        (segment_id,),
    ).fetchone()
    return row["id"] if row else None


# ---------------------------------------------------------------------------
# 写入 / 组装档案
# ---------------------------------------------------------------------------


def create_dataset(name: str, parsed: ParsedCSV, *, is_sample: bool = False) -> int:
    """把解析后的试样清单写入新档案，返回 dataset id。"""
    conn = get_db()
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO datasets (name, is_sample) VALUES (?, ?)",
                (name, 1 if is_sample else 0),
            )
            dataset_id = int(cur.lastrowid)

            order_index: dict[str, int] = {}
            seg_ids: dict[str, int] = {}
            for row in parsed.rows:
                if row.seg_key not in order_index:
                    order_index[row.seg_key] = len(order_index)
                    cur = conn.execute(
                        "INSERT INTO segments (dataset_id, seg_key, sort_order) "
                        "VALUES (?, ?, ?)",
                        (dataset_id, row.seg_key, order_index[row.seg_key]),
                    )
                    seg_ids[row.seg_key] = int(cur.lastrowid)
            conn.executemany(
                "INSERT INTO measurements (segment_id, meas_no, deviation) VALUES (?, ?, ?)",
                [
                    (
                        seg_ids[row.seg_key],
                        row.meas_no,
                        "" if row.deviation is None else format(row.deviation, "f"),
                    )
                    for row in parsed.rows
                ],
            )
        return dataset_id
    except Exception:
        raise


def build_domain(dataset_id: int):
    """返回 (segments, state)，供开批下拉与页面展示使用。"""
    segment_rows = get_segments(dataset_id)
    state_segments: list[dict[str, Any]] = []
    for seg_row in segment_rows:
        meas_rows = get_measurements(seg_row["id"])
        state_segments.append(
            {
                "id": seg_row["id"],
                "seg_key": seg_row["seg_key"],
                "sort_order": seg_row["sort_order"],
                "measurements": [
                    {"meas_no": r["meas_no"], "deviation": r["deviation"]}
                    for r in meas_rows
                ],
                "open_batch_id": get_open_batch_id(seg_row["id"]),
            }
        )
    dataset_row = get_dataset(dataset_id)
    summary = {
        "name": dataset_row["name"],
        "segment_count": len(state_segments),
        "measurement_count": sum(len(s["measurements"]) for s in state_segments),
    }
    state = {
        "dataset": {
            "id": dataset_row["id"],
            "name": dataset_row["name"],
            "is_sample": bool(dataset_row["is_sample"]),
            "created_at": dataset_row["created_at"],
        },
        "segments": state_segments,
        "summary": summary,
    }
    return segment_rows, state
