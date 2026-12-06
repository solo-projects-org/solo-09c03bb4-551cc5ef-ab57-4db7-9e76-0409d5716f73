"""CSV 解析：试样清单（开批用）与实验室盲号回传。

试样清单：必须包含「换辊段号、测次号」；「厚度偏差」等其它列忽略
（取样清单只需要段号与测次号，读数由实验室按盲号回传）。

实验室回传：必须包含「盲号、厚度偏差（微米）」。盲号去空白并转大写，
厚度偏差用 Decimal 精确解析，支持 12.5 / -3 / ＋4 μm 等写法。
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import BinaryIO

SEG_FIELD = "segment"
MEAS_FIELD = "meas"
DEV_FIELD = "dev"
CODE_FIELD = "code"
VALUE_FIELD = "value"

RECORD_ALIASES: dict[str, tuple[str, ...]] = {
    SEG_FIELD: (
        "换辊段号", "换辊段", "辊段号", "段号", "换辊段编号", "段编号",
        "segment", "segmentno", "segmentid", "rollsegment", "segmentkey",
    ),
    MEAS_FIELD: (
        "测次号", "测次", "测量次号", "测量次", "测次序号", "测量序号", "测量号",
        "measurementno", "measurement", "measno", "meas", "passno", "pass",
        "sequenceno", "seq",
    ),
    DEV_FIELD: (
        "厚度偏差", "厚度偏差值", "偏差", "厚度偏差um", "厚度偏差μm",
        "厚度差", "thicknessdeviation", "deviation", "devum", "dev",
    ),
}

RETURN_ALIASES: dict[str, tuple[str, ...]] = {
    CODE_FIELD: (
        "盲号", "盲测号", "盲码", "盲号编号", "实验室盲号",
        "code", "blindcode", "blindid", "blindno",
    ),
    VALUE_FIELD: (
        "厚度偏差", "厚度偏差值", "厚度偏差微米", "偏差", "读数", "测量值", "测量偏差",
        "厚度偏差um", "厚度偏差μm", "thicknessdeviation", "deviation", "value",
        "dev", "devum", "reading",
    ),
}

FIELD_CN = {SEG_FIELD: "换辊段号", MEAS_FIELD: "测次号", DEV_FIELD: "厚度偏差"}
RETURN_FIELD_CN = {CODE_FIELD: "盲号", VALUE_FIELD: "厚度偏差（微米）"}


class CSVParseError(ValueError):
    """CSV 结构或内容不合法，message 可直接展示给用户。"""


@dataclass(frozen=True)
class ParsedRow:
    row_no: int
    seg_key: str
    meas_no: int
    deviation: Decimal | None


@dataclass(frozen=True)
class ParsedCSV:
    headers: tuple[str, ...]
    rows: tuple[ParsedRow, ...]

    def segment_keys(self) -> list[str]:
        seen: list[str] = []
        for r in self.rows:
            if r.seg_key not in seen:
                seen.append(r.seg_key)
        return seen


@dataclass(frozen=True)
class ReturnRow:
    row_no: int
    code: str
    value: Decimal


@dataclass(frozen=True)
class ParsedReturns:
    headers: tuple[str, ...]
    rows: tuple[ReturnRow, ...]


def normalize_header(text: str) -> str:
    """表头规范化：去 BOM/空白、去括号单位、小写。"""
    text = text.strip().lstrip("﻿")
    text = re.sub(r"[（(][^（）()]*[)）]", "", text)
    text = re.sub(r"[\s　]+", "", text)
    return text.lower()


def map_headers(headers: list[str], aliases: dict[str, tuple[str, ...]]) -> dict[str, int]:
    alias_to_field: dict[str, str] = {}
    for field, names in aliases.items():
        for alias in names:
            alias_to_field[normalize_header(alias)] = field
    mapping: dict[str, int] = {}
    for idx, header in enumerate(headers):
        field = alias_to_field.get(normalize_header(header))
        if field is not None and field not in mapping:
            mapping[field] = idx
    return mapping


def decode_csv_bytes(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _read_rows(data: bytes | str | BinaryIO, what: str) -> list[list[str]]:
    if hasattr(data, "read"):
        data = data.read()
    text = decode_csv_bytes(data) if isinstance(data, bytes) else data
    rows = [row for row in csv.reader(io.StringIO(text))]
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        raise CSVParseError(f"{what}内容为空，未找到表头")
    return rows


def _require_columns(headers: list[str], mapping: dict[str, int], required, labels) -> None:
    missing = [labels[f] for f in required if f not in mapping]
    if missing:
        found = "、".join(headers) if headers else "（无表头）"
        raise CSVParseError(
            f"CSV 缺少必需列：{'、'.join(missing)}。实际表头为：{found}。"
            f"请确认包含「{'、'.join(labels[f] for f in required)}」列。"
        )


def _cell(raw: list[str], mapping: dict[str, int], field: str) -> str:
    idx = mapping[field]
    return raw[idx] if idx < len(raw) else ""


def parse_meas_no(raw: str, row_no: int) -> int:
    s = raw.strip()
    if not s:
        raise CSVParseError(f"第 {row_no} 行：测次号为空")
    if re.fullmatch(r"[+-]?\d+", s):
        value = int(s)
    else:
        try:
            dec = Decimal(s)
        except InvalidOperation:
            raise CSVParseError(f"第 {row_no} 行：测次号「{raw}」不是整数")
        if not dec.is_finite() or dec != dec.to_integral_value():
            raise CSVParseError(f"第 {row_no} 行：测次号「{raw}」必须是正整数")
        value = int(dec)
    if value < 1:
        raise CSVParseError(f"第 {row_no} 行：测次号「{raw}」必须为正整数")
    return value


def parse_deviation(raw: str, row_no: int) -> Decimal:
    s = raw.strip().replace("＋", "+").replace("－", "-")
    s = re.sub(r"(?i)\s*(μm|um|微米)\s*$", "", s)
    if not s:
        raise CSVParseError(f"第 {row_no} 行：厚度偏差为空")
    try:
        dec = Decimal(s)
    except InvalidOperation:
        raise CSVParseError(f"第 {row_no} 行：厚度偏差「{raw}」不是数值")
    if not dec.is_finite():
        raise CSVParseError(f"第 {row_no} 行：厚度偏差「{raw}」不是有限数值")
    return dec


def parse_records_csv(data: bytes | str | BinaryIO) -> ParsedCSV:
    """解析试样清单 CSV（段号 + 测次号，偏差列可选且不参与盲测）。"""
    raw_rows = _read_rows(data, "试样清单")
    headers = [h.strip() for h in raw_rows[0]]
    mapping = map_headers(headers, RECORD_ALIASES)
    _require_columns(headers, mapping, (SEG_FIELD, MEAS_FIELD), FIELD_CN)

    rows: list[ParsedRow] = []
    seen: set[tuple[str, int]] = set()
    for offset, raw in enumerate(raw_rows[1:], start=2):
        seg_key = _cell(raw, mapping, SEG_FIELD).strip()
        if not seg_key:
            raise CSVParseError(f"第 {offset} 行：换辊段号为空")
        meas_no = parse_meas_no(_cell(raw, mapping, MEAS_FIELD), offset)
        deviation = None
        dev_raw = _cell(raw, mapping, DEV_FIELD) if DEV_FIELD in mapping else ""
        if dev_raw.strip():
            deviation = parse_deviation(dev_raw, offset)
        key = (seg_key, meas_no)
        if key in seen:
            raise CSVParseError(
                f"第 {offset} 行：段「{seg_key}」的测次号 {meas_no} 重复，"
                "同一段内测次号必须唯一"
            )
        seen.add(key)
        rows.append(ParsedRow(offset, seg_key, meas_no, deviation))

    if not rows:
        raise CSVParseError("试样清单只有表头，没有数据行")
    return ParsedCSV(headers=tuple(headers), rows=tuple(rows))


def parse_return_csv(data: bytes | str | BinaryIO) -> ParsedReturns:
    """解析实验室回传 CSV（盲号 + 厚度偏差）。"""
    raw_rows = _read_rows(data, "回传文件")
    headers = [h.strip() for h in raw_rows[0]]
    mapping = map_headers(headers, RETURN_ALIASES)
    _require_columns(headers, mapping, (CODE_FIELD, VALUE_FIELD), RETURN_FIELD_CN)

    from .codes import normalize_code

    rows: list[ReturnRow] = []
    for offset, raw in enumerate(raw_rows[1:], start=2):
        code_raw = _cell(raw, mapping, CODE_FIELD)
        code = normalize_code(code_raw)
        if not code:
            raise CSVParseError(f"第 {offset} 行：盲号为空")
        value = parse_deviation(_cell(raw, mapping, VALUE_FIELD), offset)
        rows.append(ReturnRow(offset, code, value))

    if not rows:
        raise CSVParseError("回传文件只有表头，没有数据行")
    return ParsedReturns(headers=tuple(headers), rows=tuple(rows))


def load_sample_bytes() -> bytes:
    path = Path(__file__).resolve().parent.parent / "sample" / "盲测试样清单样例.csv"
    return path.read_bytes()
