"use strict";

const $ = (id) => document.getElementById(id);
const fmt = (v, digits = 1) =>
  v == null ? "–" : Number(v).toLocaleString("vi-VN", { maximumFractionDigits: digits, minimumFractionDigits: digits });
const signedPct = (v) => `${v >= 0 ? "+" : "−"}${fmt(Math.abs(v), 2)}%`;

let chart = null;
let lastResponse = null;

// Vietnamese hint per error code (the agent's own message stays in English beside it).
const ERROR_TIPS = {
  INVALID_JSON: "Yêu cầu gửi lên không phải JSON hợp lệ.",
  INVALID_REQUEST: "Yêu cầu chưa đúng định dạng. Kiểm tra lại file và các ô trong Tuỳ chọn.",
  FILE_TOO_LARGE: "File lớn hơn 5 MB. Chỉ cần gửi khoảng 30–40 ngày dữ liệu cuối.",
  UNSUPPORTED_FILE: "Chỉ nhận file .csv hoặc .xlsx. File .xls đời cũ cần lưu lại thành .xlsx.",
  INVALID_FILE: "Không đọc được file, hoặc file không có dòng dữ liệu nào.",
  COLUMN_NOT_FOUND: "Không tìm thấy cột thời gian hoặc cột phụ tải. Kiểm tra tên cột trong Tuỳ chọn.",
  AMBIGUOUS_COLUMN: "File có nhiều cột số. Hãy ghi tên cột phụ tải trong Tuỳ chọn.",
  UNSUPPORTED_FREQUENCY: "Dữ liệu phải theo giờ hoặc dày hơn (5, 10, 15, 30 phút). Dữ liệu theo ngày chưa dùng được.",
  INSUFFICIENT_HISTORY: "Cần ít nhất 30 ngày dữ liệu theo giờ, liên tục đến dòng cuối.",
  INVALID_VALUES: "Có giá trị không phải số, hoặc khoảng trống dài hơn 3 giờ liên tiếp trong 30 ngày cuối.",
  INTERNAL_ERROR: "Lỗi phía agent. Thử lại; nếu vẫn lỗi, xem log của server.",
  NETWORK: "Không kết nối được tới server. Kiểm tra server còn chạy không.",
};

// -- time labels -------------------------------------------------------------------------------

function parseTs(ts) {
  // "2021-07-21T00:00:00" -> local Date (the agent's timestamps carry no timezone)
  if (!ts) return null;
  const [d, t = "00:00:00"] = ts.split("T");
  const [y, m, day] = d.split("-").map(Number);
  const [hh, mm] = t.split(":").map(Number);
  return new Date(y, m - 1, day, hh, mm);
}
const pad = (n) => String(n).padStart(2, "0");
function shortLabel(ts) {
  const d = parseTs(ts);
  return d ? `${pad(d.getDate())}/${pad(d.getMonth() + 1)} ${pad(d.getHours())}:00` : null;
}
function longLabel(ts) {
  const d = parseTs(ts);
  return d ? `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()} ${pad(d.getHours())}:00` : "–";
}
const dateLabel = (ts) => longLabel(ts).split(" ")[0];

function icon(name, cls = "icon") {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", cls);
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  return svg;
}

const el = (tag, cls, text) => Object.assign(document.createElement(tag), cls ? { className: cls } : {},
  text != null ? { textContent: text } : {});

// -- theme -------------------------------------------------------------------------------------

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function setupTheme() {
  const btn = $("theme-toggle");
  const sync = () => btn.setAttribute("aria-pressed", String(document.documentElement.dataset.theme === "dark"));
  sync();
  btn.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("theme", next);
    sync();
    if (lastResponse) renderChart(lastResponse); // the chart reads its colours from CSS variables
  });
}

// -- model info --------------------------------------------------------------------------------

async function loadInfo() {
  try {
    const i = await (await fetch("/api/info")).json();
    $("model-info").textContent =
      `${i.model} · ${i.n_parameters} tham số · cần ${i.required_history_hours} giờ (30 ngày) → dự báo ${i.horizon_hours} giờ` +
      (i.test_mape_pct != null ? ` · MAPE tập test ${fmt(i.test_mape_pct, 2)}%` : "");
  } catch {
    $("model-info").textContent = "Không đọc được thông tin mô hình";
  }
}

// -- file picking ------------------------------------------------------------------------------

function setFile(file) {
  $("file-chip").hidden = !file;
  $("file-chip").classList.remove("is-error");
  if (file) $("file-name").textContent = `${file.name} · ${fmt(file.size / 1024, 0)} KB`;
  $("btn-file").disabled = !file;
}

