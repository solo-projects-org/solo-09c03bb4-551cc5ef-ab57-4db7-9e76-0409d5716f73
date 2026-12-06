# 铝板测厚 · 两轮盲测比对工具

面向铝板质检员：从某换辊段勾选测次（每个测次即一个试样）开一批**盲测**，
为每个试样的两轮检测分别生成随机盲号（用过的号不再分配）；给实验室的
两份 CSV 各自打乱行序、只含该轮盲号。实验室分批回传盲号与厚度偏差后，
系统按提交时有效的盲号整份校验并收数；两轮读数为零误差地收齐后解盲，
反复查看固定的测次、两轮读数与差值（**第二轮 − 第一轮**）。

Flask + SQLite + 原生前端，Docker Compose 一键启动，内置样例可一键试跑。

---

## 一、需求实现对照

| 需求 | 实现 | 关键位置 |
| --- | --- | --- |
| 从一个换辊段勾选测次开一批盲测 | 选段 + 填写连续测次区间（含首尾），端点必须是该段真实存在的测次号 | `POST /api/batches`、`app/service.py` `open_batch` |
| 每个试样的两轮检测分别生成随机盲号 | 每个 (试样, 第一轮/第二轮) 各分配一个 8 位随机盲号（排除易混的 0/O/1/I） | `app/codes.py`、`app/service.py` `_new_unused_code` |
| 用过的号不再分配 | 盲号全局 `UNIQUE`，作废只置 `retired_at` 不删除；分配前逐个查重 | `app/db.py` `codes`、`app/service.py` |
| 质检员可查看贴签对照 | `GET /api/batches/<id>/tagging` 返回试样 ↔ 两轮盲号/读数/作废历史；页面表格展示 | `app/service.py` `get_tagging_sheet`、`static/js/app.js` `renderTagging` |
| 两份送检 CSV 各自打乱行序、只列该轮盲号 | 每轮独立下载，表头仅 `盲号`，用 `SystemRandom` 洗牌，不含段号/测次号 | `app/returns.py` `build_round_csv` |
| 实验室可分批回传盲号和厚度偏差（微米） | 回传 CSV（`盲号,厚度偏差`），支持别名表头、小数、`μm/um` 后缀、小写盲号自动转大写 | `app/parser.py` `parse_return_csv`、`POST /api/batches/<id>/returns` |
| 有效盲号同值重传照收 | 已收读数 == 本次读数 → 记为“同值重传”，返回 200 | `app/returns.py` `inspect_returns` |
| 作废盲号 / 非本轮盲号 / 同号异值时整份退回 | 任一行不合法：返回 409，**不写入任何读数**，逐行列出原因 | `app/returns.py` `submit_returns`、`app/main.py` 错误处理 |
| 解盲前可为某试样一轮补发盲号 | `POST /api/batches/<id>/reissue`；旧号作废、旧读数退出本轮，另一轮原样保留 | `app/service.py` `reissue_code` |
| 补发后旧号及其读数退出本轮 | 所有本轮统计/贴签/解盲均过滤 `retired_at IS NULL`；旧号单独回传按作废盲号整份退回 | `app/service.py`、`app/returns.py` |
| 回传按提交时有效的盲号核对 | 校验时取该批次当前未作废盲号集合，补发后的新号才被接受 | `app/returns.py` `active_codes` |
| 两轮都收齐才能解盲 | 按“每个试样同时有第一轮、第二轮有效读数”计数，未收齐返回 409 | `app/service.py` `unblind` / `progress` |
| 解盲后反复查看固定结果 | 解盲事务内写入 `unblind_snapshots`，之后只读快照；补发/新读数均退回 | `app/db.py` `unblind_snapshots`、`GET /result` |
| 差值 = 第二轮 − 第一轮 | 解盲时用 `Decimal` 精确计算并固化 | `app/service.py` `unblind` |
| Docker Compose 启动，网页附样例 | `docker compose up --build -d`，端口 5000，`./data` 持久化；「载入样例试跑」一键载入 4 段×10 测次 | `Dockerfile`、`docker-compose.yml`、`sample/盲测试样清单样例.csv` |
| 交付前核对改动并自测 | 18 个 pytest 用例全过；gunicorn 真实 HTTP 全流程冒烟；JS 语法 + DOM id 核对 | `tests/`、第六节 |

---

