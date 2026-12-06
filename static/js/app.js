/* 铝板测厚 · 两轮盲测比对 —— 前端交互（原生 JS，无构建步骤） */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  datasets: [],
  currentId: null,
  data: null,       // /state 返回的清单
  batches: [],
  batchId: null,
  batch: null,      // 当前批次详情
  tagging: null,    // 贴签对照
  result: null,     // 解盲结果
};

/* ------------------------------------------------------------- 通用 */

function toast(message, kind = "") {
  const el = $("#toast");
  el.textContent = message;
  el.className = "toast show" + (kind ? " " + kind : "");
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => {
    el.className = "toast" + (kind ? " " + kind : "");
  }, 3200);
}

function showMsg(el, text, kind = "info") {
  if (!text) {
    el.hidden = true;
    el.textContent = "";
    el.className = "msg";
    return;
  }
  el.hidden = false;
  el.textContent = text;
  el.className = "msg " + kind;
}

async function api(path, options = {}) {
  const opts = { headers: {}, ...options };
  if (opts.body && !(opts.body instanceof FormData) && typeof opts.body !== "string") {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const resp = await fetch(path, opts);
  const contentType = resp.headers.get("content-type") || "";
  const payload = contentType.includes("application/json")
    ? await resp.json()
    : await resp.text();
  if (!resp.ok) {
    const err = new Error((payload && payload.error) || `请求失败（HTTP ${resp.status}）`);
    err.status = resp.status;
    err.payload = payload;
    throw err;
  }
  return payload;
}

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function fmtValue(v) {
  if (v == null || v === "") return "—";
  return esc(v);
}

function triggerDownload(url, fallbackName) {
  const a = document.createElement("a");
  a.href = url;
  a.download = fallbackName;
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/* ------------------------------------------------------------- 档案 */

async function loadDatasets(selectId) {
  const list = await api("/api/datasets");
  state.datasets = list;
  const sel = $("#datasetSelect");
  if (!list.length) {
    sel.innerHTML = '<option value="">（暂无清单，请上传或载入样例）</option>';
    return;
  }
  sel.innerHTML = list
    .map((d) => `<option value="${d.id}">${esc(d.name)} · ${d.segment_count}段/${d.measurement_count}测次 · ${d.batch_count}批</option>`)
    .join("");
  const target = selectId ?? (state.currentId && list.some((d) => d.id === state.currentId)
    ? state.currentId : list[0].id);
  sel.value = String(target);
  await loadState(Number(sel.value));
}

async function loadState(id) {
  state.currentId = id;
  state.batchId = null;
  state.batch = null;
  state.tagging = null;
  state.result = null;
  const data = await api(`/api/datasets/${id}/state`);
  state.data = data;
  renderSummary();
  renderSegments();
  await loadBatchHistory();
  $("#openCard").hidden = false;
  $("#workCard").hidden = true;
}

function renderSummary() {
  const d = state.data.dataset;
  const segs = state.data.segments;
  const measCount = segs.reduce((n, s) => n + s.measurements.length, 0);
  $("#datasetSummary").hidden = false;
  $("#datasetSummary").innerHTML = `
    <span><strong>${esc(d.name)}</strong></span>
    <span>清单编号 <strong>#${d.id}</strong></span>
    <span>换辊段 <strong>${segs.length}</strong> 段</span>
    <span>试样 <strong>${measCount}</strong> 个</span>
    <span>创建于 ${esc(d.created_at || "")}</span>`;
}

/* ------------------------------------------------------------- ② 开批 */

function renderSegments() {
  const segs = state.data.segments;
  $("#segmentsBox").innerHTML = segs
    .map((s) => {
      const nums = s.measurements.map((m) => m.meas_no);
      const chips = s.measurements
        .map((m) => {
          const n = parseFloat(m.deviation);
          const cls = n > 0 ? "d-pos" : n < 0 ? "d-neg" : "d-zero";
          const dev = m.deviation === "" ? "" : `<span class="${cls}">${esc(m.deviation)}</span>`;
          return `<span class="chip" title="测次 ${m.meas_no}">
            <b>#${m.meas_no}</b>${dev}</span>`;
        })
        .join("");
      const openBadge = s.open_batch_id
        ? `<span class="badge badge-warn">未解盲批次 #${s.open_batch_id}</span>`
        : `<span class="badge badge-ok">空闲</span>`;
      return `
      <article class="seg-card ${s.open_batch_id ? "has-label" : "no-label"}" data-sid="${s.id}" data-min="${Math.min(...nums)}" data-max="${Math.max(...nums)}">
        <div class="seg-head">
          <h3>换辊段 ${esc(s.seg_key)}</h3>
          <span class="seg-meta">${s.measurements.length} 个测次 · 测次号 ${Math.min(...nums)}–${Math.max(...nums)}</span>
          ${openBadge}
          <button class="btn small set-seg" type="button" ${s.open_batch_id ? "disabled" : ""}>选为开批段</button>
        </div>
        <div class="chips">${chips}</div>
      </article>`;
    })
    .join("");
  const first = segs.find((s) => !s.open_batch_id) || segs[0];
  if (first) selectSegment(first.id, true);
}

function selectSegment(segmentId, quiet = false) {
  const card = $(`.seg-card[data-sid="${segmentId}"]`);
  if (!card) return;
  $$(".seg-card").forEach((c) => c.classList.remove("selected-seg"));
  card.classList.add("selected-seg");
  const min = Number(card.dataset.min);
  const max = Number(card.dataset.max);
  $("#rangeStart").value = min;
  $("#rangeEnd").value = max;
  $("#rangeStart").min = min;
  $("#rangeStart").max = max;
  $("#rangeEnd").min = min;
  $("#rangeEnd").max = max;
  if (!quiet) $("#rangeStart").focus();
}

async function openBatch() {
  const card = $(".seg-card.selected-seg");
  if (!card) {
    showMsg($("#openMsg"), "请先选择一个换辊段", "error");
    return;
  }
  const segmentId = Number(card.dataset.sid);
  const start = Number($("#rangeStart").value);
  const end = Number($("#rangeEnd").value);
  if (!Number.isInteger(start) || !Number.isInteger(end)) {
    showMsg($("#openMsg"), "请填写整数测次号", "error");
    return;
  }
  const btn = $("#openBatchBtn");
  btn.disabled = true;
  btn.textContent = "开批中…";
  try {
    const detail = await api("/api/batches", {
      method: "POST",
      body: { segment_id: segmentId, start, end },
    });
    showMsg($("#openMsg"), `已开批次 #${detail.batch_id}：${detail.progress.specimen_count} 个试样，两轮盲号已生成。`, "success");
    toast("盲测批次已开", "ok");
    await loadState(state.currentId);
    await openBatchView(detail.batch_id);
  } catch (err) {
    showMsg($("#openMsg"), err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "开这批盲测";
  }
}

async function loadBatchHistory() {
  const box = $("#batchHistory");
  const batches = await api(`/api/datasets/${state.currentId}/batches`);
  state.batches = batches;
  if (!batches.length) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.hidden = false;
  box.innerHTML = `
    <h3>本清单的盲测批次</h3>
    <div class="table-wrap"><table class="grid">
      <thead><tr><th>批次</th><th>换辊段</th><th>试样</th><th>两轮进度</th><th>状态</th><th>操作</th></tr></thead>
      <tbody>${batches.map((b) => `
        <tr>
          <td><strong>#${b.id}</strong></td>
          <td>${esc(b.seg_key)}</td>
          <td>${b.progress.specimen_count}</td>
          <td>第一轮 ${b.progress.round1_received}/${b.progress.specimen_count}　第二轮 ${b.progress.round2_received}/${b.progress.specimen_count}</td>
          <td>${b.unblinded_at ? `<span class="badge badge-ok">已解盲 ${esc(b.unblinded_at)}</span>` : `<span class="badge badge-warn">进行中</span>`}</td>
          <td><button class="btn small open-batch" type="button" data-bid="${b.id}">打开</button></td>
        </tr>`).join("")}
      </tbody></table></div>`;
}

/* ------------------------------------------------------------- ③ 工作台 */

async function openBatchView(batchId) {
  state.batchId = batchId;
  $("#workCard").hidden = false;
  await refreshBatch();
  $("#workCard").scrollIntoView({ behavior: "smooth", block: "start" });
}

async function refreshBatch() {
  if (!state.batchId) return;
  state.batch = await api(`/api/batches/${state.batchId}`);
  state.tagging = await api(`/api/batches/${state.batchId}/tagging`);
  state.result = state.tagging.unblind || null;
  $("#batchTitle").textContent = `批次 #${state.batch.batch_id} · ${state.batch.seg_key}`;
  renderProgress();
  renderTagging();
  renderResult();
}

function renderProgress() {
  const p = state.batch.progress;
  const box = $("#progressBar");
  const pct = p.specimen_count ? Math.round((p.complete_specimens / p.specimen_count) * 100) : 0;
  box.innerHTML = `
    <span class="badge badge-info">试样 ${p.specimen_count}</span>
    <span class="badge badge-info">第一轮收 ${p.round1_received}</span>
    <span class="badge badge-info">第二轮收 ${p.round2_received}</span>
    <span class="badge ${p.can_unblind ? "badge-ok" : "badge-warn"}">两轮收齐 ${p.complete_specimens}/${p.specimen_count}</span>
    <span class="progress-track"><span class="progress-fill" style="width:${pct}%"></span></span>
    ${state.batch.unblinded_at ? `<span class="badge badge-ok">已解盲 ${esc(state.batch.unblinded_at)}</span>` : ""}`;
  $("#unblindBtn").disabled = !p.can_unblind || !!state.batch.unblinded_at;
  $("#unblindBtn").textContent = state.batch.unblinded_at ? "已解盲" : "解盲本批";
}

function roundCell(round) {
  if (!round) return `<span class="badge badge-muted">无</span>`;
  const received = round.value_micron != null
    ? `<span class="badge badge-ok">${fmtValue(round.value_micron)} μm</span>`
    : `<span class="badge badge-muted">未收</span>`;
  return `<div class="round-cell"><code class="code">${esc(round.code)}</code> ${received}</div>`;
}

function renderTagging() {
  const t = state.tagging;
  const box = $("#taggingBox");
  const rows = t.specimens.map((sp) => `
    <tr>
      <td>#${sp.meas_no}</td>
      <td>${roundCell(sp.round1)}</td>
      <td>${roundCell(sp.round2)}</td>
      <td>${sp.complete ? `<span class="badge badge-ok">收齐</span>` : `<span class="badge badge-warn">待收</span>`}</td>
      <td class="actions">
        <button class="btn small reissue" type="button" data-sid="${sp.specimen_id}" data-round="1"
          ${t.unblinded_at ? "disabled" : ""}>补发第一轮</button>
        <button class="btn small reissue" type="button" data-sid="${sp.specimen_id}" data-round="2"
          ${t.unblinded_at ? "disabled" : ""}>补发第二轮</button>
      </td>
    </tr>`).join("");
  const retired = t.specimens.flatMap((sp) => sp.retired.map((r) =>
    `<tr class="retired-row">
      <td>#${sp.meas_no} · 第${r.round_no}轮</td>
      <td colspan="2"><code class="code retired">${esc(r.code)}</code> 已于 ${esc(r.retired_at)} 补发作废</td>
      <td colspan="2">退出本轮</td>
    </tr>`)).join("");
  box.innerHTML = `
    <table class="grid">
      <thead><tr><th>测次号</th><th>第一轮盲号 / 读数</th><th>第二轮盲号 / 读数</th><th>状态</th><th>补发</th></tr></thead>
      <tbody>${rows || `<tr class="empty-row"><td colspan="5">该批次没有试样</td></tr>`}${retired}</tbody>
    </table>`;
}

async function reissue(btn) {
  const specimenId = Number(btn.dataset.sid);
  const roundNo = Number(btn.dataset.round);
  if (!window.confirm(`确定为试样补发第${roundNo}轮盲号？旧号将作废并退出本轮，另一轮不受影响。`)) {
    return;
  }
  btn.disabled = true;
  try {
    const res = await api(`/api/batches/${state.batchId}/reissue`, {
      method: "POST",
      body: { specimen_id: specimenId, round_no: roundNo },
    });
    toast(`已补发：${res.old_code} → ${res.new_code}`, "ok");
    await refreshBatch();
  } catch (err) {
    toast(err.message, "err");
  } finally {
    btn.disabled = false;
  }
}

async function submitReturns() {
  const fileInput = $("#returnFile");
  const msgEl = $("#returnMsg");
  const details = $("#returnDetails");
  details.hidden = true;
  if (!fileInput.files || !fileInput.files[0]) {
    showMsg(msgEl, "请先选择实验室回传的 CSV", "error");
    return;
  }
  const fd = new FormData();
  fd.append("file", fileInput.files[0]);
  const btn = $("#returnBtn");
  btn.disabled = true;
  btn.textContent = "核对中…";
  try {
    const res = await api(`/api/batches/${state.batchId}/returns`, { method: "POST", body: fd });
    showMsg(msgEl, `已接收本份回传：新增 ${res.accepted} 条，同值重传 ${res.unchanged} 条；` +
      `两轮收齐 ${res.progress.complete_specimens}/${res.progress.specimen_count}。`, "success");
    toast("实验室回传已接收", "ok");
    fileInput.value = "";
    await refreshBatch();
  } catch (err) {
    showMsg(msgEl, err.message, "error");
    if (err.payload && Array.isArray(err.payload.details)) {
      details.hidden = false;
      details.innerHTML = `<div class="table-wrap"><table class="grid">
        <thead><tr><th>行</th><th>盲号</th><th>本行读数</th><th>原因</th></tr></thead>
        <tbody>${err.payload.details.map((d) => `
          <tr><td>${d.row_no}</td><td><code>${esc(d.code)}</code></td><td>${esc(d.value)}</td>
          <td>${esc(d.message)}</td></tr>`).join("")}</tbody></table></div>`;
    }
    toast("整份退回，未写入任何读数", "err");
  } finally {
    btn.disabled = false;
    btn.textContent = "校验并接收回传";
  }
}

async function doUnblind() {
  const msgEl = $("#unblindMsg");
  if (!state.batch.progress.can_unblind) {
    showMsg(msgEl, "还有试样未收齐两轮读数，不能解盲。", "error");
    return;
  }
  if (!window.confirm("解盲后将固定测次、两轮读数与差值，且不再接受补发和新读数。确定解盲？")) {
    return;
  }
  const btn = $("#unblindBtn");
  btn.disabled = true;
  try {
    const res = await api(`/api/batches/${state.batchId}/unblind`, { method: "POST" });
    showMsg(msgEl, `已解盲：${res.rows.length} 个试样的测次、两轮读数与差值已固定。`, "success");
    toast("已解盲，结果已固定", "ok");
    await refreshBatch();
  } catch (err) {
    showMsg(msgEl, err.message, "error");
  } finally {
    btn.disabled = false;
  }
}

function renderResult() {
  const res = state.result;
  const box = $("#resultBox");
  if (!res) {
    box.hidden = true;
    box.innerHTML = "";
    $("#resultCsvLink").classList.add("hidden");
    return;
  }
  box.hidden = false;
  $("#resultCsvLink").classList.remove("hidden");
  $("#resultCsvLink").href = `/api/batches/${state.batchId}/result.csv`;
  const rows = res.rows.map((r) => {
    const n = parseFloat(r.diff_micron);
    const cls = n > 0 ? "diff-pos" : n < 0 ? "diff-neg" : "";
    return `<tr>
      <td>#${r.meas_no}</td>
      <td><code class="code">${esc(r.round1_code)}</code></td>
      <td>${esc(r.round1_value)}</td>
      <td><code class="code">${esc(r.round2_code)}</code></td>
      <td>${esc(r.round2_value)}</td>
      <td><span class="diff ${cls}">${esc(r.diff_micron)}</span></td>
    </tr>`;
  }).join("");
  box.innerHTML = `
    <div class="result-banner">
      <h3>✓ 已解盲 · ${esc(res.unblinded_at)}</h3>
      <p class="hint">解盲结果固定保存，可反复查看；差值 = 第二轮读数 − 第一轮读数（μm）。</p>
      <div class="table-wrap"><table class="grid">
        <thead><tr><th>测次号</th><th>第一轮盲号</th><th>第一轮读数(μm)</th><th>第二轮盲号</th><th>第二轮读数(μm)</th><th>差值(第二轮-第一轮)(μm)</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
    </div>`;
}

/* ------------------------------------------------------------- 上传 / 样例 */

async function uploadCsv() {
  const fileInput = $("#csvFile");
  const msgEl = $("#uploadMsg");
  if (!fileInput.files || !fileInput.files[0]) {
    showMsg(msgEl, "请先选择 CSV 文件", "error");
    return;
  }
  const fd = new FormData();
  fd.append("file", fileInput.files[0]);
  const btn = $("#uploadBtn");
  btn.disabled = true;
  btn.textContent = "解析中…";
  try {
    const res = await api("/api/datasets/upload", { method: "POST", body: fd });
    showMsg(msgEl, `上传成功：${res.name}，${res.segment_count} 个换辊段、${res.measurement_count} 个试样。请继续开批。`, "success");
    toast("试样清单已解析", "ok");
    fileInput.value = "";
    await loadDatasets(res.id);
    $("#openCard").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    showMsg(msgEl, err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "上传并解析";
  }
}

async function loadSample() {
  const btn = $("#sampleBtn");
  btn.disabled = true;
  try {
    const res = await api("/api/datasets/sample", { method: "POST" });
    toast(`已载入样例清单（${res.segment_count} 段、${res.measurement_count} 个试样）`, "ok");
    await loadDatasets(res.id);
    $("#openCard").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    toast(err.message, "err");
  } finally {
    btn.disabled = false;
  }
}

/* ------------------------------------------------------------- 事件绑定 */

function bindEvents() {
  $("#uploadBtn").addEventListener("click", uploadCsv);
  $("#sampleBtn").addEventListener("click", loadSample);
  $("#datasetSelect").addEventListener("change", (e) => {
    if (e.target.value) loadState(Number(e.target.value));
  });
  $("#openBatchBtn").addEventListener("click", openBatch);
  $("#segmentsBox").addEventListener("click", (e) => {
    const card = e.target.closest(".seg-card");
    const btn = e.target.closest(".set-seg");
    if (btn && card) selectSegment(Number(card.dataset.sid));
  });
  $("#batchHistory").addEventListener("click", (e) => {
    const btn = e.target.closest(".open-batch");
    if (btn) openBatchView(Number(btn.dataset.bid));
  });
  $("#round1Btn").addEventListener("click", () =>
    triggerDownload(`/api/batches/${state.batchId}/rounds/1.csv`, "第一轮盲号.csv"));
  $("#round2Btn").addEventListener("click", () =>
    triggerDownload(`/api/batches/${state.batchId}/rounds/2.csv`, "第二轮盲号.csv"));
  $("#taggingRefreshBtn").addEventListener("click", async () => {
    await refreshBatch();
    toast("贴签对照已刷新");
  });
  $("#taggingBox").addEventListener("click", (e) => {
    const btn = e.target.closest(".reissue");
    if (btn && !btn.disabled) reissue(btn);
  });
  $("#returnBtn").addEventListener("click", submitReturns);
  $("#unblindBtn").addEventListener("click", doUnblind);
  $("#resultRefreshBtn").addEventListener("click", async () => {
    await refreshBatch();
    toast("解盲结果已刷新");
  });
  $("#rangeStart").addEventListener("keydown", (e) => e.key === "Enter" && openBatch());
  $("#rangeEnd").addEventListener("keydown", (e) => e.key === "Enter" && openBatch());
}

document.addEventListener("DOMContentLoaded", async () => {
  bindEvents();
  try {
    await loadDatasets();
  } catch (err) {
    showMsg($("#uploadMsg"), "初始化失败：" + err.message, "error");
  }
});
