"use strict";

const apiVersion = "20261214.4";
const restartMessage = "页面和后台版本不一致。请在「连接设置」退出应用，关闭其他标签页，再双击更新后的 start.cmd。";
const byId = (id) => document.getElementById(id);
const settings = {
  index: "000300.SH", day: "", coverage: "", capital: 100000000, rounded: false,
  basket: "", lookback: null, view: null, report: null, reportRequest: 0,
};
const upload = { kind: "", basket: "", revision: null, file: null, token: null, request: 0 };
const ddbProgress = { job: null, offset: 0, request: 0 };
const ddbJobKey = "index-tracking-ddb-job";
const kinds = { weights: "指数权重", holdings: "实盘持仓", blacklist: "黑名单", trades: "实盘流水" };
const formatters = new Map();
function format(value, digits = 0) {
  if (value == null) return "—";
  if (!formatters.has(digits)) formatters.set(digits, new Intl.NumberFormat("zh-CN", {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
  }));
  return formatters.get(digits).format(value);
}
const pct = (value, digits = 2) => value == null ? "—" : format(value * 100, digits) + "%";
const signed = (value, digits = 2) => (value > 0 ? "+" : "") + format(value, digits);

async function api(path, body) {
  const options = {};
  if (body) {
    options.method = "POST";
    options.headers = { "X-Tracking-Request": "1" };
    if (body instanceof FormData) options.body = body;
    else {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
  }
  const response = await fetch(path, options).catch(() => {
    throw new Error("无法连接本机后台，请确认应用仍在运行，必要时重开 start.cmd。");
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    if (path === "/api/drawdown" && [404, 405].includes(response.status)) {
      throw new Error("当前后台未加载极端回撤接口。请退出应用后，用更新后的 start.cmd 重开。");
    }
    throw new Error(data?.error || `接口未返回有效数据（HTTP ${response.status}），请核对后台版本并重启应用。`);
  }
  if (path.startsWith("/api/dashboard?") || path === "/api/drawdown") {
    if (data.api_version !== apiVersion) {
      const warning = byId("version-warning");
      if (warning) {
        warning.hidden = false;
        warning.textContent = restartMessage;
      }
      throw new Error(restartMessage);
    }
    if (path === "/api/drawdown" && (!Array.isArray(data.missing) || !Array.isArray(data.windows))) {
      throw new Error("极端回撤接口缺少指数缺口或窗口数据，请核对后台版本。");
    }
  }
  return data;
}

function text(id, value) {
  byId(id).textContent = value;
}

function status(id, message, error = false) {
  text(id, message);
  byId(id).classList.toggle("error", error);
}

function tableRows(id, values, empty, width) {
  const target = byId(id);
  target.replaceChildren();
  if (!values.length) {
    const row = target.insertRow();
    const cell = row.insertCell();
    cell.colSpan = width;
    cell.textContent = empty;
    cell.className = "muted";
    return;
  }
  const fragment = document.createDocumentFragment();
  for (const valuesForRow of values) {
    const row = document.createElement("tr");
    for (const value of valuesForRow) {
      const cell = row.insertCell();
      if (typeof value === "object" && value !== null) {
        const main = document.createElement("span");
        main.className = value.className || "";
        main.textContent = value.text;
        cell.append(main);
        if (value.detail) {
          const detail = document.createElement("small");
          detail.textContent = value.detail;
          cell.append(detail);
        }
        if (value.action) {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "outline";
          button.textContent = value.text;
          button.addEventListener("click", value.action);
          main.replaceWith(button);
        }
      } else cell.textContent = value ?? "—";
    }
    fragment.append(row);
  }
  target.append(fragment);
}

function showPanel(panel) {
  for (const nav of document.querySelectorAll("[data-panel]")) {
    const shown = nav.dataset.panel === panel;
    byId(nav.dataset.panel).hidden = !shown;
    if (shown) nav.setAttribute("aria-current", "page");
    else nav.removeAttribute("aria-current");
  }
  byId("opening-audit").hidden = panel === "drawdown" || !settings.report?.opening;
  if (panel === "overview") renderOverview();
  if (panel === "basket") renderBasket();
  if (panel === "imports" && settings.report) renderImports();
  if (panel === "drawdown" && settings.day && !byId("drawdown-end").value) {
    const start = new Date(settings.day + "T00:00:00Z");
    const month = start.getUTCMonth();
    start.setUTCFullYear(start.getUTCFullYear() - 5);
    if (start.getUTCMonth() !== month) start.setUTCDate(0);
    byId("drawdown-start").value = start.toISOString().slice(0, 10);
    byId("drawdown-end").value = settings.day;
  }
  if (panel === "connections") loadConnections();
  else for (const kind of ["ddb", "vpn", "wind"]) byId(kind + "-connection").reset();
}

function showConnectionState(kind, info) {
  if (kind === "ddb") {
    byId("ddb-host").value = info.host;
    byId("ddb-port").value = info.port;
    const state = info.source === "explicit" ? "启动参数指定"
      : info.source === "saved" ? "本机配置已生效" : info.configured ? "使用既有配置" : "待配置";
    text("ddb-connection-state", state);
    text("source-status", (info.configured ? "DDB 已配置" : "DDB 待配置") + " · Wind 手动");
  } else if (kind === "vpn") {
    byId("vpn-gateway").value = info.gateway;
    text("vpn-connection-state", info.saved ? "本机已加密保存" : "待保存");
  } else {
    byId("wind-python").value = info.python;
    text("wind-connection-state", info.explicit ? "启动参数指定" : info.saved ? "本机配置已生效" : "使用项目默认值");
  }
}

async function loadConnections() {
  status("connections-status", "");
  try {
    const data = await api("/api/connections");
    for (const kind of ["ddb", "vpn", "wind"]) {
      showConnectionState(kind, data[kind]);
      byId(kind + "-connection-fields").disabled = false;
    }
  } catch (error) {
    status("connections-status", error.message, true);
  }
}

async function saveConnection(event, kind) {
  event.preventDefault();
  const fields = byId(kind + "-connection-fields");
  const password = byId(kind + "-password");
  const account = byId(kind + "-account");
  const feedback = kind + "-connection-feedback";
  const values = { account: account.value, password: password.value };
  if (kind === "ddb") {
    values.host = byId("ddb-host").value.trim();
    values.port = byId("ddb-port").valueAsNumber;
  }
  password.value = "";
  fields.disabled = true;
  status(feedback, "正在加密保存…");
  try {
    const data = await api("/api/connections/" + kind, values);
    account.value = "";
    showConnectionState(kind, data[kind]);
    const message = kind === "vpn" ? "已加密保存。同步 DDB 时可自动使用此配置。"
      : data.ddb.source === "explicit" ? "已加密保存。去掉 --ddb-profile 并重启后使用该设置。"
        : "已加密保存。下次同步 DDB 时生效。";
    status(feedback, message);
  } catch (error) {
    status(feedback, error.message, true);
  } finally {
    values.password = "";
    values.account = "";
    fields.disabled = false;
  }
}

async function saveWindPython(event) {
  event.preventDefault();
  const fields = byId("wind-connection-fields");
  const feedback = "wind-connection-feedback";
  const python = byId("wind-python").value;
  fields.disabled = true;
  try {
    const data = await api("/api/connections/wind", { python });
    showConnectionState("wind", data.wind);
    status(feedback, data.wind.explicit ? "已保存，重启并去掉 --wind-python 后使用该设置。"
      : "已保存，下一次手动请求 Wind 时生效。");
  } catch (error) {
    status(feedback, error.message, true);
  } finally {
    fields.disabled = false;
  }
}

function currentView() {
  if (!settings.report?.actual) return "history";
  return settings.view || (settings.report?.actual.samples > 0 ? "actual" : "history");
}

function viewRows() {
  if (!settings.report) return [];
  return settings.report[currentView()]?.daily || [];
}

function renderChart() {
  const rows = viewRows();
  let end = rows.length;
  while (end > 0 && rows[end - 1].active == null) end -= 1;
  const selected = [];
  for (let i = end - 1; i >= 0; i -= 1) {
    if (rows[i].active == null) break;
    selected.unshift(rows[i]);
  }
  byId("chart-empty").hidden = selected.length > 0;
  if (!selected.length) {
    byId("chart-empty").querySelector("p").textContent = currentView() === "history"
      ? settings.report?.history.issue || "导入日终持仓并同步历史行情后显示固定权重回放。"
      : settings.report?.holdings ? "等待至少两个相邻完整估值日。" : "导入日终持仓并同步行情后显示收益曲线。";
  }
  byId("chart").hidden = !selected.length;
  byId("legend").hidden = !selected.length;
  return selected;
}

function drawChart() {
  const daily = renderChart();
  const canvas = byId("chart");
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!daily.length || !width || !height) return;
  const pixelRatio = window.devicePixelRatio || 1;
  canvas.width = width * pixelRatio;
  canvas.height = height * pixelRatio;
  const ctx = canvas.getContext("2d");
  ctx.scale(pixelRatio, pixelRatio);
  let fund = 1;
  let index = 1;
  const series = [[0, 0]];
  for (const day of daily) {
    fund *= 1 + day.portfolio;
    index *= 1 + day.benchmark;
    series.push([fund - 1, index - 1]);
  }
  const range = series.flat();
  const max = Math.max(.001, ...range);
  const min = Math.min(-.001, ...range);
  const offset = 52;
  const right = width - 15;
  const bottom = height - 28;
  const x = (i) => offset + (right - offset) * i / daily.length;
  const y = (value) => bottom - (bottom - 12) * (value - min) / (max - min);
  ctx.font = '12px "Segoe UI", sans-serif';
  ctx.strokeStyle = "#d7e1e7";
  ctx.fillStyle = "#526777";
  ctx.textAlign = "right";
  for (let i = 0; i <= 4; i += 1) {
    const value = min + (max - min) * i / 4;
    const plotY = y(value);
    ctx.fillText(pct(value), offset - 7, plotY + 4);
    ctx.beginPath();
    ctx.moveTo(offset, plotY);
    ctx.lineTo(right, plotY);
    ctx.stroke();
  }
  ctx.textAlign = "left";
  ctx.fillText("起点", offset, height - 7);
  ctx.textAlign = "right";
  ctx.fillText(daily[daily.length - 1].day, right, height - 7);
  for (const [column, color, dash] of [[1, "#60768f", [5, 4]], [0, "#08685d", []]]) {
    ctx.setLineDash(dash);
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.4;
    ctx.beginPath();
    series.forEach((point, i) => i ? ctx.lineTo(x(i), y(point[column])) : ctx.moveTo(x(0), y(point[column])));
    ctx.stroke();
  }
  const latest = series[series.length - 1];
  canvas.setAttribute("aria-label", "截至 " + daily[daily.length - 1].day + "，组合收益 "
    + pct(latest[0]) + "，基准指数收益 " + pct(latest[1]));
}

function valuationStatus(row, historical) {
  if (row.quality === "缺口") return { text: "缺口", detail: row.issues.join("；"), className: "tag" };
  const basis = historical ? "采用固定权重和历史收盘价计算" : row.calculation || "采用持仓和收盘价计算";
  const detail = row.quality === "基准" ? [basis, ...row.issues].join("；") : row.issues.join("；") || basis;
  return { text: "完成", detail };
}

function renderOpening(audit) {
  byId("opening-audit").hidden = !audit || !byId("drawdown").hidden;
  if (!audit) return;
  const rows = audit.excluded;
  const missing = rows.filter(row => row.value == null).length;
  const total = rows.reduce((sum, row) => sum + (row.value || 0), 0);
  text("opening-summary", `首仓核对 · ${audit.day} · ${audit.applied ? "原计划" : "账面正持仓"} ${audit.original} 只`
    + (audit.effective ? ` · 黑名单命中 ${rows.length} 只 · 剩余 ${audit.remaining} 只` : " · 首仓日无生效黑名单")
    + (rows.length ? ` · 已估剔除市值 ${format(missing === rows.length ? null : total, 2)} 元` + (missing ? `（另有 ${missing} 只缺价）` : "") : ""));
  text("opening-note", (audit.effective ? `名单生效日 ${audit.effective}。历史回放剔除命中股，保留其他股数。` : "按账面首仓计算。")
    + (audit.plan ? "" : " 普通持仓和旧版首仓仅能核对已入账证券，无法还原早期已剔除项。实盘记录不变。")
    + " 优先用首仓日收盘价，缺价时取窗口末日收盘，价格日见表。");
  tableRows("opening-excluded", rows.map(row => [row.symbol, row.name, format(row.quantity),
    row.price_day, format(row.close, 3), format(row.value, 2)]), "没有可列示的剔除记录", 6);
}

function renderGaps(metric) {
  if (!metric || !byId("sample-gaps").open) return;
  tableRows("gap-rows", metric.daily.filter(row => row.active == null || row.zero_return?.length || row.carried?.length).map(row => [row.day,
    row.active != null ? "估算" : [row.portfolio == null && "组合缺失", row.benchmark == null && "指数缺失"].filter(Boolean).join("、"),
    pct(row.missing_weight, 4), row.issues.join("；") || "前一交易日无可比基准", [...(row.missing || []), ...(row.zero_return || []), ...(row.carried || [])].slice(0, 10).join("、") || "—"]),
    metric.issue || "暂无缺口", 5);
}

byId("sample-gaps").addEventListener("toggle", () => renderGaps(settings.report?.[currentView()]));
byId("replay-weights").addEventListener("toggle", event => {
  if (event.currentTarget.open) renderOverview();
});

function renderOverview() {
  const data = settings.report;
  if (!data) return;
  const view = currentView();
  const historical = view === "history";
  const metric = data[view] || { daily: [], samples: 0, days: 0 };
  for (const option of document.querySelectorAll("[data-view]")) {
    option.disabled = option.dataset.view === "actual" && !data.actual;
    option.setAttribute("aria-pressed", String(option.dataset.view === view));
  }
  const replayWeights = historical ? metric.weights || [] : [];
  byId("replay-weights").hidden = !replayWeights.length;
  if (replayWeights.length && byId("replay-weights").open) {
    const weights = replayWeights.map(([code, weight]) => [code, pct(weight, 4)]);
    if (metric.cash_weight != null) weights.push(["现金", pct(metric.cash_weight, 4)]);
    tableRows("replay-weight-rows", weights, "", 2);
  }
  text("metric-te", pct(metric.te));
  text("metric-excess", signed(metric.excess == null ? null : metric.excess * 100));
  text("metric-index", pct(metric.index_return));
  text("metric-fund", pct(metric.portfolio_return));
  text("metric-fund-label", historical ? "模拟组合累计收益" : "实盘累计收益");
  text("metric-status", metric.samples + "/" + metric.days + " 个同日样本");
  const gaps = metric.days - metric.samples;
  const estimated = metric.daily.filter(row => row.active != null && (row.zero_return?.length || row.carried?.length)).length;
  byId("sample-gaps").hidden = !gaps && !estimated;
  const maxMissing = Math.max(0, ...metric.daily.map(row => row.missing_weight || 0));
  text("gap-summary", `不可比 ${gaps} 日 · 缺价估算 ${estimated} 日`
    + (maxMissing ? ` · 最高缺价权重 ${pct(maxMissing, 4)}（须低于 3%）` : "")
    + " · 查看日期、证券及原因");
  if (gaps || estimated) renderGaps(metric);
  const indexGaps = metric.index_gaps?.length || 0;
  const fundGaps = metric.fund_gaps?.length || 0;
  text("metric-index-note", indexGaps ? "待补 " + indexGaps + " 个指数收益日" : data.benchmark);
  const notes = [];
  if (fundGaps) notes.push("待补 " + fundGaps + " 个组合收益日");
  if (metric.zero_days) notes.push(metric.zero_days + " 日含无前收零收益估算");
  if (metric.carry_days) notes.push(metric.carry_days + " 日沿用前收盘");
  text("metric-fund-note", notes.join(" · "));
  const latestDay = data.daily[data.daily.length - 1];
  const batchStatus = latestDay && latestDay.issues.length
    ? " · " + latestDay.day + " " + latestDay.issues[0] : "";
  text("overview-note", historical
    ? data.benchmark + " · " + data.lookback + " 自然日" + (metric.start ? " · " + metric.start + " 至 " + metric.end : "")
      + (metric.position_day ? " · 持仓 " + metric.position_day : "")
      + (metric.quote_day ? " · 权重估值 " + metric.quote_day : "")
      + (metric.anchor_carried?.length ? " · 权重含 " + metric.anchor_carried.length + " 只证券前收盘" : "")
      + (replayWeights.length ? " · " + (metric.cash_weight == null ? "股票市值归一化" : "现金权重 " + pct(metric.cash_weight)) : "")
      + (metric.issue ? " · " + metric.issue : "")
      + (!data.actual ? " · 后台仍是旧版，请退出应用后重新启动。" : "")
    : data.benchmark + " · " + data.lookback + " 自然日 · "
      + (metric.first_day || metric.start) + " 至 " + metric.end
      + batchStatus);
  text("chart-heading", metric.samples < metric.days ? "最近连续区间的累计收益"
    : historical ? "固定权重组合与指数累计收益" : "实盘与指数累计收益");
  text("daily-heading", historical ? "历史模拟日收益" : "每日估值");
  const daily = !historical && !metric.daily.length ? data.daily : metric.daily;
  tableRows("daily-rows", daily.slice(-30).reverse().map(row => [
    row.day, row.equity == null ? "—" : "¥" + format(row.equity, 2),
    pct(row.portfolio), pct(row.benchmark), signed(row.active == null ? null : row.active * 10000, 1) + (row.active == null ? "" : " bp"),
    valuationStatus(row, historical),
  ]), "暂无估值记录", 6);
  drawChart();
}

function renderBasket() {
  if (!settings.report) return;
  const { basket, weights, blacklist, holdings } = settings.report;
  text("basket-note", [
    weights ? "权重 " + weights.day : "待导入指数权重",
    blacklist ? "限买 " + blacklist.count + " 只" : "待导入黑名单",
    holdings ? "持仓 " + holdings.day : "按空仓试算",
    basket.live_count ? "含当日实时价 " + basket.live_count + " 只" : "收盘参考 " + (basket.price_day || "待补"),
  ].join(" · "));
  const summary = "已算待买额 ¥" + format(basket.buy_amount, 2)
    + " · 限买存量 " + (basket.reserved == null ? "待估值" : "¥" + format(basket.reserved, 2))
    + " · 缺价格 " + basket.price_missing + " 只"
    + (settings.rounded ? " · 取整尾差 ¥" + format(basket.round_tail, 2) : "")
    + (basket.notional_below_reserved ? " · 保留仓位已超过名义本金" : "")
    + (basket.locked_missing.length ? " · 限买存量缺价，暂缓分配" : "");
  text("basket-summary", summary);
  const filter = byId("basket-filter").value;
  const query = byId("basket-search").value.trim().toLowerCase();
  const rows = basket.rows.filter(row =>
    (!query || row.symbol.toLowerCase().includes(query) || row.name.toLowerCase().includes(query))
    && (filter === "all" || filter === "blocked" && row.blocked
      || filter === "buy" && row.buy > 0 || filter === "missing" && row.price == null)
  );
  tableRows("basket-rows", rows.map(row => [
    { text: row.name || row.symbol, detail: row.name ? row.symbol : "" },
    pct(row.weight, 3), pct(row.allocation, 3), { text: format(row.price, 2), detail: row.price_source ? row.price_day + " " + row.price_source.split(" ")[0] : "" },
    { text: format(row.held), detail: row.opening == null ? "" : "建仓参考 " + format(row.opening, 2) + " · " + row.opening_source },
    format(row.target, row.blocked ? 0 : 2),
    { text: format(row.buy, settings.rounded || !row.buy ? 0 : 2), className: row.buy > 0 ? "number-positive" : "" },
    format(row.amount, 2),
    row.blocked ? { text: "限买 · 保留", detail: row.reason, className: "tag" }
      : row.target == null ? "待估值" : row.difference < 0 ? "超目标 " + format(-row.difference, 2) + " 股"
        : row.buy > 0 ? "可买" : row.difference > 0 ? "不足申报量" : "已到目标",
  ]), "暂无匹配证券", 9);
}

function renderImports() {
  const data = settings.report;
  for (const kind of ["weights", "holdings", "blacklist"]) {
    const item = data[kind];
    text(kind + "-status", item ? item.day + " · " + item.count + " 只"
      + (kind === "blacklist" ? " · 匹配篮子/持仓 " + item.matched + " 只" : "") : "未导入");
  }
  text("trades-status", data.trades_count ? "已录入 " + data.trades_count + " 笔" : "未导入");
  tableRows("import-history", data.imports.map(row => [
    kinds[row.kind], row.day, row.filename, row.count, new Date(row.saved_at).toLocaleString("zh-CN"),
    row.superseded_by ? "已被修正" : { text: "修正", action: () => chooseImport(row.kind, row, data.opening?.plan && data.opening.id === row.id) },
  ]), "暂无导入历史", 6);
}

async function loadReport() {
  drawdownRequest += 1;
  drawdownReport = null;
  byId("drawdown-output").hidden = true;
  byId("drawdown-run").disabled = false;
  status("drawdown-status", "");
  const generation = ++settings.reportRequest;
  const query = new URLSearchParams({
    basket: settings.basket, index: settings.index, day: settings.day,
    notional: String(settings.capital), rounded: settings.rounded ? "1" : "0",
  });
  if (settings.lookback !== null) query.set("lookback", settings.lookback);
  try {
    const data = await api("/api/dashboard?" + query);
    if (generation !== settings.reportRequest) return;
    settings.report = data;
    for (const id of ["overview", "basket", "imports"]) byId(id).inert = false;
    renderOpening(data.opening);
    settings.index = data.benchmark;
    settings.basket = data.basket_id;
    settings.lookback = data.lookback;
    settings.day = data.as_of;
    settings.coverage = data.coverage;
    byId("as-of").value = data.as_of;
    byId("as-of").max = data.today;
    byId("lookback").value = data.lookback;
    byId("benchmark").value = data.benchmark;
    byId("active-basket").replaceChildren(...data.baskets.map(basket =>
      new Option(basket.name, basket.id, false, basket.id === data.basket_id)));
    if (byId("basket-registry-count")) text("basket-registry-count", `当前账簿和篮子（${data.baskets.length} 个）`);
    if (byId("delete-basket")) byId("delete-basket").disabled = !data.can_archive_baskets;
    text("source-status", `后台 ${data.api_version} · ` + (data.ddb_configured ? "DDB 已配置" : "DDB 待配置") + " · Wind 手动");
    if (!byId("drawdown").hidden && !byId("drawdown-end").value) showPanel("drawdown");
    if (!byId("overview").hidden) renderOverview();
    if (!byId("basket").hidden) renderBasket();
    if (!byId("imports").hidden) renderImports();
    if (byId("market-status").textContent === "正在读取所选篮子…") status("market-status", "");
  } catch (error) {
    if (generation === settings.reportRequest) status("market-status", error.message, true);
  }
}

function chooseImport(kind, revision = null, opening = false) {
  if (!settings.report) {
    status("market-status", "正在读取当前篮子，请稍后再导入。");
    return;
  }
  upload.kind = kind;
  upload.basket = settings.basket;
  upload.revision = revision;
  upload.opening = opening;
  byId("opening-date-field").hidden = !opening;
  byId("opening-date").value = revision?.day || settings.day;
  byId("opening-date").max = settings.report.today;
  upload.file = null;
  upload.token = null;
  upload.request += 1;
  byId("excel").value = "";
  byId("sheet").replaceChildren();
  byId("unit").value = "auto";
  byId("unit-field").hidden = kind !== "weights";
  byId("sheet-field").hidden = true;
  byId("confirm-import").reset();
  byId("confirm-import").hidden = true;
  byId("preview-table").hidden = true;
  byId("review-warnings").hidden = true;
  byId("detected").hidden = true;
  text("upload-title", opening ? "导入首仓计划" : (revision ? "修正" : "导入") + kinds[kind]);
  const basket = settings.report?.baskets.find(item => item.id === settings.basket);
  text("upload-context", (basket?.name || "默认篮子") + (revision ? " · 替换 " + revision.filename : " · 检查预览后确认保存"));
  text("file-label", "选择或拖入 Excel 文件");
  status("upload-status", "仅选择本项目授权的文件。");
  byId("upload-dialog").showModal();
}

async function showPreview(file = upload.file, sheet = byId("sheet").value) {
  if (!file) return;
  upload.file = file;
  upload.token = null;
  const generation = ++upload.request;
  const form = new FormData();
  form.append("file", file);
  form.append("kind", upload.kind);
  form.append("basket", upload.basket);
  if (upload.opening) {
    const day = byId("opening-date").value;
    if (!day) {
      status("upload-status", "请先选择首仓日期", true);
      return;
    }
    form.append("opening", day);
  }
  if (upload.revision) form.append("replace_id", upload.revision.id);
  form.append("unit", byId("unit").value);
  if (sheet) form.append("sheet", sheet);
  text("file-label", file.name);
  status("upload-status", "正在读取 Excel…");
  byId("confirm-import").hidden = true;
  byId("preview-table").hidden = true;
  byId("review-warnings").hidden = true;
  byId("detected").hidden = true;
  try {
    const data = await api("/api/import/preview", form);
    if (generation !== upload.request) return;
    upload.token = data.token;
    byId("sheet").replaceChildren(...data.sheets.map(name => new Option(name, name, false, name === data.sheet)));
    byId("sheet-field").hidden = !data.sheets.length;
    const issues = [...data.errors, ...data.warnings];
    if (data.excluded?.length) issues.push("已剔除 " + data.excluded.join("、"));
    byId("review-warnings").replaceChildren(...issues.map(message => {
      const node = document.createElement("li");
      node.textContent = message;
      return node;
    }));
    byId("review-warnings").hidden = !issues.length;
    const total = data.weight_total == null ? "" : " · 权重合计 " + pct(data.weight_total, 4);
    const headerLine = data.header_line ? " · 表头第 " + data.header_line + " 行" : "";
    status("upload-status", data.errors.length ? "请修正问题后重试" + (data.failed ? " · " + data.failed + " 行有误" : "")
      : "工作表「" + data.sheet + "」" + headerLine + " · " + data.count + " 条有效记录" + total, Boolean(data.errors.length));
    text("detected", "识别列 " + Object.values(data.headers).join(" · "));
    byId("detected").hidden = false;
    const columns = {
      weights: ["证券代码", "证券简称", "权重", "权重日期"],
      holdings: ["证券代码", "证券简称", "股数", "持仓日期"],
      blacklist: ["证券代码", "证券简称", "限买原因"],
      trades: ["证券代码", "成交日", "成交编号", "方向", "股数", "成交价"],
    }[upload.kind];
    const heading = document.createElement("tr");
    for (const label of columns) {
      const header = document.createElement("th");
      header.textContent = label;
      heading.append(header);
    }
    byId("preview-head").replaceChildren(heading);
    tableRows("preview-rows", data.rows.map(row => {
      if (upload.kind === "weights") return [row.symbol, row.name, pct(row.weight, 4), row.date];
      if (upload.kind === "holdings") return [row.symbol, row.name, format(row.quantity), row.date];
      if (upload.kind === "blacklist") return [row.symbol, row.name, row.reason];
      return [row.symbol, row.date, row.trade_id, row.side === "buy" ? "买入" : "卖出", format(row.quantity), format(row.price, 2)];
    }), "空名单", columns.length);
    byId("preview-table").hidden = false;
    byId("import-date-field").hidden = upload.kind === "trades";
    byId("import-date").required = upload.kind !== "trades";
    byId("import-date").readOnly = upload.kind === "holdings" && Boolean(data.date);
    byId("import-date").value = data.date || upload.revision?.day || "";
    byId("import-date").max = upload.kind === "holdings" ? settings.report?.today || "" : "";
    byId("import-benchmark-field").hidden = upload.kind !== "weights";
    byId("import-benchmark").value = data.index || upload.revision?.benchmark || settings.index;
    byId("import-cash").value = upload.revision?.cash ?? "";
    byId("import-cash-field").hidden = upload.kind !== "holdings";
    byId("confirm-import").hidden = !data.token;
  } catch (error) {
    if (generation === upload.request) status("upload-status", error.message, true);
  }
}

async function loadDdbGaps(offset) {
  const job = ddbProgress.job;
  const generation = ++ddbProgress.request;
  try {
    const page = await api(`/api/quotes/ddb/jobs/${job.id}/missing?offset=${offset}`);
    if (generation !== ddbProgress.request) return;
    ddbProgress.offset = page.offset;
    tableRows("ddb-gap-rows", page.rows.map(row => [
      row.symbol + (row.asset === "index" ? "（指数）" : ""), format(row.count),
      row.ranges.map(([start, end]) => start === end ? start : start + " 至 " + end).join("、"),
    ]), "行情已齐全", 3);
    const end = page.offset + page.rows.length;
    text("ddb-gap-page", page.total ? `${page.offset + 1}–${end} / ${page.total} 个标的` : "");
    byId("ddb-gap-prev").disabled = page.offset === 0;
    byId("ddb-gap-next").disabled = end >= page.total;
    byId("ddb-gap-next").dataset.offset = end;
  } catch (error) {
    if (generation === ddbProgress.request) text("ddb-gap-page", error.message);
  }
}

function renderDdbProgress(job) {
  const previous = ddbProgress.job;
  if (previous?.id !== job.id) {
    ddbProgress.offset = 0;
    byId("ddb-gaps").open = false;
  }
  ddbProgress.job = job;
  byId("ddb-progress").hidden = false;
  const wind = job.source === "Wind";
  text("ddb-progress-title", `${job.source || "DDB"} 行情同步 · ${job.basket}`);
  byId("wind-stop").hidden = !wind || !["preparing", "downloading"].includes(job.stage);
  byId("wind-detail").hidden = !wind;
  if (wind) text("wind-detail", `已完成 ${job.completed}/${job.total} 个标的 · 已用 ${job.elapsed} 秒 · ${job.current || "核对缓存"}`
    + (job.failures?.length ? " · " + job.failures.slice(-3).join("；") : ""));
  text("ddb-period", job.start ? `${job.benchmark} · ${job.start} 至 ${job.end}` : job.benchmark);
  const meter = byId("ddb-meter");
  const countsReady = job.expected !== undefined;
  if (countsReady) {
    meter.max = job.expected;
    meter.value = job.covered;
  } else meter.removeAttribute("value");
  const state = job.stage === "preparing" ? "正在核对共享缓存" : job.stage === "downloading" ? "同步中"
    : job.stage === "paused" ? "下载已暂停" : job.stage === "failed" ? "同步中断"
      : job.remaining ? "同步结束，仍有缺项" : "同步完成";
  const counts = countsReady ? `共需 ${format(job.expected)} 条 · 已复用 ${format(job.reused)} 条 · 本次已下载 ${format(job.downloaded)} 条 · 还缺 ${format(job.remaining)} 条` : "";
  status("ddb-counts", counts ? `${state} · ${counts}` : state, job.stage === "failed");
  byId("unlisted-summary").hidden = !job.excluded;
  if (job.excluded) text("unlisted-summary", `尚未上市 · 排除 ${job.excluded} 条 · ` +
    job.unlisted.map(r => `${r.symbol} 上市日 ${r.listed}（排除 ${r.count} 条）`).join("；"));
  const breakdown = job.remaining ? `指数缺 ${format(job.index_missing?.length ?? 0)} 个交易日，${format(job.stocks_missing)} 只股票或 ETF 有缺项。` : "";
  status("ddb-gap-summary", [breakdown, job.error].filter(Boolean).join(" "), Boolean(
    job.stage === "failed" || (["finished", "paused"].includes(job.stage) && job.index_missing?.length)
  ));
  const details = byId("ddb-gaps");
  details.hidden = !job.remaining;
  if (details.open && job.remaining && previous?.remaining !== job.remaining) loadDdbGaps(ddbProgress.offset);
}

async function watchDdb(job, reload = true) {
  renderDdbProgress(job);
  while (job.stage === "preparing" || job.stage === "downloading") {
    await new Promise(resolve => setTimeout(resolve, 800));
    const update = await api(`/api/quotes/ddb/jobs/${job.id}`);
    if (update.source === "Wind" || update.stage !== job.stage || update.downloaded !== job.downloaded) renderDdbProgress(update);
    job = update;
  }
  if (job.source === "Wind") status("market-status", job.error || "", Boolean(job.error));
  if (reload) await loadReport();
  return job;
}

byId("wind-stop")?.addEventListener("click", async () => {
  const job = ddbProgress.job;
  if (job?.source !== "Wind") return;
  try {
    await api(`/api/quotes/wind-history/jobs/${job.id}/stop`, {});
    status("market-status", "正在停止 Wind 补数…");
  } catch (error) { status("market-status", error.message, true); }
});

function marketButtons() {
  return [byId("ddb"), byId("drawdown-sync"), byId("drawdown-wind"), ...document.querySelectorAll("[data-source]")].filter(Boolean);
}

async function resumeDdb() {
  const id = sessionStorage.getItem(ddbJobKey);
  if (!id || !settings.report?.ddb_progress) return;
  const buttons = marketButtons();
  for (const button of buttons) button.disabled = true;
  try {
    await watchDdb(await api(`/api/quotes/ddb/jobs/${encodeURIComponent(id)}`));
  } catch {
    sessionStorage.removeItem(ddbJobKey);
  } finally {
    for (const button of buttons) button.disabled = false;
  }
}

async function sync(source, trigger) {
  if (!settings.report) {
    status("market-status", "正在读取当前篮子，请稍后再同步。");
    return;
  }
  let since = "";
  if (source === "wind-history") {
    since = window.prompt("仅补缺失收盘。请确认起始日期（YYYY-MM-DD）", settings.report.history?.prior_day || settings.report.history?.start || "");
    if (!since) return;
  }
  const buttons = marketButtons();
  for (const button of buttons) button.disabled = true;
  byId("wind").open = false;
  const sourceName = source === "ddb" ? "DDB" : trigger.textContent;
  const basket = settings.basket;
  const lookback = byId("lookback").valueAsNumber;
  status("market-status", source === "ddb" ? "正在同步 DDB，网络不可达时会尝试连接公司数据 VPN…" : "正在请求 " + sourceName + "…");
  try {
    if (source === "ddb" && lookback !== settings.lookback) {
      if (!byId("lookback").reportValidity()) {
        status("market-status", "请填写有效的历史回看天数。", true);
        return;
      }
      await api("/api/coverage", { basket, date: settings.coverage, index: settings.index, lookback });
      if (settings.basket !== basket) return;
      settings.lookback = lookback;
    }
    const payload = { basket, index: settings.index, day: settings.day, lookback: settings.lookback, since };
    if (source === "wind-history" || (source === "ddb" && settings.report.ddb_progress)) {
      const job = await api("/api/quotes/" + source + "/jobs", payload);
      sessionStorage.setItem(ddbJobKey, job.id);
      status("market-status", "");
      await watchDdb(job);
      return;
    }
    const data = await api("/api/quotes/" + source, payload);
    if (settings.basket !== basket) return;
    const missingIndex = data.index_missing?.length || 0;
    status("market-status", sourceName + " · " + data.through + " · 已取 " + data.covered + "/" + data.expected
      + " 条" + (missingIndex ? " · 指数缺 " + missingIndex + " 个交易日，需补齐" : ""), Boolean(missingIndex));
    await loadReport();
  } catch (error) {
    if (settings.basket === basket) status("market-status", error.message, true);
  } finally {
    for (const button of buttons) button.disabled = false;
  }
}

let drawdownReport = null;
let drawdownRequest = 0;

function renderDrawdownSamples() {
  const window = drawdownReport?.windows[Number(byId("drawdown-detail-window").value)];
  if (!window) return;
  renderBins(window.samples, "return");
  renderBins(window.samples, "drawdown");
  tableRows("drawdown-samples", window.samples.map(row => [
    row.entry, format(row.close, 2), row.exit, pct(row.index.return), pct(row.index.drawdown), format(row.exit_close, 2),
  ]), "暂无到期样本", 6);
}

function renderBins(samples, measure) {
  const common = samples.map(row => row.index[measure]);
  const low = Math.min(...common);
  const high = Math.max(...common);
  const width = (high - low) / 8;
  const bins = common.length ? Array.from({length: width ? 8 : 1}, (_, i) => [
    width ? pct(low + width * i, 3) + " 至 " + pct(low + width * (i + 1), 3) : pct(low, 3),
    common.filter(value => !width || Math.min(7, Math.floor((value - low) / width)) === i).length,
  ]) : [];
  tableRows(measure + "-bins", bins, "暂无有效样本", 2);
  const max = Math.max(1, ...bins.flatMap(row => row.slice(1)));
  for (const row of byId(measure + "-bins").rows) {
    for (const cell of Array.from(row.cells).slice(1)) {
      const meter = document.createElement("progress");
      meter.max = max;
      meter.value = Number(cell.textContent);
      meter.setAttribute("aria-hidden", "true");
      cell.prepend(meter);
    }
  }
}

function renderStudyTable(result, measure) {
  const returns = measure === "return";
  const headings = ["窗口", "有效", "未到期", ...(returns ? ["正收益比例"] : []),
    "均值", "最小", ...result.percentiles.map(p => "P" + p), "最大"];
  byId(measure + "-head").replaceChildren(...headings.map(label => {
    const th = document.createElement("th");
    th.textContent = label;
    return th;
  }));
  tableRows(measure + "-summary", result.windows.map(w => {
    const stats = w.index[measure];
    return [w.months + " 月", w.index.count, w.pending, ...(returns ? [pct(w.index.win_rate)] : []),
      pct(stats?.mean), pct(stats?.min), ...result.percentiles.map((_, i) => pct(stats?.quantiles[i])), pct(stats?.max)];
  }), "暂无数据", headings.length);
}

async function indexSync(source, payload) {
  const buttons = marketButtons();
  for (const button of buttons) button.disabled = true;
  try {
    const job = await api("/api/quotes/" + source + "/jobs", {...payload, study_start: payload.start});
    sessionStorage.setItem(ddbJobKey, job.id);
    return await watchDdb(job, false);
  } finally {
    for (const button of buttons) button.disabled = false;
  }
}

async function runDrawdown(event, manualSource = "") {
  event.preventDefault();
  const request = ++drawdownRequest;
  const payload = {
    basket: settings.basket, index: settings.index || byId("benchmark").value, day: settings.day,
    start: byId("drawdown-start").value, end: byId("drawdown-end").value,
    months: byId("drawdown-months").value.trim().split(/[,，\s]+/).map(Number),
    percentiles: byId("drawdown-percentiles").value.trim().split(/[,，\s]+/).filter(Boolean).map(Number),
    threshold: byId("drawdown-threshold").value,
  };
  const button = byId("drawdown-run");
  button.disabled = true;
  byId("drawdown-output").hidden = true;
  status("drawdown-status", "正在检查指数日线…");
  try {
    if (!payload.start) throw new Error("请先选择回看起日");
    if (manualSource) {
      const job = await indexSync(manualSource, payload);
      if (request === drawdownRequest) status("drawdown-status", job.error ||
        `指数已覆盖 ${job.covered}/${job.expected} 日，仍缺 ${job.remaining} 日。`, Boolean(job.error || job.remaining));
      return;
    }
    let result = await api("/api/drawdown", payload);
    if (request !== drawdownRequest) return;
    if (result.calendar_needed || result.missing.length) {
      status("drawdown-status", result.calendar_needed ? "正在通过 DDB 读取历史交易日历…" : `缺 ${result.missing.length} 日指数收盘，正在通过 DDB 补齐…`);
      const job = await indexSync("ddb", payload);
      if (request !== drawdownRequest) return;
      result = await api("/api/drawdown", payload);
      if (request !== drawdownRequest) return;
      if (result.calendar_needed || result.missing.length) {
        status("drawdown-status", [job.error, result.notice, result.missing.slice(0, 5).join("、")].filter(Boolean).join(" "), true);
        return;
      }
    }
    drawdownReport = result;
    status("drawdown-status", `${result.benchmark} · 指数收盘齐全 ${result.expected} 日 · 符合点位 ${result.entries} 日 · 截至 ${result.as_of}`
      + (result.notice ? "。 " + result.notice : ""));
    renderStudyTable(result, "return");
    renderStudyTable(result, "drawdown");
    byId("drawdown-detail-window").replaceChildren(...result.windows.map((window, i) => new Option(window.months + " 个月", i)));
    byId("drawdown-output").hidden = false;
    renderDrawdownSamples();
  } catch (error) {
    if (request === drawdownRequest) {
      byId("drawdown-output").hidden = true;
      status("drawdown-status", error.message, true);
    }
  } finally {
    if (request === drawdownRequest) button.disabled = false;
  }
}

for (const nav of document.querySelectorAll("[data-panel], [data-open-panel]")) {
  nav.addEventListener("click", () => showPanel(nav.dataset.panel || nav.dataset.openPanel));
}
for (const kind of ["ddb", "vpn"]) {
  byId(kind + "-connection").addEventListener("submit", (event) => saveConnection(event, kind));
}
byId("wind-connection").addEventListener("submit", saveWindPython);
for (const button of document.querySelectorAll("[data-view]")) {
  button.addEventListener("click", () => {
    settings.view = button.dataset.view;
    renderOverview();
  });
}
for (const button of document.querySelectorAll("[data-import]")) {
  button.addEventListener("click", () => chooseImport(button.dataset.import));
}
byId("settings").addEventListener("submit", async (event) => {
  event.preventDefault();
  status("market-status", "正在读取所选篮子…");
  try {
    settings.index = byId("benchmark").value;
    settings.day = byId("as-of").value;
    settings.lookback = byId("lookback").valueAsNumber;
    await api("/api/coverage", { basket: settings.basket, date: settings.coverage,
      index: settings.index, lookback: settings.lookback });
    await loadReport();
  } catch (error) {
    status("market-status", error.message, true);
  }
});
function switchBasket(basket) {
  clearTimeout(notionalTimer);
  byId("opening-audit").hidden = true;
  for (const id of ["overview", "basket", "imports"]) byId(id).inert = true;
  settings.basket = basket;
  settings.index = "";
  settings.lookback = null;
  settings.view = null;
  settings.report = null;
  status("market-status", "正在读取所选篮子…");
  return loadReport();
}
byId("active-basket").addEventListener("change", event => switchBasket(event.target.value));
byId("delete-basket")?.addEventListener("click", async event => {
  const basket = settings.report?.baskets.find(item => item.id === settings.basket);
  if (!basket || !window.confirm(`删除「${basket.name}」？该篮子会从列表和跟踪总览移除，原账簿留在本机。`)) return;
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const result = await api("/api/baskets/archive", { basket: basket.id });
    if (settings.basket === basket.id) await switchBasket(result.basket_id);
    else await loadReport();
    status("market-status", `已删除「${basket.name}」。`);
  } catch (error) {
    status("market-status", error.message, true);
  } finally {
    button.disabled = !settings.report?.can_archive_baskets;
  }
});
byId("new-basket").addEventListener("click", () => {
  byId("add-basket").reset();
  status("new-basket-status", "");
  byId("basket-dialog").showModal();
});
byId("add-basket").addEventListener("submit", async event => {
  event.preventDefault();
  const button = byId("create-basket-button");
  button.disabled = true;
  try {
    const basket = await api("/api/baskets", { name: byId("new-basket-name").value, index: byId("new-basket-index").value });
    byId("basket-dialog").close();
    await switchBasket(basket.id);
    showPanel("imports");
  } catch (error) {
    status("new-basket-status", error.message, true);
  } finally {
    button.disabled = false;
  }
});
byId("stop-app").addEventListener("click", async () => {
  if (byId("ddb").disabled) {
    status("stop-status", "请等行情同步结束后退出。", true);
    return;
  }
  try {
    const result = await api("/api/stop", {});
    status("stop-status", result.message);
  } catch (error) {
    status("stop-status", error.message, true);
  }
});
let notionalTimer;
byId("notional").addEventListener("input", () => {
  const value = byId("notional").valueAsNumber;
  if (!Number.isFinite(value) || value < 0) return;
  settings.capital = value * 10000;
  clearTimeout(notionalTimer);
  notionalTimer = setTimeout(loadReport, 230);
});
byId("round").addEventListener("click", () => {
  settings.rounded = !settings.rounded;
  byId("round").setAttribute("aria-pressed", String(settings.rounded));
  text("round", settings.rounded ? "取消取整" : "一键取整");
  loadReport();
});
byId("basket-search").addEventListener("input", renderBasket);
byId("basket-filter").addEventListener("change", renderBasket);
byId("ddb").addEventListener("click", () => sync("ddb", byId("ddb")));
byId("drawdown-form")?.addEventListener("submit", runDrawdown);
byId("drawdown-detail-window")?.addEventListener("change", renderDrawdownSamples);

