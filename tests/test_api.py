"""开批 / 盲号 / 补发 / 解盲的业务规则测试（Flask 测试客户端全链路）。"""

import io

import pytest

from tests.conftest import (
    fill_all_rounds,
    load_sample_dataset,
    open_batch,
    submit_returns,
    tagging,
)


def test_health_page_and_sample_csv(client):
    assert client.get("/api/health").get_json()["ok"] is True
    page = client.get("/")
    assert page.status_code == 200
    assert "两轮盲测比对" in page.get_data(as_text=True)
    assert client.get("/static/js/app.js").status_code == 200
    assert client.get("/static/css/styles.css").status_code == 200
    sample = client.get("/api/sample.csv")
    assert sample.status_code == 200
    assert "换辊段号".encode("utf-8") in sample.data
    assert "attachment" in sample.headers["Content-Disposition"]


def test_upload_validates_and_lists_dataset(client):
    ok = client.post(
        "/api/datasets/upload",
        data={
            "file": (
                io.BytesIO("换辊段号,测次号,厚度偏差\nS1,1,5\nS1,2,-3\n".encode("utf-8-sig")),
                "自定义清单.csv",
            )
        },
        content_type="multipart/form-data",
    )
    assert ok.status_code == 201, ok.get_data(as_text=True)
    body = ok.get_json()
    assert body["segment_count"] == 1 and body["measurement_count"] == 2
    listing = client.get("/api/datasets").get_json()
    assert listing[0]["name"] == "自定义清单"
    assert listing[0]["batch_count"] == 0

    bad = client.post(
        "/api/datasets/upload",
        data={"file": (io.BytesIO(b"a,b,c\n1,2,3\n"), "bad.csv")},
        content_type="multipart/form-data",
    )
    assert bad.status_code == 400 and "缺少必需列" in bad.get_json()["error"]


def test_open_batch_generates_two_unique_codes_per_specimen(client):
    did, state = load_sample_dataset(client)
    seg = state["segments"][0]  # HG-01, 1..10
    bid = open_batch(client, seg["id"], 3, 5)
    detail = client.get(f"/api/batches/{bid}").get_json()
    assert detail["seg_key"] == "HG-01"
    progress = detail["progress"]
    assert progress["specimen_count"] == 3
    assert progress["can_unblind"] is False

    sheet = tagging(client, bid)
    codes = []
    for sp in sheet["specimens"]:
        assert sp["meas_no"] in (3, 4, 5)
        assert sp["round1"]["code"] != sp["round2"]["code"]
        assert sp["round1"]["value_micron"] is None
        codes += [sp["round1"]["code"], sp["round2"]["code"]]
    assert len(codes) == 6 and len(set(codes)) == 6
    # 编号格式：8 位，且不含易混的 0/1/I/O
    assert all(len(c) == 8 and not set(c) & set("01IO") for c in codes)


def test_open_batch_validation_rules(client):
    did, state = load_sample_dataset(client)
    seg = state["segments"][0]
    assert client.post(
        "/api/batches", json={"segment_id": 9999, "start": 1, "end": 2}
    ).status_code == 404
    assert client.post(
        "/api/batches", json={"segment_id": seg["id"], "start": 2, "end": 1}
    ).status_code == 400
    r = client.post("/api/batches", json={"segment_id": seg["id"], "start": 1, "end": 99})
    assert r.status_code == 400 and "实际存在的测次号" in r.get_json()["error"]
    # 同一换辊段不允许并行两个未解盲批次
    bid = open_batch(client, seg["id"], 1, 2)
    r = client.post("/api/batches", json={"segment_id": seg["id"], "start": 3, "end": 4})
    assert r.status_code == 409 and "未解盲" in r.get_json()["error"]
    # 其它段可以继续开批
    open_batch(client, state["segments"][1]["id"], 1, 2)
    assert bid


def test_returns_accept_same_value_resend_and_reject_conflict(client):
    did, state = load_sample_dataset(client)
    bid = open_batch(client, state["segments"][0]["id"], 1, 2)
    sheet = tagging(client, bid)
    codes = [(sp["round1"]["code"], "12.5") for sp in sheet["specimens"]]

    first = submit_returns(client, bid, codes)
    assert first.status_code == 200
    assert first.get_json()["accepted"] == 2

    again = submit_returns(client, bid, codes)
    assert again.status_code == 200
    assert again.get_json()["unchanged"] == 2
    assert again.get_json()["accepted"] == 0

    conflict = submit_returns(client, bid, [(codes[0][0], "13.0")])
    assert conflict.status_code == 409
    body = conflict.get_json()
    assert body["code"] == "return_rejected"
    assert "同号异值" in body["error"]
    assert body["details"][0]["kind"] == "conflict"
    # 整份退回：已收读数保持不变
    sheet2 = tagging(client, bid)
    assert sheet2["specimens"][0]["round1"]["value_micron"] == "12.5"