function setupDropzone() {
  const dz = $("dropzone");
  const input = $("file-input");
  input.addEventListener("change", () => setFile(input.files[0]));
  $("file-clear").addEventListener("click", () => {
    input.value = "";
    setFile(null);
    input.focus();
  });
  ["dragenter", "dragover"].forEach((ev) =>
    dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("drag"); }));
  ["dragleave", "drop"].forEach((ev) =>
    dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("drag"); }));
  dz.addEventListener("drop", (e) => {
    const file = e.dataTransfer.files[0];
    if (!file) return;
    const dt = new DataTransfer();
    dt.items.add(file);
    input.files = dt.files;
    setFile(file);
  });
}

// -- request -----------------------------------------------------------------------------------

function show(state) {
  for (const s of ["empty", "loading", "error", "result"]) $(`state-${s}`).hidden = s !== state;
  $("result-card").setAttribute("aria-busy", String(state === "loading"));
}

async function runForecast(withFile) {
  const form = $("forecast-form");
  const data = new FormData();
  if (withFile) {
    const file = $("file-input").files[0];
    if (!file) return;
    data.append("file", file);
  }
  // column / unit options also apply to the sample data (unit label) and are ignored when empty
  for (const key of ["time_col", "value_col", "unit", "sheet"]) {
    const v = form.elements[key].value.trim();
    if (v && (withFile || key === "unit")) data.append(key, v);
  }
  show("loading");
  $("btn-file").disabled = true;
  $("btn-sample").disabled = true;
  try {
    const r = await fetch("/api/forecast", { method: "POST", body: data });
    let body;
    try { body = await r.json(); } catch { body = { status: "error", error: { code: `HTTP ${r.status}`, message: "phản hồi không phải JSON" } }; }
    if (body.status === "ok") {
      renderResult(body);
      show("result");
    } else {
      renderError(body.error || {}, withFile);
      show("error");
    }
  } catch (e) {
    renderError({ code: "NETWORK", message: e.message }, false);
    show("error");
  } finally {
    $("btn-file").disabled = !$("file-input").files[0];
    $("btn-sample").disabled = false;
  }
}

function renderError(err, fromFile) {
  const code = err.code || "ERROR";
  $("error-code").textContent = code;
  $("error-message").textContent = err.message || "";
  $("error-tip").textContent = ERROR_TIPS[code] || "";
  $("error-tip").hidden = !ERROR_TIPS[code];
  $("file-chip").classList.toggle("is-error", fromFile && code !== "NETWORK" && code !== "INTERNAL_ERROR");
}

// -- result ------------------------------------------------------------------------------------

function renderResult(res) {
  lastResponse = res;
  $("file-chip").classList.remove("is-error");
  const unit = res.unit === "same as input" ? "" : res.unit;
  const u = unit ? ` ${unit}` : "";
  const loads = res.forecast.map((p) => p.load);
  const actuals = res.actuals || {};
  const hasActual = Object.keys(actuals).length > 0;

  // header
  const first = res.forecast[0]?.timestamp, last = res.forecast.at(-1)?.timestamp;
  $("result-title").textContent = first ? `Dự báo ${longLabel(first)} → ${longLabel(last)}` : "Dự báo 24 giờ tới";
  const meta = [];
  if (res.source === "file" && res.input) {
    meta.push(`File ${res.input.file}`, `cột thời gian “${res.input.time_col}”`, `cột phụ tải “${res.input.value_col}”`,
      `${res.input.history_hours} giờ từ ${dateLabel(res.input.history_start)}`);
  } else if (res.source === "sample_data") {
    meta.push("Dữ liệu mẫu (phụ tải VN 2021)", `kết thúc ${longLabel(res.history_end)}`);
  }
  meta.push(`đơn vị ${unit || "giống dữ liệu gửi lên"}`);
  $("result-meta").textContent = meta.join(" · ");

  // warnings
  $("warnings").replaceChildren(...(res.warnings || []).map((w) => {
    const li = el("li");
    const text = el("span");
    text.append(el("span", "warn-code", w.code), document.createTextNode(w.message));
    li.append(icon("warning"), text);
    return li;
  }));

  // KPI tiles
  const peak = loads.indexOf(Math.max(...loads));
  const low = loads.indexOf(Math.min(...loads));
  const avg = loads.reduce((a, b) => a + b, 0) / loads.length;
  const when = (i) => shortLabel(res.forecast[i].timestamp) ?? `giờ thứ ${i + 1}`;
  const tiles = [
    ["Cao điểm", fmt(loads[peak]) + u, when(peak)],
    ["Thấp điểm", fmt(loads[low]) + u, when(low)],
    ["Trung bình", fmt(avg) + u, "24 giờ tới"],
  ];
  if (res.mape != null) {
    tiles.push(["Sai số so với thực tế", `${fmt(res.mape, 2)}%`, `MAPE trên ${Object.keys(actuals).length} giờ`, true]);
  }
  $("kpis").replaceChildren(...tiles.map(([label, value, note, accent]) => {
    const card = el("article", "kpi");
    card.append(el("span", "kpi-label", label), el("span", `kpi-value${accent ? " accent" : ""}`, value),
      el("span", "kpi-note", note));
    return card;
  }));

  $("chart-title").textContent = unit ? `Phụ tải theo giờ (${unit})` : "Phụ tải theo giờ";
  $("legend-actual").hidden = !hasActual;
  renderChart(res);
  renderTable(res, actuals, hasActual, peak);
}

