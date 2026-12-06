"""盲号与回传 CSV 的单元测试。"""

from decimal import Decimal

import pytest

from app.codes import CODE_ALPHABET, generate_code, is_valid_code_shape, normalize_code
from app.parser import CSVParseError, load_sample_bytes, parse_records_csv, parse_return_csv
from app.returns import build_round_csv


def test_codes_are_random_unique_and_normalized():
    seen = {generate_code() for _ in range(500)}
    assert len(seen) == 500
    assert all(is_valid_code_shape(c) for c in seen)
    # 不含 0/1/I/O，便于人工抄写
    assert set("".join(seen)).isdisjoint(set("01IO"))
    assert normalize_code(" abcd2345 ") == "ABCD2345"
    assert normalize_code(None) == ""


def test_parse_records_rejects_missing_columns_and_duplicates():
    with pytest.raises(CSVParseError, match="缺少必需列"):
        parse_records_csv("换辊段号,温度\nA,1\n")
    with pytest.raises(CSVParseError, match="重复"):
        parse_records_csv("换辊段号,测次号\nA,1\nA,1\n")
    with pytest.raises(CSVParseError, match="测次号"):
        parse_records_csv("换辊段号,测次号\nA,x\n")


def test_records_deviation_column_is_optional():
    parsed = parse_records_csv("segment,measurement\nS,1\nS,2\n")
    assert parsed.rows[0].deviation is None
    assert parsed.rows[1].meas_no == 2


def test_parse_return_csv_aliases_and_units():
    parsed = parse_return_csv(
        "code,deviation\nabcd2345, 12.5\nABCD2346,-3 um\n".encode("gb18030")
    )
    assert parsed.rows[0].code == "ABCD2345"
    assert parsed.rows[0].value == Decimal("12.5")
    assert parsed.rows[1].value == Decimal("-3")
    with pytest.raises(CSVParseError, match="缺少必需列"):
        parse_return_csv("盲号,温度\nA,1\n")
    with pytest.raises(CSVParseError, match="厚度偏差"):
        parse_return_csv("盲号,厚度偏差\nA,abc\n")


def test_sample_bytes_are_parseable():
    parsed = parse_records_csv(load_sample_bytes())
    assert parsed.segment_keys() == ["HG-01", "HG-02", "HG-03", "HG-04"]
    assert len(parsed.rows) == 40


def test_round_csv_shuffles_rows_and_only_contains_round_codes(app, monkeypatch):
    # build_round_csv 通过 flask 连接查库，放入 app context 中测试
    from app import db

    with app.app_context():
        parsed = parse_records_csv(load_sample_bytes())
        did = db.create_dataset("t", parsed)
        segment_id = db.get_segments(did)[0]["id"]
        from app.service import open_batch

        batch_id = open_batch(segment_id, 1, 10)

        def rows(rn):
            return [
                r["code"]
                for r in db.get_db().execute(
                    "SELECT code FROM codes WHERE batch_id=? AND round_no=? "
                    "AND retired_at IS NULL",
                    (batch_id, rn),
                ).fetchall()
            ]

        filename, payload = build_round_csv(batch_id, 1, seed=7)
        text = payload.decode("utf-8-sig").strip().splitlines()
        assert text[0] == "盲号"
        body = text[1:]
        assert sorted(body) == sorted(rows(1))
        assert len(body) == 10
        # 不含段号/测次号字样
        assert "HG-01" not in payload.decode("utf-8-sig")
        assert "#" not in payload.decode("utf-8-sig")
