"""实验室回传的核对与入库。

整份退回的三种情况（任一出现即不写任何读数）：
- 作废盲号（补发前的旧号）；
- 非本轮盲号（其它批次/轮次、从未分配）；
- 同号异值（同一有效盲号本次读数与已收不同，含同一份文件内前后不一）。
同一有效盲号同值重传照收（幂等）。
"""

from __future__ import annotations

import csv
import io
import random
import sqlite3
from dataclasses import dataclass
from decimal import Decimal

from .db import get_db
from .parser import ReturnRow
from .service import BatchError, get_batch


@dataclass
class ReturnCheck:
    row_no: int
    code: str
    value: Decimal
    kind: str  # ok | conflict | retired | unknown
    message: str
    existing: str | None = None


def active_codes(batch_id: int) -> dict[str, sqlite3.Row]:
    """提交时有效的盲号：属于该批次且未作废。"""
    rows = get_db().execute(
        """
        SELECT c.*, r.value_micron, r.received_at
        FROM codes c LEFT JOIN readings r ON r.code_id = c.id
        WHERE c.batch_id = ? AND c.retired_at IS NULL
        """,
        (batch_id,),
    ).fetchall()
    return {row["code"]: row for row in rows}


def inspect_returns(batch_id: int, rows: list[ReturnRow]) -> tuple[list[ReturnCheck], dict[str, Decimal]]:
    """逐行核对（不写库），返回 (核对结果, 待写入的新读数)。"""
    batch = get_batch(batch_id)
    if batch is None:
        raise BatchError("batch_missing", "盲测批次不存在", 404)
    if batch["unblinded_at"] is not None:
        raise BatchError("unblinded", "该批次已解盲，不再接受回传", 409)

    valid = active_codes(batch_id)
    retired = {
        row["code"]
        for row in get_db().execute(
            "SELECT code FROM codes WHERE batch_id = ? AND retired_at IS NOT NULL",
            (batch_id,),
        )
    }

    checks: list[ReturnCheck] = []
    accepted: dict[str, Decimal] = {}
    in_file: dict[str, Decimal] = {}
    for row in rows:
        code_row = valid.get(row.code)
        if code_row is None:
            if row.code in retired:
                checks.append(
                    ReturnCheck(
                        row.row_no,
                        row.code,
                        row.value,
                        "retired",
                        f"第 {row.row_no} 行：盲号 {row.code} 已作废（补发换号），"
                        "本轮不再接收其读数",
                    )
                )
            else:
                checks.append(
                    ReturnCheck(
                        row.row_no,
                        row.code,
                        row.value,
                        "unknown",
                        f"第 {row.row_no} 行：盲号 {row.code} 不是本轮有效盲号",
                    )
                )
            continue

        if code_row["value_micron"] is None:
            if row.code in in_file and in_file[row.code] != row.value:
                checks.append(
                    ReturnCheck(
                        row.row_no,
                        row.code,
                        row.value,
                        "conflict",
                        f"第 {row.row_no} 行：盲号 {row.code} 在同一份文件中前后读数不同，"
                        f"本行为 {format(row.value, 'f')} μm，前文为 "
                        f"{format(in_file[row.code], 'f')} μm",
                    )
                )
                continue
            in_file.setdefault(row.code, row.value)
            checks.append(ReturnCheck(row.row_no, row.code, row.value, "ok", "首次接收"))
            accepted[row.code] = row.value
            continue

        stored = Decimal(code_row["value_micron"])
        if stored == row.value:
            checks.append(
                ReturnCheck(
                    row.row_no,
                    row.code,
                    row.value,
                    "ok",
                    "与已收读数相同，同值重传照收",
                    existing=code_row["value_micron"],
                )
            )
            continue

        checks.append(
            ReturnCheck(
                row.row_no,
                row.code,
                row.value,
                "conflict",
                f"第 {row.row_no} 行：盲号 {row.code} 已回传 "
                f"{code_row['value_micron']} μm，本次为 {format(row.value, 'f')} μm，同号异值",
                existing=code_row["value_micron"],
            )
        )
    return checks, accepted


def submit_returns(batch_id: int, rows: list[ReturnRow]) -> dict:
    """整份校验；全部通过才写库，任何问题都整份退回且不落读数。"""
    checks, accepted = inspect_returns(batch_id, rows)
    bad = [c for c in checks if c.kind != "ok"]
    if bad:
        raise BatchError(
            "return_rejected",
            "整份退回：" + _summarize(bad) + "（本次未写入任何读数）",
            status=409,
            details=[_check_dict(c) for c in bad],
        )

    conn = get_db()
    try:
        for code, value in accepted.items():
            code_row = conn.execute(
                "SELECT id FROM codes WHERE batch_id = ? AND code = ? AND retired_at IS NULL",
                (batch_id, code),
            ).fetchone()
            if code_row is None:
                raise BatchError("return_rejected", "校验后盲号状态变化，请重新上传", 409)
            conn.execute(
                "INSERT INTO readings (code_id, batch_id, value_micron) VALUES (?, ?, ?) "
                "ON CONFLICT(code_id) DO NOTHING",
                (code_row["id"], batch_id, format(value, "f")),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    return {
        "batch_id": batch_id,
        "accepted": sum(1 for c in checks if c.kind == "ok" and c.existing is None),
        "unchanged": sum(1 for c in checks if c.kind == "ok" and c.existing is not None),
        "rows": len(rows),
    }


def _summarize(bad: list[ReturnCheck]) -> str:
    labels = {"retired": "作废盲号", "unknown": "非本轮盲号", "conflict": "同号异值"}
    parts: list[str] = []
    for kind in ("retired", "unknown", "conflict"):
        codes = sorted({c.code for c in bad if c.kind == kind})
        if not codes:
            continue
        shown = "、".join(codes[:6])
        more = "" if len(codes) <= 6 else f" 等 {len(codes)} 个"
        parts.append(f"{labels[kind]} {shown}{more}")
    return "；".join(parts)


def _check_dict(c: ReturnCheck) -> dict:
    return {
        "row_no": c.row_no,
        "code": c.code,
        "value": format(c.value, "f"),
        "kind": c.kind,
        "message": c.message,
        "existing": c.existing,
    }


def build_round_csv(batch_id: int, round_no: int, *, seed: int | None = None) -> tuple[str, bytes]:
    """某一轮送实验室的 CSV：表头只有「盲号」，行序随机打乱，不含段号/测次号。"""
    if round_no not in (1, 2):
        raise BatchError("bad_round", "轮次只能是第一轮或第二轮", 400)
    batch = get_batch(batch_id)
    if batch is None:
        raise BatchError("batch_missing", "盲测批次不存在", 404)
    codes = [
        row["code"]
        for row in get_db().execute(
            "SELECT code FROM codes WHERE batch_id = ? AND round_no = ? "
            "AND retired_at IS NULL ORDER BY id",
            (batch_id, round_no),
        ).fetchall()
    ]
    if not codes:
        raise BatchError("no_codes", "本轮没有有效盲号", 409)
    rng = random.Random(seed) if seed is not None else random.SystemRandom()
    rng.shuffle(codes)

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["盲号"])
    for code in codes:
        writer.writerow([code])
    return (
        f"第{round_no}轮盲号_{batch['seg_key']}_批次{batch_id}.csv",
        buf.getvalue().encode("utf-8-sig"),
    )