// Chart.js plugin: shaded forecast region and a "Bây giờ" marker at the last observed hour.
const nowMarker = {
  id: "nowMarker",
  beforeDatasetsDraw(c, _args, opts) {
    if (opts.index == null) return;
    const { ctx, chartArea: a } = c;
    const x = c.scales.x.getPixelForValue(opts.index);
    ctx.save();
    ctx.fillStyle = opts.region;
    ctx.fillRect(x, a.top, a.right - x, a.bottom - a.top);
    ctx.restore();
  },
  afterDatasetsDraw(c, _args, opts) {
    if (opts.index == null) return;
    const { ctx, chartArea: a } = c;
    const x = c.scales.x.getPixelForValue(opts.index);
    ctx.save();
    ctx.strokeStyle = opts.line;
    ctx.lineWidth = 1.25;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(x, a.top);
    ctx.lineTo(x, a.bottom);
    ctx.stroke();
    ctx.setLineDash([]);
    const text = "Bây giờ", w = 56, h = 18, y = a.top + 4;
    ctx.fillStyle = opts.boxFill;
    ctx.strokeStyle = opts.boxStroke;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.roundRect(x - w / 2, y, w, h, 4);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = opts.text;
    ctx.font = `500 11px ${cssVar("--font-body")}`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(text, x, y + h / 2 + 0.5);
    ctx.restore();
  },
};

function renderChart(res) {
  const box = document.querySelector(".chart-box");
  if (typeof Chart === "undefined") {
    box.replaceChildren(el("p", "chart-fallback body-sm muted",
      "Không tải được Chart.js (cần Internet để vẽ biểu đồ). Bảng số liệu vẫn ở bên dưới."));
    return;
  }
  const unit = res.unit === "same as input" ? "" : res.unit;
  const actuals = res.actuals || {};
  const hist = res.history || [];
  const fc = res.forecast;
  const nh = hist.length;
  const labels = [
    ...hist.map((p, i) => shortLabel(p.timestamp) ?? `t-${nh - i}`),
    ...fc.map((p) => shortLabel(p.timestamp) ?? `+${p.step}h`),
  ];
  const nulls = (n) => Array(n).fill(null);
  const color = { history: cssVar("--history"), forecast: cssVar("--forecast"), actual: cssVar("--actual") };
  const datasets = [
    { label: "Lịch sử", data: [...hist.map((p) => p.load), ...nulls(fc.length)],
      borderColor: color.history, backgroundColor: color.history, borderWidth: 2, pointRadius: 0, pointHoverRadius: 3 },
    // starts at the last history point so the two lines join at "Bây giờ"
    { label: "Dự báo", data: [...nulls(Math.max(nh - 1, 0)), ...(nh ? [hist[nh - 1].load] : []), ...fc.map((p) => p.load)],
      borderColor: color.forecast, backgroundColor: color.forecast, borderWidth: 2.25, borderDash: [5, 4],
      pointRadius: (c) => (c.dataIndex < nh ? 0 : 2.5), pointHoverRadius: 4 },
  ];
  if (Object.keys(actuals).length) {
    datasets.push({ label: "Thực tế", data: [...nulls(nh), ...fc.map((p) => actuals[p.timestamp] ?? null)],
      borderColor: color.actual, backgroundColor: color.actual, borderWidth: 1.75, pointRadius: 0, pointHoverRadius: 3 });
  }

  const muted = cssVar("--muted");
  Chart.defaults.font.family = cssVar("--font-body");
  Chart.defaults.font.size = 11;
  Chart.defaults.color = muted;

  if (chart) chart.destroy();
  if (!box.querySelector("canvas")) {
    box.replaceChildren(Object.assign(document.createElement("canvas"), { id: "chart" }));
  }
  chart = new Chart(box.querySelector("canvas"), {
    type: "line",
    data: { labels, datasets },
    plugins: [nowMarker],
    options: {
      responsive: true, maintainAspectRatio: false, animation: false, spanGaps: false,
      interaction: { mode: "index", intersect: false },
      layout: { padding: { top: 4 } },
      scales: {
        x: {
          grid: { display: false },
          border: { color: cssVar("--outline") },
          ticks: {
            autoSkip: false, maxRotation: 0, color: muted,
            // a tick every 12 h (00:00, 12:00); on narrow charts only the date at 00:00.
            // Without timestamps: every 12th (or 24th) point.
            callback(_, i) {
              const l = labels[i], narrow = this.chart.width < 640;
              if (!/:/.test(l)) return i % (narrow ? 24 : 12) === 0 ? l : null;
              if (/\s00:00$/.test(l)) return narrow ? l.split(" ")[0] : l;
              return !narrow && /\s12:00$/.test(l) ? l : null;
            },
          },
        },
        y: {
          grid: { color: cssVar("--chart-grid") },
          border: { display: false },
          ticks: { color: muted, maxTicksLimit: 6, callback: (v) => fmt(v, 0) },
        },
      },
      plugins: {
        legend: { display: false }, // HTML legend above the chart
        nowMarker: {
          index: nh ? nh - 1 : null,
          region: cssVar("--chart-region"), line: cssVar("--chart-divider"),
          boxFill: cssVar("--surface"), boxStroke: cssVar("--outline"), text: cssVar("--text"),
        },
        tooltip: {
          backgroundColor: cssVar("--surface"), titleColor: cssVar("--text"), bodyColor: cssVar("--text"),
          borderColor: cssVar("--border"), borderWidth: 1, padding: 10, boxPadding: 4, usePointStyle: true,
          callbacks: {
            label: (c) => (c.parsed.y == null || (c.datasetIndex === 1 && c.dataIndex < nh)
              ? null : `${c.dataset.label}: ${fmt(c.parsed.y)}${unit ? " " + unit : ""}`),
          },
        },
      },
    },
  });
}

