"""pytest 公共夹具：每个测试使用独立临时 SQLite 库。"""

import io
import os
import pathlib
import tempfile

import pytest

# 模块收集阶段 app.main 会创建默认 application；让它的库也落在临时目录，
# 避免在仓库 data/ 下生成数据库。
_BOOT_DB = pathlib.Path(tempfile.gettempdir()) / "blind_test_pytest_boot.db"
os.environ.setdefault("QUALITY_DB", str(_BOOT_DB))


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("QUALITY_DB", str(tmp_path / "test_blind.db"))
    from app.main import create_app

    application = create_app()
    application.config.update(TESTING=True)
    yield application


@pytest.fixture()
def client(app):
    return app.test_client()


# ---------------------------------------------------------------------------
# 业务操作辅助
# ---------------------------------------------------------------------------


def load_sample_dataset(client):
    """载入内置样例（4 段 × 10 测次），返回 (dataset_id, state)。"""
    resp = client.post("/api/datasets/sample")
    assert resp.status_code == 201, resp.get_data(as_text=True)
    did = resp.get_json()["id"]
    state = client.get(f"/api/datasets/{did}/state").get_json()
    return did, state


def open_batch(client, segment_id, start, end):
    resp = client.post(
        "/api/batches", json={"segment_id": segment_id, "start": start, "end": end}
    )
    assert resp.status_code == 201, resp.get_data(as_text=True)
    return resp.get_json()["batch_id"]


def tagging(client, batch_id):
    return client.get(f"/api/batches/{batch_id}/tagging").get_json()


def returns_file(codes_values):
    body = "盲号,厚度偏差\n" + "".join(
        f"{code},{value}\n" for code, value in codes_values
    )
    return (io.BytesIO(body.encode("utf-8")), "returns.csv")


def submit_returns(client, batch_id, codes_values):
    return client.post(
        f"/api/batches/{batch_id}/returns",
        data={"file": returns_file(codes_values)},
        content_type="multipart/form-data",
    )


def fill_all_rounds(client, batch_id, round1_values, round2_values):
    """按贴签对照的当前有效盲号，把两轮读数都回传。"""
    t = tagging(client, batch_id)
    specimens = t["specimens"]
    r1 = [(sp["round1"]["code"], v) for sp, v in zip(specimens, round1_values)]
    r2 = [(sp["round2"]["code"], v) for sp, v in zip(specimens, round2_values)]
    assert submit_returns(client, batch_id, r1).status_code == 200
    assert submit_returns(client, batch_id, r2).status_code == 200