## 二、Docker Compose 启动（推荐）

```bash
# 仓库根目录
docker compose up --build -d
docker compose logs -f blind-test-web
docker compose ps
# 浏览器打开 http://localhost:5000
```

建议试跑路径：页面右上角 **「载入样例试跑」** → 选 HG-01、区间 1–10 →
「开这批盲测」→「下载第一轮/第二轮送检 CSV」→ 把两份 CSV 当作实验室回传
（补上 `厚度偏差` 列）→「校验并接收回传」→「解盲本批」→ 查看固定差值。

数据保存在宿主机 `./data/quality.db`（容器内 `/app/data/quality.db`），
容器重建/重启后清单、批次、盲号、读数与解盲快照仍在。

```bash
docker compose down          # 停止
docker compose up --build    # 改代码后重建
rm -rf ./data                # 清空全部数据（谨慎）
```

> 本构建沙箱没有 Docker 守护进程与 docker CLI，因此未实际执行
> `docker compose build/up`；但 Dockerfile 的启动目标 `gunicorn ... run:application`
> 已在本机真实启动并完成全流程实跑（第六节），`docker-compose.yml` 通过 PyYAML 解析。

---

## 三、本地运行（无 Docker 时）

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python run.py                      # 监听 0.0.0.0:5000
```

运行测试：

```bash
pip install -r requirements-dev.txt
pytest -q                          # 实测 18 passed
```

数据库路径可用 `QUALITY_DB` 覆盖（默认 `<仓库>/data/quality.db`）。

---

## 四、网页操作说明

1. **① 上传试样清单**：CSV 至少含 `换辊段号`、`测次号`；`厚度偏差` 列可保留但不参与盲测。
   可「下载样例 CSV」，或点顶部「载入样例试跑」。
2. **② 开批**：点某段「选为开批段」，填写区间起止测次号 →「开这批盲测」。
   同一换辊段同时只允许一个未解盲批次；已解盲后可再开新批。
3. **③ 批次工作台**：
   - **贴签对照**：每行一个试样，显示两轮当前盲号与已收读数；补发过的旧号
     以删除线列在下方“已作废”。
   - **下载第一轮 / 第二轮送检 CSV**：两份文件只含各自轮次盲号且行序打乱。
   - **实验室回传**：上传 CSV 后整份校验；通过则显示新增/同值重传条数，
     未通过则 409 并逐行列出「作废盲号 / 非本轮盲号 / 同号异值」。
   - **补发**：行内「补发第一轮 / 补发第二轮」按钮；旧号作废、旧读数退出，
     另一轮保持原号与读数。
   - **解盲**：两轮收齐后按钮可用；解盲后展示固定的测次、两轮读数与差值，
     可下载结果 CSV，也可反复「刷新解盲结果」。
4. 页面上方可在多个清单之间切换；批次历史表可重新打开任一已有批次。

---

## 五、状态与规则口径

- **批次状态**：`unblinded_at IS NULL` 为进行中，解盲后不可补发、不可再收读数。
- **有效盲号**：`codes.batch_id = 本批 AND retired_at IS NULL`。
  补发后同一 (试样, 轮次) 位置只有一个有效号（部分唯一索引保证）。
- **整份退回**：回传文件任一行触发以下任一条件，服务端不写任何读数：
  `retired`（作废盲号）、`unknown`（非本轮盲号）、`conflict`（同号异值，
  含同一份文件内同一盲号前后不一致）。同值重传不触发退回。
- **解盲条件**：每个试样都满足“有效第一轮读数 + 有效第二轮读数”。
- **差值**：用 `Decimal` 计算 `第二轮读数 − 第一轮读数`，按字符串原样固化，
  避免浮点误差；负值表示第二轮更薄。
- **解盲快照**：`unblind_snapshots` 保存两轮盲号、读数和差值；解盲后的查看
  与 CSV 导出都只读快照，因此结果不会因后续操作变化。

---

## 六、样例与实测结果

### 6.1 样例（`sample/盲测试样清单样例.csv`，UTF-8）

4 个换辊段 HG-01～HG-04，每段 10 个测次（1–10），只用于选段与开批。

### 6.2 自动化测试

```
$ pytest -q
..................                                               [100%]
18 passed in 0.9s
```

覆盖：盲号随机性与格式、`normalize_code`；试样清单/回传解析（缺列、重复、
单位后缀、编码）；送检 CSV 只含本轮盲号且行序打乱；开批校验与回滚；
跨批次盲号不重用；同值重传照收；同号异值/非本轮/作废整份退回且不落读数；
补发使旧读数退出本轮、另一轮不变；解盲前置条件、解盲固定结果、幂等、
解盲后补发与新读数退回；结果 CSV 内容；分页/静态资源/健康检查。

### 6.3 gunicorn 真实 HTTP 全流程（与 Dockerfile 同一 `run:application` 入口）

```
POST /api/datasets/sample            -> 201（4 段 / 40 试样）
POST /api/batches {segment,1..10}    -> 201，批次 1，10 个试样，每试样两轮盲号
GET  /api/batches/1/rounds/1.csv     -> 200，Content-Disposition 含 UTF-8 文件名
GET  /api/batches/1/rounds/2.csv     -> 200
POST /api/batches/1/returns          -> 200，接收 10 条第一轮读数
GET  /api/batches/1/tagging          -> 200，展示两轮盲号
POST /api/batches/1/returns          -> 200，接收 10 条第二轮读数
POST /api/batches/1/unblind          -> 200，differences = 第二轮 − 第一轮
GET  /api/batches/1/result           -> 200，与解盲返回完全一致（固定快照）
GET  /api/batches/1/result.csv       -> 200，BOM + UTF-8 文件名
```

另验证：作废盲号整份 409、同号异值整份 409、非本轮盲号整份 409、
未收齐解盲 409、解盲后补发/回传 409。前端 `node --check static/js/app.js`
通过，脚本核对 JS 引用的 30 个 DOM id 在模板中全部存在。

---

## 七、目录结构

```
/workspace
├── Dockerfile                 # python:3.11-slim + gunicorn，CMD run:application
├── docker-compose.yml         # 端口 5000、./data 卷、健康检查
├── .dockerignore / .gitignore
├── requirements.txt           # Flask、gunicorn
├── requirements-dev.txt       # pytest
├── pytest.ini
├── run.py                     # 本地入口；导出 gunicorn 目标 application
├── app/
│   ├── __init__.py
│   ├── codes.py               # 随机盲号生成、规范化
│   ├── parser.py              # 试样清单 / 回传 CSV 解析
│   ├── db.py                  # SQLite schema 与只读查询、清单组装
│   ├── service.py             # 开批、贴签、补发、解盲
│   ├── returns.py             # 回传校验、收数、送检 CSV
│   ├── report.py              # 解盲结果 CSV（BOM、公式注入缓解）
│   └── main.py                # Flask 工厂与全部路由
├── templates/index.html       # 单页工作台
├── static/css/styles.css
├── static/js/app.js           # 原生 JS，无构建步骤
├── sample/盲测试样清单样例.csv
└── tests/                     # 18 个用例
```

---

## 八、数据与安全说明

- 所有清单、批次、盲号、读数、解盲快照都在 SQLite（默认 `data/quality.db`）；
  容器通过 bind mount 持久化。
- 送检 CSV 不含换辊段号/测次号，只含盲号；贴签对照仅在质检员页面提供。
- 回传接口在写库前先整份校验，任何一类问题都不落读数；同值重传幂等。
- 结果 CSV 对用户可控文本做公式前缀中和（`=`、`+`、`-`、`@` 开头前加 `'`），
  盲号与数值均为系统生成，风险很低但仍保留该防护。
- 定位为内网单组工具，未包含登录鉴权与操作审计。

---

## 九、余项与已知限制

1. **Docker 未在沙箱内实跑**：环境无 docker CLI/守护进程、无 root；已用同一
   gunicorn 目标、端口与健康检查路径完成等价实测。交付环境首次启动建议
   `docker compose up --build` 并访问 `/api/health`。
2. 无浏览器自动化环境，前端未做真实点击回归；已通过 JS 语法检查、
   DOM id 一致性核对和后端 API 全链路测试。
3. 同一换辊段同时只允许一个未解盲批次（避免同段批次混淆盲号归属）；
   如需并行可在 `service.open_batch` 放宽该检查。
4. 未实现账号/权限/审计；贴签对照页面当前对所有访问者可见，
   部署时应放在内网或后续加鉴权。
5. 按协作约定，未主动执行 git commit；代码为工作区状态，核对后可提交。
