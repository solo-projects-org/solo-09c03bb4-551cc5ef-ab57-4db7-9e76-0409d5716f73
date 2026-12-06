"""盲测比对主流程的 Flask 页面与 JSON/下载接口。

四步：① 上传试样清单 → ② 勾选换辊段测次开盲测批 → ③ 贴签对照与两轮送检、
回传、补发、解盲 → ④ 反复查看固定解盲结果。
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from flask import Flask, Response, jsonify, render_template, request

from . import db, report, returns, service
from .parser import CSVParseError, load_sample_bytes, parse_records_csv, parse_return_csv


def create_app(config: dict | None = None) -> Flask:
    app = Flask(
        __name__,
        template_folder=str(Path(__file__).resolve().parent.parent / "templates"),
        static_folder=str(Path(__file__).resolve().parent.parent / "static"),
    )
    app.config.update(JSON_AS_ASCII=False)
    if config:
        app.config.update(config)

    db.init_db()
    app.teardown_appcontext(db.close_db)

    # ---------------------------------------------------------------- 页面

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/health")
    def health():
        return jsonify({"ok": True, "service": "aluminum-thickness-blind-test"})

    # ---------------------------------------------------------------- 档案

    @app.get("/api/datasets")
    def api_list_datasets():
        return jsonify(
            [
                {
                    "id": row["id"],
                    "name": row["name"],
                    "is_sample": bool(row["is_sample"]),
                    "created_at": row["created_at"],
                    "segment_count": row["segment_count"],
                    "measurement_count": row["measurement_count"],
                    "batch_count": row["batch_count"],
                }
                for row in db.list_datasets()
            ]
        )

    @app.post("/api/datasets/upload")
    def api_upload():
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            return jsonify({"error": "请选择要上传的 CSV 文件"}), 400
        data = upload.read()
        if not data.strip():
            return jsonify({"error": "上传文件为空"}), 400
        try:
            parsed = parse_records_csv(data)
        except CSVParseError as exc:
            return jsonify({"error": str(exc)}), 400
        name = upload.filename
        if name.lower().endswith(".csv"):
            name = name[:-4]
        dataset_id = db.create_dataset(name, parsed, is_sample=False)
        _, state = db.build_domain(dataset_id)
        return jsonify({"id": dataset_id, **state["summary"]}), 201

    @app.post("/api/datasets/sample")
    def api_load_sample():
        try:
            parsed = parse_records_csv(load_sample_bytes())
        except CSVParseError as exc:  # 内置样例损坏属于部署问题
            return jsonify({"error": f"内置样例解析失败：{exc}"}), 500
        dataset_id = db.create_dataset("内置样例·盲测试样清单", parsed, is_sample=True)
        _, state = db.build_domain(dataset_id)
        return jsonify({"id": dataset_id, **state["summary"]}), 201

    @app.get("/api/sample.csv")
    def api_sample_csv():
        sample_bytes = load_sample_bytes()
        filename = "盲测试样清单样例.csv"
        return Response(
            sample_bytes,
            mimetype="text/csv",
            headers={
                "Content-Disposition": (
                    f"attachment; filename=sample.csv; filename*=UTF-8''{quote(filename)}"
                )
            },
        )

    @app.get("/api/datasets/<int:dataset_id>/state")
    def api_state(dataset_id: int):
        dataset = db.get_dataset(dataset_id)
        if dataset is None:
            return jsonify({"error": "试轧档案不存在"}), 404
        _, state = db.build_domain(dataset_id)
        return jsonify(state)

    @app.get("/api/datasets/<int:dataset_id>/batches")
    def api_list_batches(dataset_id: int):
        if db.get_dataset(dataset_id) is None:
            return jsonify({"error": "试轧档案不存在"}), 404
        return jsonify([_batch_dict(b) for b in db.list_batches(dataset_id)])

    # ---------------------------------------------------------------- 批次

    @app.post("/api/batches")
    def api_open_batch():
        payload = request.get_json(silent=True) or {}
        try:
            segment_id = _as_int(payload.get("segment_id"), "换辊段")
            start = _as_int(payload.get("start"), "区间起点")
            end = _as_int(payload.get("end"), "区间终点")
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        batch_id = service.open_batch(segment_id, start, end)
        return jsonify(_batch_detail(batch_id)), 201

    @app.get("/api/batches/<int:batch_id>")
    def api_batch_detail(batch_id: int):
        if db.get_batch(batch_id) is None:
            return jsonify({"error": "盲测批次不存在"}), 404
        return jsonify(_batch_detail(batch_id))

    @app.get("/api/batches/<int:batch_id>/tagging")
    def api_tagging(batch_id: int):
        if db.get_batch(batch_id) is None:
            return jsonify({"error": "盲测批次不存在"}), 404
        sheet = service.get_tagging_sheet(batch_id)
        sheet["progress"] = service.progress(batch_id)
        sheet["unblind"] = _unblind_or_none(batch_id)
        return jsonify(sheet)

    @app.get("/api/batches/<int:batch_id>/rounds/<int:round_no>.csv")
    def api_round_csv(batch_id: int, round_no: int):
        if db.get_batch(batch_id) is None:
            return jsonify({"error": "盲测批次不存在"}), 404
        filename, payload = returns.build_round_csv(batch_id, round_no)
        return Response(
            payload,
            mimetype="text/csv",
            headers={
                "Content-Disposition": (
                    f"attachment; filename=round{round_no}.csv; "
                    f"filename*=UTF-8''{quote(filename)}"
                )
            },
        )

    @app.post("/api/batches/<int:batch_id>/returns")
    def api_submit_returns(batch_id: int):
        if db.get_batch(batch_id) is None:
            return jsonify({"error": "盲测批次不存在"}), 404
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            return jsonify({"error": "请选择实验室回传的 CSV 文件"}), 400
        data = upload.read()
        if not data.strip():
            return jsonify({"error": "回传文件为空"}), 400
        try:
            parsed = parse_return_csv(data)
        except CSVParseError as exc:
            return jsonify({"error": str(exc)}), 400
        result = returns.submit_returns(batch_id, list(parsed.rows))
        return jsonify({**result, **_batch_detail(batch_id)})

    @app.post("/api/batches/<int:batch_id>/reissue")
    def api_reissue(batch_id: int):
        if db.get_batch(batch_id) is None:
            return jsonify({"error": "盲测批次不存在"}), 404
        payload = request.get_json(silent=True) or {}
        try:
            specimen_id = _as_int(payload.get("specimen_id"), "试样")
            round_no = _as_int(payload.get("round_no"), "轮次")
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        result = service.reissue_code(batch_id, specimen_id, round_no)
        return jsonify({**result, **_batch_detail(batch_id)})

    @app.post("/api/batches/<int:batch_id>/unblind")
    def api_unblind(batch_id: int):
        if db.get_batch(batch_id) is None:
            return jsonify({"error": "盲测批次不存在"}), 404
        return jsonify(service.unblind(batch_id))

    @app.get("/api/batches/<int:batch_id>/result")
    def api_result(batch_id: int):
        if db.get_batch(batch_id) is None:
            return jsonify({"error": "盲测批次不存在"}), 404
        return jsonify(service.build_unblind_result(batch_id))

    @app.get("/api/batches/<int:batch_id>/result.csv")
    def api_result_csv(batch_id: int):
        batch = db.get_batch(batch_id)
        if batch is None:
            return jsonify({"error": "盲测批次不存在"}), 404
        result = service.build_unblind_result(batch_id)
        dataset = db.get_dataset(batch["dataset_id"])
        payload = report.unblind_csv(dataset["name"], result)
        filename = f"盲测解盲结果_批次{batch_id}_{batch['seg_key']}.csv"
        return Response(
            payload,
            mimetype="text/csv",
            headers={
                "Content-Disposition": (
                    f"attachment; filename=result.csv; filename*=UTF-8''{quote(filename)}"
                )
            },
        )

    # ---------------------------------------------------------------- 错误

    @app.errorhandler(service.BatchError)
    def handle_batch_error(err: service.BatchError):
        body = {"error": err.message, "code": err.code}
        body.update(err.extra)
        return jsonify(body), err.status

    @app.errorhandler(404)
    def not_found(_err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "接口不存在"}), 404
        return render_template("index.html"), 404

    @app.errorhandler(500)
    def server_error(err):
        app.logger.exception("server error: %s", err)
        return jsonify({"error": "服务器内部错误，请查看日志"}), 500

    return app


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _as_int(value, field_name: str) -> int:
    """严格把 JSON 输入转为 int（拒绝 1.5、'abc'、None、bool）。"""
    if isinstance(value, bool):
        raise ValueError(f"{field_name}必须是整数")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        return int(value.strip())
    raise ValueError(f"{field_name}必须是整数")


def _batch_dict(batch) -> dict:
    return {
        "id": batch["id"],
        "dataset_id": batch["dataset_id"],
        "seg_key": batch["seg_key"],
        "segment_id": batch["segment_id"],
        "created_at": batch["created_at"],
        "unblinded_at": batch["unblinded_at"],
        "progress": service.progress(batch["id"]),
    }


def _batch_detail(batch_id: int) -> dict:
    batch = db.get_batch(batch_id)
    return {
        "batch_id": batch_id,
        "dataset_id": batch["dataset_id"],
        "seg_key": batch["seg_key"],
        "segment_id": batch["segment_id"],
        "created_at": batch["created_at"],
        "unblinded_at": batch["unblinded_at"],
        "progress": service.progress(batch_id),
        "unblind": _unblind_or_none(batch_id),
    }


def _unblind_or_none(batch_id: int) -> dict | None:
    if db.get_batch(batch_id)["unblinded_at"] is None:
        return None
    return service.build_unblind_result(batch_id)


application = create_app()
