"""盲测批次核心规则（与 Flask 解耦，便于直接测试）。

需求对应：
1. 开批：质检员勾选某换辊段的一段测次，每个试样（测次）生成
   第一轮、第二轮各一个随机盲号；盲号写入全局唯一表，用过的号不再分配。
2. 贴签对照：给出 (试样, 测次, 轮次) ↔ (盲号, 读数) 的映射，仅质检员可见。
3. 回传：见 returns.py（作废/非本轮/同号异值整份退回，同值重传照收）。
4. 补发：解盲前可为某试样某一轮补发新盲号；旧号及其读数退出本轮，
   另一轮读数照旧；旧号单独回传时同样整份退回。
5. 解盲：所有试样两轮读数收齐后才可解盲；解盲时按当前有效盲号固化快照，
   之后补发与新读数均退回，解盲结果反复查看不变。
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from typing import Iterable

from . import db as _db_module
from .codes import generate_code
from .db import (
    get_batch,
    get_measurements,
    get_open_batch_id,
    get_segment,
)

MAX_CODE_ATTEMPTS = 500


class BatchError(Exception):
    """业务规则违约；message 可直接展示，status 用于 HTTP 状态码。"""

    def __init__(self, code: str, message: str, status: int = 409, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.extra = extra


def _db() -> sqlite3.Connection:
    return _db_module.get_db()


def _fmt_numbers(nums: Iterable[int]) -> str:
    nums = sorted(nums)
    if len(nums) <= 20:
        return "、".join(str(n) for n in nums)
    return "、".join(str(n) for n in nums[:10]) + f" … 共 {len(nums)} 个"


# ---------------------------------------------------------------------------
# 盲号分配
# ---------------------------------------------------------------------------


def _insert_unused_code(
    conn: sqlite3.Connection, batch_id: int, specimen_id: int, round_no: int
) -> str:
    """为指定位置插入一个从未使用过的盲号并返回它。

    作废记录也留在表中，因此“用过的号”不会再次分配；极小概率下与已有号
    （或并发写入）撞上唯一约束时，换一个号再试。
    """
    for _ in range(MAX_CODE_ATTEMPTS):
        candidate = generate_code()
        try:
            conn.execute(
                "INSERT INTO codes (code, batch_id, specimen_id, round_no) "
                "VALUES (?, ?, ?, ?)",
                (candidate, batch_id, specimen_id, round_no),
            )
            return candidate
        except sqlite3.IntegrityError:
            continue
    raise BatchError("code_exhausted", "无法生成未使用的盲号，请稍后再试", 500)


# ---------------------------------------------------------------------------
# 开批
# ---------------------------------------------------------------------------


def open_batch(segment_id: int, start_meas: int, end_meas: int) -> int:
    """勾选某换辊段（含首尾）的连续测次开一批盲测，返回批次编号。"""
    segment = get_segment(segment_id)
    if segment is None:
        raise BatchError("segment_missing", "换辊段不存在", 404)
    if start_meas < 1 or end_meas < 1:
        raise BatchError("bad_range", "测次号必须为正整数", 400)
    if start_meas > end_meas:
        raise BatchError("bad_range", "区间起点不能大于终点", 400)

    nums = [m["meas_no"] for m in get_measurements(segment_id)]
    if start_meas not in nums or end_meas not in nums:
        raise BatchError(
            "bad_range",
            f"区间首尾必须落在该段实际存在的测次号内；本段测次号为 {_fmt_numbers(nums)}",
            400,
        )
    selected = [n for n in nums if start_meas <= n <= end_meas]

    conn = _db()
    existing = get_open_batch_id(segment_id)
    if existing is not None:
        raise BatchError(
            "batch_open",
            f"该换辊段已有未解盲的批次（#{existing}），请先解盲或选择其它段",
        )

    try:
        cur = conn.execute(
            "INSERT INTO batches (dataset_id, segment_id, seg_key) VALUES (?, ?, ?)",
            (segment["dataset_id"], segment_id, segment["seg_key"]),
        )
        batch_id = int(cur.lastrowid)
        for meas_no in selected:
            cur = conn.execute(
                "INSERT INTO specimens (batch_id, seg_key, meas_no) VALUES (?, ?, ?)",
                (batch_id, segment["seg_key"], meas_no),
            )
            specimen_id = int(cur.lastrowid)
            for round_no in (1, 2):
                _insert_unused_code(conn, batch_id, specimen_id, round_no)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return batch_id


# ---------------------------------------------------------------------------
# 进度 / 贴签对照
# ---------------------------------------------------------------------------


def complete_specimen_ids(batch_id: int) -> list[int]:
    """两轮读数都已收齐（且两轮盲号均未作废）的试样。"""
    rows = _db().execute(
        """
        SELECT c.specimen_id
        FROM codes c JOIN readings r ON r.code_id = c.id
        WHERE c.batch_id = ? AND c.retired_at IS NULL
        GROUP BY c.specimen_id
        HAVING COUNT(DISTINCT c.round_no) = 2
        ORDER BY c.specimen_id
        """,
        (batch_id,),
    ).fetchall()
    return [r[0] for r in rows]


def progress(batch_id: int) -> dict:
    conn = _db()
    total = conn.execute(
        "SELECT COUNT(*) FROM specimens WHERE batch_id = ?", (batch_id,)
    ).fetchone()[0]
    per_round = {
        round_no: conn.execute(
            """
            SELECT COUNT(*) FROM codes c JOIN readings r ON r.code_id = c.id
            WHERE c.batch_id = ? AND c.round_no = ? AND c.retired_at IS NULL
            """,
            (batch_id, round_no),
        ).fetchone()[0]
        for round_no in (1, 2)
    }
    complete = complete_specimen_ids(batch_id)
    return {
        "specimen_count": total,
        "round1_received": per_round[1],
        "round2_received": per_round[2],
        "complete_specimens": len(complete),
        "can_unblind": total > 0 and len(complete) == total,
    }


def get_tagging_sheet(batch_id: int) -> dict:
    """贴签对照：试样 ↔ 两轮当前有效盲号、读数，以及补发留下的作废号。"""
    conn = _db()
    batch = get_batch(batch_id)
    if batch is None:
        raise BatchError("batch_missing", "盲测批次不存在", 404)
    specimens = conn.execute(
        "SELECT * FROM specimens WHERE batch_id = ? ORDER BY meas_no", (batch_id,)
    ).fetchall()
    code_rows = conn.execute(
        """
        SELECT c.*, r.value_micron, r.received_at
        FROM codes c LEFT JOIN readings r ON r.code_id = c.id
        WHERE c.batch_id = ?
        ORDER BY c.specimen_id, c.round_no, c.id
        """,
        (batch_id,),
    ).fetchall()
    by_specimen: dict[int, list[sqlite3.Row]] = {}
    for row in code_rows:
        by_specimen.setdefault(row["specimen_id"], []).append(row)

    specimen_items = []
    for sp in specimens:
        active: dict[int, dict] = {}
        retired: list[dict] = []
        for row in by_specimen.get(sp["id"], []):
            item = {
                "code": row["code"],
                "round_no": row["round_no"],
                "value_micron": row["value_micron"],
                "received_at": row["received_at"],
            }
            if row["retired_at"] is None:
                active[row["round_no"]] = item
            else:
                item["retired_at"] = row["retired_at"]
                retired.append(item)
        specimen_items.append(
            {
                "specimen_id": sp["id"],
                "meas_no": sp["meas_no"],
                "round1": active.get(1),
                "round2": active.get(2),
                "retired": retired,
                "complete": bool(
                    active.get(1) and active[1]["value_micron"] is not None
                    and active.get(2) and active[2]["value_micron"] is not None
                ),
            }
        )
    return {
        "batch_id": batch_id,
        "seg_key": batch["seg_key"],
        "unblinded_at": batch["unblinded_at"],
        "specimens": specimen_items,
    }


# ---------------------------------------------------------------------------
# 补发
# ---------------------------------------------------------------------------


def reissue_code(batch_id: int, specimen_id: int, round_no: int) -> dict:
    """解盲前为某试样某轮补发新盲号：旧号作废、旧读数退出本轮。"""
    batch = get_batch(batch_id)
    if batch is None:
        raise BatchError("batch_missing", "盲测批次不存在", 404)
    if batch["unblinded_at"] is not None:
        raise BatchError("unblinded", "批次已解盲，不能再补发盲号", 409)
    if round_no not in (1, 2):
        raise BatchError("bad_round", "轮次只能是第一轮或第二轮", 400)

    conn = _db()
    specimen = conn.execute(
        "SELECT * FROM specimens WHERE id = ? AND batch_id = ?", (specimen_id, batch_id)
    ).fetchone()
    if specimen is None:
        raise BatchError("specimen_missing", "该批次中没有这个试样", 404)

    old = conn.execute(
        "SELECT * FROM codes WHERE batch_id = ? AND specimen_id = ? AND round_no = ? "
        "AND retired_at IS NULL",
        (batch_id, specimen_id, round_no),
    ).fetchone()
    if old is None:
        raise BatchError("no_active_code", "该试样该轮没有有效盲号", 409)

    try:
        retired_at = conn.execute("SELECT datetime('now','localtime')").fetchone()[0]
        conn.execute("UPDATE codes SET retired_at = ? WHERE id = ?", (retired_at, old["id"]))
        # 旧号读数仍留在 readings 中，但查询一律过滤 retired_at IS NULL，
        # 因此它不再计入本轮；另一轮的盲号与读数完全不受影响。
        new_code = _insert_unused_code(conn, batch_id, specimen_id, round_no)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {
        "specimen_id": specimen_id,
        "meas_no": specimen["meas_no"],
        "round_no": round_no,
        "old_code": old["code"],
        "new_code": new_code,
        "retired_at": retired_at,
    }


# ---------------------------------------------------------------------------
# 解盲
# ---------------------------------------------------------------------------


def unblind(batch_id: int) -> dict:
    """全部试样两轮收齐后解盲；按当前有效盲号固化快照（幂等）。"""
    batch = get_batch(batch_id)
    if batch is None:
        raise BatchError("batch_missing", "盲测批次不存在", 404)
    if batch["unblinded_at"] is not None:
        return build_unblind_result(batch_id)

    complete = complete_specimen_ids(batch_id)
    total = _db().execute(
        "SELECT COUNT(*) FROM specimens WHERE batch_id = ?", (batch_id,)
    ).fetchone()[0]
    if total == 0 or len(complete) != total:
        raise BatchError(
            "incomplete",
            f"还有 {total - len(complete)} 个试样未收齐两轮读数，不能解盲",
        )

    conn = _db()
    try:
        unblinded_at = conn.execute("SELECT datetime('now','localtime')").fetchone()[0]
        for specimen in conn.execute(
            "SELECT * FROM specimens WHERE batch_id = ? ORDER BY meas_no", (batch_id,)
        ).fetchall():
            rows = {
                row["round_no"]: row
                for row in conn.execute(
                    "SELECT c.*, r.value_micron FROM codes c JOIN readings r ON r.code_id = c.id "
                    "WHERE c.batch_id = ? AND c.specimen_id = ? AND c.retired_at IS NULL",
                    (batch_id, specimen["id"]),
                ).fetchall()
            }
            if 1 not in rows or 2 not in rows:
                raise BatchError("incomplete", "读数状态在解盲时发生变化，请重试", 409)
            r1 = Decimal(rows[1]["value_micron"])
            r2 = Decimal(rows[2]["value_micron"])
            conn.execute(
                """
                INSERT INTO unblind_snapshots
                    (batch_id, seg_key, meas_no, round1_code, round2_code,
                     round1_value, round2_value, diff_micron)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id,
                    specimen["seg_key"],
                    specimen["meas_no"],
                    rows[1]["code"],
                    rows[2]["code"],
                    format(r1, "f"),
                    format(r2, "f"),
                    format(r2 - r1, "f"),
                ),
            )
        conn.execute("UPDATE batches SET unblinded_at = ? WHERE id = ?", (unblinded_at, batch_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return build_unblind_result(batch_id)


def build_unblind_result(batch_id: int) -> dict:
    batch = get_batch(batch_id)
    if batch is None:
        raise BatchError("batch_missing", "盲测批次不存在", 404)
    if batch["unblinded_at"] is None:
        raise BatchError("not_unblinded", "该批次尚未解盲", 409)
    rows = _db().execute(
        "SELECT * FROM unblind_snapshots WHERE batch_id = ? ORDER BY meas_no", (batch_id,)
    ).fetchall()
    return {
        "batch_id": batch_id,
        "dataset_id": batch["dataset_id"],
        "seg_key": batch["seg_key"],
        "unblinded_at": batch["unblinded_at"],
        "rows": [
            {
                "meas_no": r["meas_no"],
                "round1_code": r["round1_code"],
                "round2_code": r["round2_code"],
                "round1_value": r["round1_value"],
                "round2_value": r["round2_value"],
                "diff_micron": r["diff_micron"],
            }
            for r in rows
        ],
    }