function renderTable(res, actuals, hasActual, peak) {
  const head = [["Giờ"], ["Thời điểm"], ["Dự báo", "num"]];
  if (hasActual) head.push(["Thực tế", "num"], ["Sai số", "num"]);
  $("table-head").replaceChildren(...head.map(([text, cls]) => {
    const th = el("th", cls, text);
    th.scope = "col";
    return th;
  }));
  $("table-body").replaceChildren(...res.forecast.map((p, i) => {
    const tr = el("tr", i === peak ? "peak" : "");
    tr.append(el("td", "", pad(p.step)), el("td", "", shortLabel(p.timestamp) ?? "–"), el("td", "num", fmt(p.load)));
    if (hasActual) {
      const actual = actuals[p.timestamp];
      tr.append(el("td", "num", fmt(actual)));
      if (actual) {
        const err = (p.load - actual) / actual * 100;
        tr.append(el("td", `num ${err >= 0 ? "pos" : "neg"}`, signedPct(err)));
      } else {
        tr.append(el("td", "num", "–"));
      }
    }
    return tr;
  }));
}

// -- downloads ---------------------------------------------------------------------------------

function download(name, text, type) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = Object.assign(document.createElement("a"), { href: url, download: name });
  a.click();
  URL.revokeObjectURL(url);
}

function setupDownloads() {
  $("dl-json").addEventListener("click", () => {
    if (lastResponse) download("load_forecast.json", JSON.stringify(lastResponse, null, 2), "application/json");
  });
  $("dl-csv").addEventListener("click", () => {
    if (!lastResponse) return;
    const actuals = lastResponse.actuals || {};
    const hasActual = Object.keys(actuals).length > 0;
    const rows = [["step", "timestamp", "forecast", ...(hasActual ? ["actual"] : [])].join(",")];
    for (const p of lastResponse.forecast) {
      rows.push([p.step, p.timestamp ?? "", p.load, ...(hasActual ? [actuals[p.timestamp] ?? ""] : [])].join(","));
    }
    download("load_forecast.csv", "﻿" + rows.join("\n"), "text/csv"); // BOM: Excel opens UTF-8 correctly
  });
}

// -- start -------------------------------------------------------------------------------------

document.addEventListener("DOMContentLoaded", () => {
  setupTheme();
  loadInfo();
  setupDropzone();
  setupDownloads();
  $("forecast-form").addEventListener("submit", (e) => { e.preventDefault(); runForecast(true); });
  $("btn-sample").addEventListener("click", () => runForecast(false));
  if (location.hash === "#sample") runForecast(false); // demo link: open /#sample to forecast at once
});
