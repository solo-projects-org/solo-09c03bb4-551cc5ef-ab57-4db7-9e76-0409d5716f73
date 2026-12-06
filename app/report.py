"""解盲结果 CSV 导出（UTF-8 BOM，Excel 友好）。"""

from __future__ import annotations

import csv
import io


def csv_safe_cell(value) -> str:
    """防止用户可控文本被 Excel 当作公式执行（CSV 公式注入缓解）。"""
    text = str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def unblind_csv(dataset_name: str, result: dict) -> bytes:
    """把解盲快照导出为 CSV：测次、两轮盲号与读数、差值（第二轮 − 第一轮）。"""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["铝板厚度盲测解盲结果"])
    writer.writerow(["试轧档案", csv_safe_cell(dataset_name)])
    writer.writerow(["换辊段", csv_safe_cell(result["seg_key"])])
    writer.writerow(["批次编号", result["batch_id"]])
    writer.writerow(["解盲时间", result["unblinded_at"]])
    writer.writerow([])
    writer.writerow(
        [
            "测次号",
            "第一轮盲号",
            "第一轮读数(μm)",
            "第二轮盲号",
            "第二轮读数(μm)",
            "差值(第二轮-第一轮)(μm)",
        ]
    )
    for row in result["rows"]:
        writer.writerow(
            [
                row["meas_no"],
                csv_safe_cell(row["round1_code"]),
                row["round1_value"],
                csv_safe_cell(row["round2_code"]),
                row["round2_value"],
                row["diff_micron"],
            ]
        )
    return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")