def test_returns_reject_unknown_and_retired_codes_whole_file(client):
    did, state = load_sample_dataset(client)
    bid = open_batch(client, state["segments"][0]["id"], 1, 2)
    other_bid = open_batch(client, state["segments"][1]["id"], 1, 2)
    other_sheet = tagging(client, other_bid)
    foreign_code = other_sheet["specimens"][0]["round1"]["code"]

    # 非本轮盲号：另一批次的号混入
    r = submit_returns(client, bid, [(foreign_code, "5")])
    assert r.status_code == 409 and "非本轮盲号" in r.get_json()["error"]

    # 有效号 + 未知号一起提交 -> 整份退回，有效号也不落库
    sheet = tagging(client, bid)
    good = (sheet["specimens"][0]["round1"]["code"], "1.5")
    r = submit_returns(client, bid, [good, ("ZZZZZZZZ", "2")])
    assert r.status_code == 409
    assert {d["kind"] for d in r.get_json()["details"]} == {"unknown"}
    assert tagging(client, bid)["specimens"][0]["round1"]["value_micron"] is None

    # 作废盲号：补发后旧号单独回传整份退回
    r = client.post(
        f"/api/batches/{bid}/reissue",
        json={"specimen_id": sheet["specimens"][0]["specimen_id"], "round_no": 1},
    )
    assert r.status_code == 200
    old_code = r.get_json()["old_code"]
    new_code = r.get_json()["new_code"]
    assert old_code != new_code
    r = submit_returns(client, bid, [(old_code, "1.5")])
    assert r.status_code == 409 and "作废盲号" in r.get_json()["error"]
    assert new_code not in r.get_json()["error"]


def test_reissue_retires_old_reading_and_keeps_other_round(client):
    did, state = load_sample_dataset(client)
    bid = open_batch(client, state["segments"][0]["id"], 1, 2)
    sheet = tagging(client, bid)
    sp = sheet["specimens"][0]
    # 先收第一轮，再补发第一轮：旧读数应退出本轮
    r = submit_returns(client, bid, [(sp["round1"]["code"], "10")])
    assert r.status_code == 200
    assert tagging(client, bid)["specimens"][0]["round1"]["value_micron"] == "10"

    reissue = client.post(
        f"/api/batches/{bid}/reissue",
        json={"specimen_id": sp["specimen_id"], "round_no": 1},
    )
    assert reissue.status_code == 200
    body = reissue.get_json()
    after = tagging(client, bid)
    sp_after = after["specimens"][0]
    assert sp_after["round1"]["code"] == body["new_code"]
    assert sp_after["round1"]["value_micron"] is None  # 旧读数退出本轮
    assert sp_after["retired"][0]["code"] == body["old_code"]
    # 另一轮保持原盲号
    assert sp_after["round2"]["code"] == sp["round2"]["code"]
    assert after["progress"]["round1_received"] == 0

    # 新一轮收满后，补发的旧号也随 new round 生效（同值重传按新号）
    assert submit_returns(client, bid, [(body["new_code"], "10")]).status_code == 200


def test_reissue_validation(client):
    did, state = load_sample_dataset(client)
    bid = open_batch(client, state["segments"][0]["id"], 1, 1)
    sheet = tagging(client, bid)
    sid = sheet["specimens"][0]["specimen_id"]
    r = client.post(f"/api/batches/{bid}/reissue", json={"specimen_id": sid, "round_no": 3})
    assert r.status_code == 400
    r = client.post(f"/api/batches/{bid}/reissue", json={"specimen_id": 99999, "round_no": 1})
    assert r.status_code == 404
    r = client.post("/api/batches/9999/reissue", json={"specimen_id": sid, "round_no": 1})
    assert r.status_code == 404


def test_unblind_requires_all_values_then_freezes_result(client):
    did, state = load_sample_dataset(client)
    bid = open_batch(client, state["segments"][0]["id"], 1, 3)
    sheet = tagging(client, bid)
    codes = [(sp["round1"]["code"], "1.25") for sp in sheet["specimens"]]

    # 只收第一轮 -> 不能解盲
    assert submit_returns(client, bid, codes).status_code == 200
    r = client.post(f"/api/batches/{bid}/unblind")
    assert r.status_code == 409 and "未收齐两轮读数" in r.get_json()["error"]
    assert client.get(f"/api/batches/{bid}/result").status_code == 409

    round2 = [(sp["round2"]["code"], v) for sp, v in zip(sheet["specimens"], ["2.25", "3.25", "4.25"])]
    assert submit_returns(client, bid, round2).status_code == 200
    assert client.get(f"/api/batches/{bid}").get_json()["progress"]["can_unblind"] is True

    r = client.post(f"/api/batches/{bid}/unblind")
    assert r.status_code == 200
    rows = r.get_json()["rows"]
    assert [row["meas_no"] for row in rows] == [1, 2, 3]
    assert [row["diff_micron"] for row in rows] == ["1.00", "2.00", "3.00"]

    # 反复查看固定不变
    again = client.get(f"/api/batches/{bid}/result").get_json()
    assert again["rows"] == rows
    # 解盲后再解盲幂等
    assert client.post(f"/api/batches/{bid}/unblind").get_json()["rows"] == rows
    # 解盲后补发 / 新读数均退回
    reissue = client.post(
        f"/api/batches/{bid}/reissue",
        json={"specimen_id": sheet["specimens"][0]["specimen_id"], "round_no": 1},
    )
    assert reissue.status_code == 409 and "已解盲" in reissue.get_json()["error"]
    r = submit_returns(client, bid, round2)
    assert r.status_code == 409 and "已解盲" in r.get_json()["error"]

    # CSV 导出内容与结果一致
    csv_resp = client.get(f"/api/batches/{bid}/result.csv")
    assert csv_resp.status_code == 200
    assert csv_resp.data[:3] == b"\xef\xbb\xbf"
    text = csv_resp.data.decode("utf-8-sig")
    assert "差值" in text and "3.00" in text