byId("drawdown-sync").addEventListener("click", event => runDrawdown(event, "ddb"));
byId("drawdown-wind")?.addEventListener("click", event => runDrawdown(event, "wind-history"));
byId("import-opening")?.addEventListener("click", () => chooseImport("holdings", null, true));
byId("import-opening-in-panel")?.addEventListener("click", () => chooseImport("holdings", null, true));
byId("opening-date")?.addEventListener("change", () => showPreview());
byId("ddb-gaps")?.addEventListener("toggle", event => {
  if (event.currentTarget.open && ddbProgress.job?.remaining) loadDdbGaps(ddbProgress.offset);
});
byId("ddb-gap-prev")?.addEventListener("click", () => loadDdbGaps(Math.max(0, ddbProgress.offset - 12)));
byId("ddb-gap-next")?.addEventListener("click", event => loadDdbGaps(Number(event.currentTarget.dataset.offset)));
for (const button of document.querySelectorAll("[data-source]")) {
  button.addEventListener("click", () => sync(button.dataset.source, button));
}
byId("excel").addEventListener("change", (event) => showPreview(event.target.files[0], ""));
byId("sheet").addEventListener("change", () => showPreview());
byId("unit").addEventListener("change", () => showPreview());
const drop = byId("dropzone");
drop.addEventListener("dragover", (event) => { event.preventDefault(); drop.classList.add("is-drag"); });
drop.addEventListener("dragleave", () => drop.classList.remove("is-drag"));
drop.addEventListener("drop", (event) => {
  event.preventDefault();
  drop.classList.remove("is-drag");
  if (event.dataTransfer.files.length === 1) showPreview(event.dataTransfer.files[0], "");
  else status("upload-status", "每次请选择一个 Excel 文件", true);
});
byId("confirm-import").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!upload.token) return;
  byId("confirm-button").disabled = true;
  try {
    const kind = upload.kind;
    const index = byId("import-benchmark").value;
    const result = await api("/api/import/confirm", {
      token: upload.token, kind, basket: upload.basket, date: byId("import-date").value, index, cash: byId("import-cash").value,
    });
    if (kind === "weights") settings.index = index;
    byId("upload-dialog").close();
    status("market-status", kinds[kind] + " · " + result.message);
    await loadReport();
  } catch (error) {
    status("upload-status", error.message, true);
  } finally {
    byId("confirm-button").disabled = false;
  }
});
new ResizeObserver(drawChart).observe(byId("chart"));
if (document.body.hasAttribute("data-manage-browser")) {
  let presence = new EventSource("/api/browser-tab");
  window.addEventListener("pagehide", () => presence.close());
  window.addEventListener("pageshow", event => {
    if (event.persisted) presence = new EventSource("/api/browser-tab");
  });
}
loadReport().then(resumeDdb);
