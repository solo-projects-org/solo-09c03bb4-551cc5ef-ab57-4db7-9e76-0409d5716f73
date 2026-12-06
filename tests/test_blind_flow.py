"""盲号跨批次不重用的持久化测试。"""


def test_codes_never_reused_across_batches_and_datasets(client):
    # 同一档案：两个换辊段各开一批
    client.post("/api/datasets/sample")
    state = client.get("/api/datasets/1/state").get_json()
    b1 = client.post(
        "/api/batches", json={"segment_id": state["segments"][0]["id"], "start": 1, "end": 3}
    ).get_json()
    b2 = client.post(
        "/api/batches", json={"segment_id": state["segments"][1]["id"], "start": 1, "end": 3}
    ).get_json()

    def codes_of(bid):
        sheet = client.get(f"/api/batches/{bid}/tagging").get_json()
        return {
            sp[round_key]["code"]
            for sp in sheet["specimens"]
            for round_key in ("round1", "round2")
            if sp[round_key]
        }

    first = codes_of(b1["batch_id"])
    second = codes_of(b2["batch_id"])
    assert len(first) == 6 and len(second) == 6
    assert first.isdisjoint(second)


def test_open_batch_failure_rolls_back_partial_rows(client):
    # 区间非法时不留下批次/试样/盲号；后续开批正常
    client.post("/api/datasets/sample")
    state = client.get("/api/datasets/1/state").get_json()
    seg = state["segments"][0]
    r = client.post("/api/batches", json={"segment_id": seg["id"], "start": 5, "end": 99})
    assert r.status_code == 400
    listing = client.get("/api/datasets/1/batches").get_json()
    assert listing == []
    r = client.post("/api/batches", json={"segment_id": seg["id"], "start": 2, "end": 6})
    assert r.status_code == 201
    assert r.get_json()["progress"]["specimen_count"] == 5


def test_unblind_keeps_values_even_if_later_rounds_arrive(client):
    """解盲后即使又回传同值（照收规则）也不改变已固定结果。"""
    client.post("/api/datasets/sample")
    state = client.get("/api/datasets/1/state").get_json()
    seg = state["segments"][0]
    bid = client.post(
        "/api/batches", json={"segment_id": seg["id"], "start": 1, "end": 1}
    ).get_json()["batch_id"]
    sheet = client.get(f"/api/batches/{bid}/tagging").get_json()
    sp = sheet["specimens"][0]
    body = f"盲号,厚度偏差\n{sp['round1']['code']},10\n{sp['round2']['code']},11\n"
    from io import BytesIO

    r1 = client.post(
        f"/api/batches/{bid}/returns",
        data={"file": (BytesIO(body.encode()), "r.csv")},
        content_type="multipart/form-data",
    )
    assert r1.status_code == 200
    r = client.post(f"/api/batches/{bid}/unblind")
    assert r.status_code == 200
    before = r.get_json()
    # 解盲后再次尝试同样的值也必须退回
    r2 = client.post(
        f"/api/batches/{bid}/returns",
        data={"file": (BytesIO(body.encode()), "r.csv")},
        content_type="multipart/form-data",
    )
    assert r2.status_code == 409
    assert client.get(f"/api/batches/{bid}/result").get_json() == before
