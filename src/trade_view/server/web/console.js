(() => {
  "use strict";
  const rootPath = document.body?.dataset.rootPath || "";
  const API = rootPath + "/api/v1";
  const consolePath = rootPath + "/console";
  const $ = (id) => document.getElementById(id);
  function updateGtaLink(event) {
    const link = event.target.closest?.("a[data-gta-from],a[data-tariff-from]");
    if (!link) return;
    const source = link.dataset.gtaFrom || link.dataset.tariffFrom;
    const market = source === "ta-code";
    const code = $(source).value.trim();
    const version = $(market ? "ta-version" : "ct-obs-classification").value;
    const target = new URL(rootPath + (link.dataset.tariffFrom ? "/tariffs/" : "/gta/"), location.origin);
    if (/^[0-9]{6}$/.test(code)) target.searchParams.set("hs_code", code);
    if (/^H[0-6]$/.test(version)) target.searchParams.set("hs_version", version);
    link.href = target.href;
  }
  for (const ev of ["click", "pointerdown", "contextmenu"]) document.addEventListener(ev, updateGtaLink);
  const labels = {
    queued: "排队中", running: "执行中", success: "已完成", partial: "部分完成",
    partial_failed: "部分完成", failed: "失败", cancelled: "已取消", interrupted: "已中断",
    empty: "空返回", verified: "范围已确认", unknown: "尚未确认", unverified: "尚未确认", observed: "仅观察", closed: "休市", repair: "近期复核", missing: "待补采", no_data: "空返回", never: "尚未采集", ok: "正常", skipped: "已跳过", pending: "待执行",
  };
  const pages = {
    ledger: ["数据台账", "看清采集范围、实际覆盖、失败与未确认缺口，再执行增量补齐。"],
    overview: ["服务概览", "了解采集进度、数据覆盖和服务运行状态。"],
    collection: ["股票行情", "同步沪深北 A 股日线，查看本地行情。"],
    jobs: ["任务中心", "查看执行进度、失败明细和中断状态。"],
    data: ["数据浏览", "查询已存储的数据，核对字段、日期与来源。"],
    comtrade: ["全球贸易", "覆盖 UN Comtrade 全部报告国和地区，对照中国海关原表、贸易政策与关税变化。"],
    "hs-catalog": ["HS 目录与商品归类", "浏览商品分类、根据产品描述查找候选编码，并查看对应的贸易数据。"],
    commodities: ["商品观察", "按原始频率查看商品价格、基差和其他指标。历史日期显示 PriceDB 当前保存的修订值。"],
    settings: ["配置与诊断", "检查服务状态、凭据配置与存储位置。"],
  };
  const state = {
    page: "overview", catalog: [], datasets: [], health: null, jobs: [],
    controllers: new Map(), poll: null, toast: null, jobId: null,
    coverage: { offset: 0, limit: 200, total: 0, dataset: null, filters: {}, result: null },
    syncExactParams: null, plan: null, specializedCatalog: [], specializedPlan: null, inventory: null,
    legacyFiles: { offset: 0, limit: 100, total: 0, dataset: "", status: "failed", operation: "scan", runId: null },
    specializedHistory: { offset: 0, limit: 100, total: 0, dataset: "", status: "failed" },
    data: { offset: 0, limit: 50, total: 0, dataset: null, filters: {} },
    commoditySeries: [],
  };

  function node(tag, text, className) {
    const el = document.createElement(tag);
    if (text !== undefined && text !== null) el.textContent = String(text);
    if (className) el.className = className;
    return el;
  }
  function put(id, value) { $(id).textContent = value == null ? "—" : String(value); }
  function number(value) { return value == null ? "—" : new Intl.NumberFormat("zh-CN").format(Number(value) || 0); }
  function date(value) {
    if (!value) return "—";
    return String(value).replace("T", " ").replace(/\.\d+(?:Z)?$/, "").replace(/Z$/, "").slice(0, 19);
  }
  function text(value) {
    if (value == null) return "—";
    return typeof value === "object" ? JSON.stringify(value) : String(value);
  }
  function parsed(value) {
    if (typeof value !== "string") return value || {};
    try { return JSON.parse(value); } catch (_) { return value; }
  }
  function chip(status) {
    const normalized = status === "partial_failed" ? "partial" : status;
    return node("span", labels[status] || status || "未知", `chip ${/^(success|running|queued|partial|failed|cancelled|interrupted|verified|unknown|unverified|observed|empty|closed|repair)$/.test(normalized) ? normalized : "neutral"}`);
  }
  function emptyRow(body, columns, message) {
    body.replaceChildren();
    const tr = node("tr");
    const td = node("td", message, "empty-state");
    td.colSpan = columns;
    tr.append(td); body.append(tr);
  }
  function errorMessage(error) { return error && error.message ? error.message : "请求失败，请检查服务连接。"; }
  function showError(error, id = "global-error") {
    if (error && error.name === "AbortError") return;
    const box = $(id); box.textContent = errorMessage(error); box.hidden = false;
  }
  function toast(message) {
    clearTimeout(state.toast); put("toast", message); $("toast").hidden = false;
    state.toast = setTimeout(() => { $("toast").hidden = true; }, 4500);
  }
  function readKey() { try { return sessionStorage.getItem("tradeview_api_key") || ""; } catch (_) { return ""; } }
  function queryString(params) {
    const q = new URLSearchParams();
    Object.entries(params || {}).forEach(([key, value]) => {
      if (value !== "" && value !== null && value !== undefined) q.set(key, String(value));
    });
    return q.size ? `?${q}` : "";
  }
  async function request(path, options = {}) {
    const { scope, method = "GET", body } = options;
    let controller;
    if (scope) {
      const old = state.controllers.get(scope); if (old) old.abort();
      controller = new AbortController(); state.controllers.set(scope, controller);
    } else controller = new AbortController();
    let timedOut = false;
    const longQuery = /^\/comtrade\/(?:observations|hs-catalog|analysis|china-exports)(?:[/?]|$)/.test(path);
    const timeout = setTimeout(() => { timedOut = true; controller.abort(); }, longQuery ? 185000 : 30000);
    const headers = { Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const key = readKey(); if (key) headers["X-API-Key"] = key;
    try {
      const response = await fetch(`${API}${path}`, {
        method, headers, signal: controller.signal, credentials: "same-origin",
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      let payload;
      try { payload = await response.json(); } catch (_) { throw new Error(`服务返回了非 JSON 响应（HTTP ${response.status}）。`); }
      if (!response.ok || payload.ok === false) {
        const detail = payload.error || payload.detail;
        const message = typeof detail === "string" ? detail : detail && detail.message;
        const suffix = response.status === 401 || response.status === 403 ? " 请检查连接设置中的 API key。" : "";
        const error = new Error((message || `请求失败（HTTP ${response.status}）`) + suffix);
        error.status = response.status;
        throw error;
      }
      if (controller.signal.aborted) throw new DOMException("Request superseded", "AbortError");
      return Object.prototype.hasOwnProperty.call(payload, "data") ? payload.data : payload;
    } catch (error) {
      if (timedOut) throw new Error("请求超时，请检查服务连接或稍后刷新。");
      throw error;
    } finally {
      clearTimeout(timeout);
      if (scope && state.controllers.get(scope) === controller) state.controllers.delete(scope);
    }
  }
  function markUpdated() { put("updated-at", `更新于 ${new Date().toLocaleTimeString("zh-CN", { hour12: false })}`); }
  function setConnection(health) {
    state.health = health;
    const good = ["ok", "healthy", "success"].includes(String(health.status).toLowerCase());
    put("sidebar-status", good ? "服务连接正常" : "服务需要检查");
    $("sidebar-dot").className = `status-dot ${good ? "good" : "bad"}`;
    put("server-version", health.version ? `TradeView Server ${health.version}` : "TradeView Server");
    put("metric-service", good ? "运行正常" : "需要检查");
    $("metric-service").classList.toggle("good", good);
    const worker = health.worker || health.jobs || {};
    const alive = health.worker_alive ?? worker.alive ?? worker.worker_alive;
    put("metric-service-note", alive === false ? "后台执行器异常，请检查服务" : "HTTP API 与后台执行器");
  }
  async function loadCatalog() {
    const response = await request("/collection/catalog", { scope: "catalog" });
    state.catalog = Array.isArray(response) ? response : response.items || response.datasets || [];
    for (const id of ["sync-dataset", "data-dataset", "coverage-dataset"]) {
      const select = $(id); const old = select.value;
      select.replaceChildren(...state.catalog.map((item) => {
        const option = node("option", `${item.label || item.name} · ${item.name}`); option.value = item.name; return option;
      }));
      if (state.catalog.some((item) => item.name === old)) select.value = old;
      else if (["sync-dataset", "coverage-dataset"].includes(id) && state.catalog.some((item) => item.name === "daily")) select.value = "daily";
    }
    renderCatalog(); updateSyncFields(); updateUnits();
    return state.catalog;
  }
  function unitsFor(item) {
    return (item.fields || []).filter((field) => typeof field === "object" && field.unit)
      .map((field) => `${field.name}：${field.unit}`).join("；");
  }
  function renderCatalog() {
    const filter = $("catalog-search").value.trim().toLowerCase();
    const items = state.catalog.filter((item) => `${item.name} ${item.label || ""}`.toLowerCase().includes(filter));
    put("catalog-count", `${items.length} 个接口`);
    const list = $("catalog-list"); list.replaceChildren();
    if (!items.length) { list.append(node("p", "没有匹配的接口。", "empty-state")); return; }
    for (const item of items) {
      const article = node("div", null, "catalog-item");
      const heading = node("div", null, "catalog-item-heading");
      const name = node("div", item.label || item.name, "catalog-name"); name.append(node("code", item.name));
      const button = node("button", "采集", "button secondary small"); button.type = "button";
      button.addEventListener("click", () => { state.syncExactParams = null; state.plan = null; $("plan-card").hidden = true; $("sync-dataset").value = item.name; updateSyncFields(); $("sync-dataset").focus(); });
      heading.append(name, button); article.append(heading);
      article.append(node("p", `主键：${(item.primary_key || []).join(" + ") || "见接口定义"}　·　日期字段：${item.date_field || "无"}`));
      const units = unitsFor(item); if (units) article.append(node("p", `计量单位：${units}`));
      const meta = node("div", null, "catalog-meta");
      meta.append(node("span", "Tushare"));
      if (item.max_rows) meta.append(node("span", `单次上限 ${number(item.max_rows)} 条`));
      if (item.adjustment) meta.append(node("span", item.adjustment === "none" ? "未复权" : `复权：${item.adjustment}`));
      if (item.docs_url) {
        try {
          const url = new URL(item.docs_url);
          if (url.protocol === "https:" && (url.hostname === "tushare.pro" || url.hostname.endsWith(".tushare.pro"))) {
            const link = node("a", "官方定义 ↗"); link.href = url.href; link.target = "_blank"; link.rel = "noopener"; meta.append(link);
          }
        } catch (_) { /* Ignore invalid documentation URLs. */ }
      }
      article.append(meta); list.append(article);
    }
  }
  function updateSyncFields() {
    const profile = $("sync-mode").value;
    const isPipeline = ["market_core", "market_shortline"].includes(profile);
    const item = state.catalog.find((dataset) => dataset.name === $("sync-dataset").value);
    const params = new Set(item ? item.params || [] : []);
    const accepts = (name) => isPipeline ? ["trade_date", "start_date", "end_date", "ts_code"].includes(name) : params.has(name);
    $("sync-field-dataset").hidden = isPipeline;
    $("sync-incremental-options").hidden = profile !== "incremental";
    $("sync-universe-field").hidden = profile !== "incremental" || !item || item.name !== "daily";
    $("sync-plan").hidden = profile !== "incremental";
    put("sync-submit", profile === "incremental" ? "执行增量采集" : isPipeline ? "提交工作流" : "强制重采所选范围");
    $("sync-field-date").hidden = !accepts("trade_date");
    $("sync-field-range").hidden = !accepts("start_date") && !accepts("end_date");
    $("sync-field-symbol").hidden = !accepts("ts_code");
    $("sync-field-exchange").hidden = !accepts("exchange");
    $("sync-field-status").hidden = !accepts("list_status");
    $("sync-exchange").replaceChildren();
    const exchanges = item && item.name === "stock_basic" ? [["", "接口默认"], ["SSE", "上交所 SSE"], ["SZSE", "深交所 SZSE"], ["BSE", "北交所 BSE"]] : [["SSE", "上交所 SSE"], ["SZSE", "深交所 SZSE"]];
    exchanges.forEach(([value, label]) => { const option = node("option", label); option.value = value; $("sync-exchange").append(option); });
    put("sync-description", isPipeline ? profile === "market_shortline" ? "同步基础行情和短线接口，并更新研究用数据。请确保账户具备对应接口权限。" : "同步基础资料、行情、每日指标与复权因子，并更新研究用数据。" : item ? `接口：${item.name}；${item.date_field ? `日期字段 ${item.date_field}` : "基础资料按请求范围保存"}。` : "正在读取接口定义…");
    put("sync-boundary", isPipeline ? "工作流由服务端按依赖执行；每一步保留结果与失败明细。" : item && item.max_rows ? `单次返回达到 ${number(item.max_rows)} 条时会检查截断风险。空响应不会隐式清空历史记录。` : "原始数据与标准化记录分别保存，空响应不会隐式清空历史记录。");
    $("sync-submit").disabled = !isPipeline && !item;
  }
  async function loadStatus() {
    const data = await request("/collection/status", { scope: "status" });
    state.datasets = data.datasets || [];
    const populated = state.datasets.filter((item) => Number(item.rows || item.row_count || 0) > 0);
    put("metric-datasets", number(populated.length));
    put("metric-catalog-note", `已存储 / ${number(state.catalog.length || state.datasets.length)} 个支持的数据集`);
    put("metric-rows", number(state.datasets.reduce((total, item) => total + Number(item.rows || item.row_count || 0), 0)));
    const configured = data.tushare_configured ?? (data.provider && data.provider.configured);
    put("token-readiness", configured ? "Tushare 凭据已配置，可提交采集任务" : "尚未配置 TUSHARE_TOKEN，请先检查服务端环境");
    const list = $("coverage-list"); list.replaceChildren();
    if (!state.datasets.length) list.append(node("p", "尚无采集记录。可在股票行情页更新日线。", "empty-state"));
    const displayItems = [...state.datasets].sort((a, b) => Number(b.rows || 0) - Number(a.rows || 0));
    for (const item of displayItems.slice(0, 8)) {
      const row = node("div", null, "coverage-row");
      const title = node("div", item.label || item.name, "coverage-title"); title.append(node("small", item.name)); title.append(node("span", `已观察：${displayRange(item.min_date, item.max_date)}`, "ledger-mini-range"));
      const count = node("div", number(item.rows || item.row_count || 0), "coverage-number"); count.append(node("small", "条记录"));
      row.append(title, count, chip(item.status || (Number(item.rows) ? "success" : "never"))); list.append(row);
    }
    renderLedgerDatasets();
    return data;
  }
  function jobTitle(job) {
    const titles = {stock_daily_sync: "股票日线同步", comtrade_availability_sync: "全球贸易目录同步"};
    return titles[job.job_type] || job.job_type || job.type || "后台任务";
  }
  function progressCell(job) {
    const td = node("td"); const current = Number(job.progress_current || 0); const total = Number(job.progress_total || 0);
    const track = node("div", null, "progress-track"); const fill = node("span");
    fill.style.width = `${total > 0 ? Math.max(0, Math.min(100, current / total * 100)) : job.status === "success" ? 100 : 0}%`;
    track.append(fill); td.append(track, node("small", total ? `${number(current)} / ${number(total)}` : "未报告总量", "progress-label")); return td;
  }
  function renderJobs(bodyId, jobs, compact) {
    const body = $(bodyId); body.replaceChildren();
    if (!jobs.length) { emptyRow(body, compact ? 5 : 6, "暂无任务记录。提交采集任务后，可在这里查看进度。"); return; }
    for (const job of jobs) {
      const tr = node("tr"); const titleCell = node("td");
      titleCell.append(node("span", jobTitle(job), "cell-title"), node("small", job.job_id, "cell-subtitle mono"));
      const status = node("td"); status.append(chip(job.status)); tr.append(titleCell, status, progressCell(job));
      if (!compact) tr.append(node("td", `成功 ${number(job.success_count || 0)} · 失败 ${number(job.failed_count || 0)}`));
      tr.append(node("td", date(job.created_at)));
      const action = node("td"); const button = node("button", "查看详情", "text-button"); button.type = "button";
      button.addEventListener("click", () => openJob(job.job_id)); action.append(button); tr.append(action); body.append(tr);
    }
  }
  async function loadJobs() {
    const response = await request(`/jobs/query${queryString({ limit: 100 })}`, { scope: "jobs" });
    state.jobs = Array.isArray(response) ? response : response.items || [];
    const active = state.jobs.filter((job) => ["running", "queued"].includes(job.status)).length;
    put("metric-active", number(active)); put("active-jobs", active); $("active-jobs").hidden = active === 0;
    put("metric-active-note", "最近 100 个任务中的排队与执行任务");
    renderJobs("overview-jobs", state.jobs.slice(0, 5), true);
    const filter = $("job-filter").value;
    renderJobs("jobs-table", state.jobs.filter((job) => !filter || (job.status === "partial_failed" ? "partial" : job.status) === filter), false);
    return state.jobs;
  }
  async function loadManifests() {
    const data = await request("/collection/manifests?limit=30", { scope: "manifests" });
    const rows = Array.isArray(data) ? data : data.items || [];
    const body = $("manifest-table"); body.replaceChildren();
    if (!rows.length) { emptyRow(body, 5, "尚无采集记录。每次采集的请求范围和结果会保存在这里。"); return; }
    for (const item of rows) {
      const tr = node("tr"); tr.append(node("td", item.dataset));
      const status = node("td"); status.append(chip(item.status));
      const message = item.error ? (typeof item.error === "string" ? item.error : item.error.message || JSON.stringify(item.error)) : (item.items || []).filter((part) => ["failed", "partial", "partial_failed"].includes(part.status)).length ? "部分分区失败，请查看任务明细" : item.message || "—";
      tr.append(status, node("td", number(item.rows ?? item.row_count)), node("td", date(item.created_at || item.started_at)), node("td", message, "wrap")); body.append(tr);
    }
  }
  function addKV(list, label, value) {
    const div = node("div"); div.append(node("dt", label), node("dd", text(value))); list.append(div);
  }
  async function loadDiagnostics() {
    const [health, config, collection] = await Promise.all([
      request("/system/health", { scope: "diagnostic-health" }),
      request("/system/config-summary", { scope: "diagnostic-config" }),
      request("/collection/status", { scope: "diagnostic-status" }),
    ]);
    setConnection(health);
    const worker = health.worker || health.jobs || {};
    const diagnostics = $("diagnostics"); diagnostics.replaceChildren();
    addKV(diagnostics, "服务版本", health.version || "服务未报告版本");
    addKV(diagnostics, "服务状态", labels[health.status] || health.status);
    addKV(diagnostics, "运行模式", health.mode || "single_user");
    const alive = health.worker_alive ?? worker.alive ?? worker.worker_alive;
    addKV(diagnostics, "任务执行器", alive == null ? "见服务健康响应" : alive ? "运行中" : "未运行");
    addKV(diagnostics, "等待任务", health.queue_size ?? worker.queue_size ?? worker.queued);
    addKV(diagnostics, "Tushare 凭据", collection.tushare_configured ? "已配置（不回显）" : "未配置");
    const databaseOk = health.database_ok ?? worker.database_ok;
    if (databaseOk !== undefined) addKV(diagnostics, "任务状态库", databaseOk ? "可读" : "需要检查");
    const storage = $("storage-values"); storage.replaceChildren();
    const paths = config.paths || config;
    for (const [key, label] of [["data_dir", "数据目录"], ["runtime_dir", "运行目录"], ["jobs_db_path", "任务数据库"], ["outputs_dir", "输出目录"]]) {
      if (paths[key] != null) addKV(storage, label, paths[key]);
    }
    const collectionStorage = collection.storage || {};
    for (const [key, label] of [["root", "采集目录"], ["database", "标准化数据库"], ["canonical", "标准化数据库"], ["raw_dir", "原始快照"], ["raw", "原始快照"], ["metadata", "采集记录库"], ["manifests", "采集记录库"]]) {
      if (collectionStorage[key] != null) addKV(storage, label, collectionStorage[key]);
    }
    if (!storage.children.length) addKV(storage, "存储信息", "当前服务未返回可展示的路径信息");
  }
  function coverageStatus(value, evidence = {}) {
    const raw = String(value || "unknown");
    if (raw === "success") return evidence.complete === true ? "verified" : "unknown";
    return ({ complete: "verified", no_data: "empty", unverified: "unknown", observed: "unknown", missing: "pending", not_requested: "pending" })[raw] || raw;
  }
  function sourceLabel(value) {
    return ({ network: "上游采集", legacy: "旧数据观察", legacy_verified: "旧数据已核验", canonical: "标准数据观察", calendar: "交易日历" })[value] || value || "未确认";
  }
  function metric(container, label, value, status) {
    const div = node("div", null, `ledger-stat ${status || ""}`);
    div.append(node("small", label), node("strong", number(value))); container.append(div);
  }
  function scopeText(params) {
    if (!params) return "—";
    const pieces = [];
    if (params.trade_date) pieces.push(params.trade_date);
    else if (params.start_date || params.end_date) pieces.push(`${params.start_date || "?"} → ${params.end_date || "?"}`);
    if (params.ts_code) pieces.push(params.ts_code);
    for (const field of ["exchange", "list_status", "limit_type", "market", "is_open"]) if (params[field] !== undefined) pieces.push(`${field}=${params[field]}`);
    return pieces.join(" · ") || "参考资料请求范围";
  }
  function displayRange(start, end) { return start || end ? `${start || "未知"} → ${end || "未知"}` : "尚无可确认日期"; }
  function renderLedgerDatasets() {
    const body = $("ledger-datasets"); body.replaceChildren();
    if (!state.datasets.length) { emptyRow(body, 8, "尚未读取数据状态。请刷新后核对。"); return; }
    for (const item of state.datasets) {
      const tr = node("tr"); const name = node("td"); name.append(node("span", item.label || item.name, "cell-title"), node("small", item.name, "cell-subtitle mono"));
      const last = node("td"); last.append(chip(item.status || "never")); if (item.last_attempt || item.last_sync) last.append(node("small", date(item.last_attempt || item.last_sync), "table-date-sub"));
      const firstAttempt = node("td", item.first_recorded_attempt ? date(item.first_recorded_attempt) : Number(item.rows || 0) > 0 ? "未知（旧数据无台账）" : "尚无采集记录");
      const evidence = node("td", `已确认 ${number(item.verified_partitions)} · 失败 ${number(item.failed_partitions)}`);
      evidence.append(node("small", `空返回 ${number(item.empty_partitions)} · 未核验 ${number(item.unverified_partitions)}`, "table-date-sub"));
      tr.append(name, node("td", number(item.rows ?? item.row_count)), node("td", item.min_date || "未观察到日期"), node("td", item.max_date || "未观察到日期"), firstAttempt, evidence, last);
      const action = node("td"); const button = node("button", "核对缺口", "text-button"); button.type = "button";
      button.addEventListener("click", () => { $("coverage-dataset").value = item.name; setCoverageRange(item); queryCoverage(true); });
      action.append(button); tr.append(action); body.append(tr);
    }
  }
  function isoDate(value) {
    if (!value) return "";
    const compact = String(value).slice(0, 10).replace(/-/g, "");
    return /^\d{8}$/.test(compact) ? `${compact.slice(0, 4)}-${compact.slice(4, 6)}-${compact.slice(6, 8)}` : "";
  }
  function setCoverageRange(item) {
    if (item && item.min_date) $("coverage-start").value = isoDate(item.min_date);
    if (!$("coverage-end").value) $("coverage-end").value = localToday();
  }
  function localToday() { const today = new Date(); today.setMinutes(today.getMinutes() - today.getTimezoneOffset()); return today.toISOString().slice(0, 10); }
  async function queryCoverage(reset = false) {
    if (reset) {
      const start = $("coverage-start").value; const end = $("coverage-end").value;
      if (!start || !end) throw new Error("核对台账需要开始和结束日期。");
      if (start > end) throw new Error("结束日期不能早于开始日期。");
      state.coverage.offset = 0;
      state.coverage.dataset = $("coverage-dataset").value;
      state.coverage.filters = { start_date: compactDate(start), end_date: compactDate(end), ts_code: $("coverage-symbol").value.trim().toUpperCase(), status: $("coverage-filter").value };
    }
    const dataset = state.coverage.dataset; if (!dataset) return;
    emptyRow($("coverage-table"), 7, "正在核对逐日采集证据…");
    $("coverage-prev").disabled = true; $("coverage-next").disabled = true;
    const result = await request(`/collection/coverage/${encodeURIComponent(dataset)}${queryString({ ...state.coverage.filters, limit: state.coverage.limit, offset: state.coverage.offset })}`, { scope: "coverage" });
    state.coverage.result = result;
    state.coverage.total = Number(result.total ?? (result.items || []).length);
    const requested = result.requested || state.coverage.filters;
    put("coverage-requested", `${displayRange(requested.start_date || requested.trade_date, requested.end_date || requested.trade_date)} · ${requested.ts_code || "全市场请求范围"}`);
    const observed = result.observed || {};
    put("coverage-observed", `${displayRange(observed.min_date, observed.max_date)} · ${number(observed.rows)} 条已观察记录`);
    put("coverage-count", `${state.coverage.filters.status ? "筛选命中" : "台账"} ${number(state.coverage.total)} 项`);
    const summary = result.summary || {}; const box = $("coverage-summary"); box.replaceChildren();
    for (const [key, label] of [["verified", "范围已确认"], ["failed", "采集失败"], ["empty", "空返回"], ["unknown", "尚未确认"], ["pending", "待采集"], ["closed", "休市"]]) metric(box, label, summary[key], key);
    const warnings = [...(result.warnings || [])];
    if (result.calendar_complete === false) warnings.unshift("交易日历尚不完整：当前不能将未采集日期判断为交易日缺口，请先补齐日历。");
    put("coverage-warning", warnings.join("\n")); $("coverage-warning").hidden = !warnings.length;
    renderCoverageRows();
    const rows = result.items || [];
    const totalNote = result.unfiltered_total !== undefined ? `（原请求范围 ${number(result.unfiltered_total)} 项）` : "";
    put("coverage-page-label", state.coverage.total ? `${number(state.coverage.offset + (rows.length ? 1 : 0))}–${number(state.coverage.offset + rows.length)} / ${number(state.coverage.total)} 项${totalNote}` : `此请求范围未找到匹配状态${totalNote}；不代表全部采集完整`);
    $("coverage-prev").disabled = state.coverage.offset === 0;
    $("coverage-next").disabled = state.coverage.offset + rows.length >= state.coverage.total;
    markUpdated();
  }
  function renderCoverageRows() {
    const result = state.coverage.result || {}; const all = result.items || []; const filter = $("coverage-filter").value;
    const matches = (item) => { const status = coverageStatus(item.status, item); return !filter || (filter === "unknown" ? ["unknown", "pending"].includes(status) : filter === "failed" ? ["failed", "interrupted"].includes(status) : status === filter); };
    const rows = all.filter(matches); const body = $("coverage-table"); body.replaceChildren();
    const strip = $("coverage-calendar"); strip.replaceChildren();
    for (const item of all) {
      const status = coverageStatus(item.status, item); const day = String(item.date || item.trade_date || (item.params || {}).trade_date || "");
      const dot = node("span", day ? day.slice(-2) : "·", `coverage-day ${status}`);
      dot.title = `${day || scopeText(item.params)}：${labels[status] || status}${item.reason ? ` · ${item.reason}` : ""}${item.error ? ` · ${text(item.error)}` : ""}`;
      strip.append(dot);
    }
    if (!rows.length) { emptyRow(body, 7, all.length ? "服务返回的此页没有匹配状态，请重新核对筛选。" : "本请求范围未找到匹配台账；这不代表该范围完整。"); return; }
    for (const item of rows) {
      const status = coverageStatus(item.status, item); const params = item.params || {};
      const range = node("td", item.date || item.trade_date || scopeText(params));
      const code = item.ts_code || params.ts_code; if (code) range.append(node("small", code, "table-date-sub mono"));
      if (params.limit_type || params.market) range.append(node("small", [params.limit_type, params.market].filter(Boolean).join(" · "), "table-date-sub"));
      const statusCell = node("td"); statusCell.append(chip(status));
      const attempts = node("td", date(item.last_attempt)); attempts.append(node("small", `成功：${date(item.last_success)}`, "table-date-sub"));
      const reason = node("td", item.reason || "—", "wrap"); if (item.error) reason.append(node("small", text(item.error), "table-date-sub"));
      const action = node("td");
      if (!["verified", "closed"].includes(status)) {
        const retry = node("button", "按此范围重试", "text-button"); retry.type = "button";
        retry.addEventListener("click", () => {
          const exact = { ...params };
          if (!exact.trade_date && (item.date || item.trade_date)) exact.trade_date = String(item.date || item.trade_date).replace(/-/g, "");
          if (code && !exact.ts_code) exact.ts_code = code;
          selectSyncScope(state.coverage.dataset, exact); previewIncremental().catch(showError);
        }); action.append(retry);
      }
      body.append((() => { const tr = node("tr"); tr.append(range, statusCell, node("td", number(item.rows)), node("td", sourceLabel(item.source)), attempts, reason, action); return tr; })());
    }
  }
  function selectSyncScope(dataset, params, universe = "requested") {
    $("sync-mode").value = "incremental"; $("sync-dataset").value = dataset;
    $("sync-universe").value = universe; updateSyncFields();
    $("sync-symbol").value = params.ts_code || "";
    $("sync-date").value = isoDate(params.trade_date);
    $("sync-start").value = isoDate(params.start_date); $("sync-end").value = isoDate(params.end_date);
    if (params.exchange) $("sync-exchange").value = params.exchange;
    if (params.list_status) $("sync-list-status").value = params.list_status;
    $("stock-advanced").open = true;
    state.syncExactParams = { ...params }; state.plan = null;
    navigateConsole(consolePath + "#collection");
  }
  function syncBody() {
    const profile = $("sync-mode").value; const isPipeline = ["market_core", "market_shortline"].includes(profile);
    const item = state.catalog.find((dataset) => dataset.name === $("sync-dataset").value);
    if (!item && !isPipeline) throw new Error("请先选择数据集。");
    const accepted = new Set(isPipeline ? ["trade_date", "start_date", "end_date", "ts_code"] : item.params || []);
    const params = state.syncExactParams ? { ...state.syncExactParams } : {};
    if (!state.syncExactParams) {
      const start = $("sync-start").value; const end = $("sync-end").value; const day = $("sync-date").value;
      if ((start && !end) || (end && !start)) throw new Error("请同时填写补采起止日期。");
      if (start && end && start > end) throw new Error("结束日期不能早于开始日期。");
      if (start && end && accepted.has("start_date")) { params.start_date = compactDate(start); params.end_date = compactDate(end); }
      else if (day && accepted.has("trade_date")) params.trade_date = compactDate(day);
      const code = $("sync-symbol").value.trim().toUpperCase(); if (code && accepted.has("ts_code")) params.ts_code = code;
      if (accepted.has("list_status")) params.list_status = $("sync-list-status").value;
      if (accepted.has("exchange") && $("sync-exchange").value) params.exchange = $("sync-exchange").value;
    }
    if (isPipeline) {
      if (!params.trade_date && !params.start_date) throw new Error("工作流需要交易日或补采起止日期。");
      return { profile, start_date: params.start_date || params.trade_date, end_date: params.end_date || params.trade_date, ...(params.ts_code ? { ts_code: params.ts_code } : {}) };
    }
    const body = { dataset: item.name, params };
    if (profile === "incremental") {
      body.overlap_days = Number($("sync-overlap").value);
      body.retry_empty_days = Number($("sync-retry-empty").value);
      body.refresh_reference = $("sync-refresh-reference").checked;
      body.universe = item.name === "daily" ? $("sync-universe").value : "requested";
    }
    return body;
  }
  function renderIncrementalPlan(plan, body) {
    state.plan = { plan, body };
    $("plan-card").hidden = false;
    put("plan-scope", `${body.dataset} · ${scopeText(body.params)}${body.universe === "existing_symbols" ? " · 已有股票逐只续采" : ""}。预览不下载，执行时再次核对台账。`);
    const summary = plan.summary || {}; const metrics = $("plan-summary"); metrics.replaceChildren();
    const selected = [["planned", "待请求", summary.planned ?? plan.planned ?? (plan.partitions || []).length], ["skipped_verified", "跳过已确认", summary.skipped_verified ?? plan.skipped_verified], ["repair", "近期复核", summary.repair], ["failed", "失败重试", summary.failed], ["missing", "未采集补齐", summary.missing], ["unknown", "尚未确认", summary.unknown]];
    selected.forEach(([key, label, value]) => metric(metrics, label, value, key));
    put("plan-warnings", (plan.warnings || []).join("\n")); $("plan-warnings").hidden = !(plan.warnings || []).length;
    const dependencies = $("plan-dependencies"); dependencies.replaceChildren();
    for (const dep of plan.dependencies || []) dependencies.append(node("p", `前置步骤：${dep.dataset || dep.name || "交易日历"} · ${scopeText(dep.params || dep)}${dep.reason ? ` · ${dep.reason}` : ""}`, "plan-dependency"));
    const rows = plan.partitions || plan.items || []; const table = $("plan-table"); table.replaceChildren();
    if (!rows.length) emptyRow(table, 3, (plan.dependencies || []).length ? "先补齐前置数据，执行时会重新规划实际分区。" : "本范围暂无需要请求的分区，已确认项将保留。");
    for (const item of rows.slice(0, 200)) {
      const tr = node("tr"); tr.append(node("td", scopeText(item.params || item), "scope-tags"), node("td", item.reason || item.action || "待采集", "wrap"), node("td", item.status || item.previous_status || item.evidence || "见台账", "wrap")); table.append(tr);
    }
    if (rows.length > 200) { const tr = node("tr"); const td = node("td", `仅展示前200项，完整计划含 ${number(rows.length)} 项。`, "empty-state"); td.colSpan = 3; tr.append(td); table.append(tr); }
  }
  async function previewIncremental() {
    if ($("sync-mode").value !== "incremental") return;
    const body = syncBody(); $("sync-plan").disabled = true;
    try { const snapshot = JSON.stringify(body); const plan = await request("/collection/incremental/plan", { method: "POST", body, scope: "incremental-plan" }); if (JSON.stringify(syncBody()) !== snapshot) return; renderIncrementalPlan(plan, body); put("sync-result", "增量计划已生成，核对后可执行。"); }
    finally { $("sync-plan").disabled = false; }
  }
  async function loadLegacyInventory() {
    const response = await request("/collection/legacy/inventory", { scope: "legacy-inventory" });
    const data = (response && (response.inventory || response)) || {}; state.inventory = data;
    const rows = data.datasets || [];
    put("legacy-path", data.data_dir || "请到配置与诊断确认服务端 data_dir");
    put("legacy-scan-info", data.scanned_at || data.created_at || data.scan_time ? `最近盘点：${date(data.scanned_at || data.created_at || data.scan_time)}；盘点只读取本地文件，不代表上游采集成功。` : "尚未保存目录盘点结果。先扫描本地目录，再核对可复用数据。");
    put("legacy-summary", rows.length ? `盘点 ${number(rows.length)} 类数据；原始文件与标准库可能包含同一记录，不能直接相加。` : "尚无可展示的本地盘点。未扫描不等于没有旧数据。");
    const warnings = data.warnings || []; put("legacy-warnings", warnings.map(text).join("\n")); $("legacy-warnings").hidden = !warnings.length;
    const select = $("legacy-file-dataset"); const previous = select.value; select.replaceChildren(); const allOption = node("option", "全部数据集"); allOption.value = ""; select.append(allOption);
    for (const item of rows) { const option = node("option", item.label || item.name || item.dataset); option.value = item.name || item.dataset; select.append(option); }
    if (rows.some((item) => (item.name || item.dataset) === previous)) select.value = previous;
    const table = $("legacy-inventory-table"); table.replaceChildren();
    if (!rows.length) emptyRow(table, 6, "点击“扫描本地目录”生成真实盘点结果。");
    for (const item of rows) {
      const tr = node("tr"); const name = node("td", item.label || item.name); name.append(node("small", item.name || item.dataset || item.module, "table-date-sub mono"));
      const counts = node("td", `文件 ${number(item.files ?? item.file_count)} · 记录 ${number(item.rows)}`);
      const range = node("td", displayRange(item.min_date, item.max_date));
      const format = node("td", item.format || item.kind || "待核对"); format.append(node("small", item.importable ? "可尝试复用，仍需核验范围" : "当前不能自动复用", "table-date-sub"));
      const action = node("td"); const details = node("button", "文件明细", "text-button"); details.type = "button";
      details.addEventListener("click", () => openLegacyFiles(item.name || item.dataset, "")); action.append(details);
      tr.append(name, counts, range, format, node("td", [item.reason, ...(item.warnings || [])].filter(Boolean).map(text).join("；") || item.status || "未确认完整性", "wrap"), action); table.append(tr);
    }
    renderLegacyModules(data);
    return data;
  }
  function renderLegacyModules(data) {
    const modules = Array.isArray(data.modules) ? data.modules : [];
    const databases = Array.isArray(data.databases) ? data.databases : [];
    const body = $("legacy-module-table"); body.replaceChildren();
    if (!modules.length) emptyRow(body, 5, "尚无模块盘点结果；请先扫描目录。");
    for (const item of modules) {
      const tr = node("tr"); const status = ({ present: "目录存在", not_found: "目录未发现", blocked: "路径被阻止", failed: "读取失败" })[item.status] || item.status || "未知";
      tr.append(node("td", item.name || "未知模块", "mono"), node("td", status), node("td", number(item.files)), node("td", item.bytes === undefined || item.bytes === null ? "未知" : `${number(item.bytes)} 字节`), node("td", number(item.unreadable_files)));
      body.append(tr);
    }
    const errors = $("legacy-database-errors"); errors.replaceChildren();
    for (const database of databases.filter((item) => item.status === "failed" || item.error)) errors.append(node("p", `数据库读取失败：${database.path || "未知路径"} · ${database.error ? text(database.error) : "未返回原因"}。完整文件失败台账可在“查看全部失败文件”中分页核对。`, "notice danger"));
    const list = $("legacy-database-list"); list.replaceChildren();
    if (!databases.length) list.append(node("p", "本批次尚未观察到数据库文件；原文件数据仍需分别核对。", "help"));
    for (const database of databases) {
      const details = node("details", null, "database-inventory");
      const tables = Array.isArray(database.tables) ? database.tables : [];
      const summary = node("summary", `${database.path || "未知数据库"} · ${database.format || "数据库"} · ${database.status === "failed" ? "读取失败" : "仅观察"} · ${number(tables.length)} 张已列出的表`); details.append(summary);
      const table = node("table"); const head = node("thead"); const headings = node("tr");
      for (const title of ["数据表", "实际行数", "日期字段", "观察起止日期", "表内状态统计"]) headings.append(node("th", title));
      head.append(headings); table.append(head); const rows = node("tbody");
      if (!tables.length) emptyRow(rows, 5, database.error ? "读取失败，不能判断数据库是否含有数据。" : "未列出数据表；不推断历史覆盖。");
      for (const item of tables) {
        const tr = node("tr"); const counts = item.status_counts && typeof item.status_counts === "object" ? Object.entries(item.status_counts).map(([key, value]) => `${labels[key] || key}: ${number(value)}`).join(" · ") : "";
        const range = item.date_field ? displayRange(item.min_date, item.max_date) : "未定义日期字段，范围未知";
        tr.append(node("td", item.name || "未知表", "mono"), node("td", number(item.rows)), node("td", item.date_field || "无日期字段"), node("td", range), node("td", counts || "未记录状态字段", "wrap")); rows.append(tr);
      }
      table.append(rows); const scroll = node("div", null, "table-scroll"); scroll.append(table); details.append(scroll);
      if (database.tables_truncated) details.append(node("p", "表清单达到本批盘点上限，仅代表已列出的表，不能视为全部表。", "notice subtle"));
      details.append(node("p", "以上是数据库内实际观察值，未声明采集范围完整；文件与表行数不相加。", "help")); list.append(details);
    }
  }
  async function submitLegacy(kind) {
    const button = $(kind === "scan" ? "legacy-scan" : "legacy-adopt"); button.disabled = true;
    try {
      const body = kind === "adopt" ? { daily_policy: $("legacy-policy").value } : {};
      const result = await request(`/collection/legacy/${kind}`, { method: "POST", body });
      const id = result.job_id || (result.job && result.job.job_id);
      toast(kind === "scan" ? "本地盘点任务已提交，结果会保留在服务端。" : "复用任务已提交；原有文件保留，实际结果请查看任务明细。");
      await loadJobs(); if (id) await openJob(id);
    } finally { button.disabled = false; }
  }
  async function queryLegacyFiles(reset = false) {
    const page = state.legacyFiles;
    if (reset) {
      page.offset = 0; page.runId = null;
      page.dataset = $("legacy-file-dataset").value;
      page.status = $("legacy-file-status").value;
      page.operation = $("legacy-file-operation").value;
    }
    emptyRow($("legacy-file-table"), 6, "正在读取完整文件台账…");
    $("legacy-file-prev").disabled = true; $("legacy-file-next").disabled = true;
    const result = await request(`/collection/legacy/files${queryString({ dataset: page.dataset, status: page.status, operation: page.operation, run_id: page.runId, limit: page.limit, offset: page.offset })}`, { scope: "legacy-files" });
    page.runId = result.run_id || page.runId;
    page.total = Number(result.total || 0);
    const operation = result.operation || page.operation;
    const timestamp = result.scanned_at || result.created_at || result.started_at;
    const snapshotNote = result.snapshot_complete === false ? "本批次尚未确认完成，当前列表不能证明目录完整。" : "";
    put("legacy-file-run", `${operation === "adopt" ? "数据复用" : "目录盘点"}批次：${page.runId || "尚无已保存批次"}${timestamp ? ` · ${date(timestamp)}` : ""}。分页固定此批次；重新查询可读取新批次。${snapshotNote}`);
    const body = $("legacy-file-table"); body.replaceChildren();
    const rows = result.items || [];
    if (!rows.length) emptyRow(body, 6, "此批次和筛选范围没有匹配文件；未盘点的文件不在此结论内。");
    for (const item of rows) {
      const tr = node("tr"); const path = node("td", item.path || item.file || "未知文件路径", "file-path-cell");
      const status = node("td"); status.append(chip(item.status));
      const counts = node("td", `${number(item.rows)} 条`); counts.append(node("small", displayRange(item.min_date, item.max_date), "table-date-sub"));
      tr.append(path, node("td", item.dataset || "—"), status, counts, node("td", date(item.last_attempt || item.processed_at)), node("td", item.error ? text(item.error) : "—", "wrap")); body.append(tr);
    }
    put("legacy-file-page", page.total ? `${number(page.offset + (rows.length ? 1 : 0))}–${number(page.offset + rows.length)} / ${number(page.total)} 个文件` : "当前筛选共 0 个文件");
    $("legacy-file-prev").disabled = page.offset === 0;
    $("legacy-file-next").disabled = page.offset + rows.length >= page.total;
  }
  function openLegacyFiles(dataset = "", status = "") {
    $("legacy-file-panel").hidden = false;
    $("legacy-file-dataset").value = dataset; $("legacy-file-status").value = status;
    $("legacy-file-operation").value = "scan";
    queryLegacyFiles(true).catch(showError);
  }
  async function loadSpecializedHistory(reset = false) {
    const page = state.specializedHistory;
    if (reset) { page.offset = 0; page.dataset = $("specialized-history-dataset").value; page.status = $("specialized-history-status").value; }
    $("specialized-history-prev").disabled = true; $("specialized-history-next").disabled = true;
    try {
      const result = await request(`/collection/specialized/history${queryString({ dataset: page.dataset, status: page.status, limit: page.limit, offset: page.offset })}`, { scope: "specialized-history" });
      const rows = result.items || []; page.total = Number(result.total ?? rows.length);
      const body = $("specialized-history-table"); body.replaceChildren();
      if (!rows.length) emptyRow(body, 6, "当前筛选没有采集记录；这不代表已确认完整。请选择全部结果或提交续采任务。");
      for (const item of rows) {
        const tr = node("tr"); const name = node("td", item.dataset || "—"); name.append(node("small", item.symbol || "全范围", "table-date-sub mono"));
        const range = node("td", displayRange(item.start_date || (item.requested || {}).start_date, item.end_date || (item.requested || {}).end_date));
        if (item.date_basis) range.append(node("small", `依据：${item.date_basis}`, "table-date-sub"));
        const status = node("td"); status.append(chip(item.status));
        const times = node("td", date(item.started_at)); times.append(node("small", `结束：${date(item.finished_at)}`, "table-date-sub"));
        tr.append(name, range, status, node("td", number(item.rows)), times, node("td", item.error ? text(item.error) : "—", "wrap")); body.append(tr);
      }
      const paginated = result.total !== undefined;
      put("specialized-history-page", paginated ? page.total ? `${number(page.offset + (rows.length ? 1 : 0))}–${number(page.offset + rows.length)} / ${number(page.total)} 条记录` : "当前筛选共 0 条记录" : `当前接口仅返回最近 ${number(rows.length)} 条记录，未声明全部历史`);
      $("specialized-history-prev").disabled = !paginated || page.offset === 0;
      $("specialized-history-next").disabled = !paginated || page.offset + rows.length >= page.total;
    } catch (error) { emptyRow($("specialized-history-table"), 6, `读取采集记录失败：${errorMessage(error)}`); }
  }

  async function loadSpecializedCatalog() {
    try {
      const result = await request("/collection/specialized/catalog", { scope: "specialized-catalog" });
      state.specializedCatalog = result.items || result.datasets || [];
      const select = $("specialized-dataset"); const old = select.value; select.replaceChildren();
      for (const item of state.specializedCatalog) { const option = node("option", `${item.label || item.name || item.dataset}${item.incremental === false ? "（暂不支持增量）" : ""}`); option.value = item.name || item.dataset; option.disabled = item.incremental === false; if (item.reason) option.title = item.reason; select.append(option); }
      const supported = state.specializedCatalog.filter((item) => item.incremental !== false);
      if (supported.some((item) => (item.name || item.dataset) === old)) select.value = old;
      else select.value = supported.length ? supported[0].name || supported[0].dataset : "";
      $("specialized-plan").disabled = !supported.length;
      const historySelect = $("specialized-history-dataset"); const prior = historySelect.value; historySelect.replaceChildren(); const all = node("option", "全部数据集"); all.value = ""; historySelect.append(all);
      for (const item of state.specializedCatalog) { const option = node("option", item.label || item.name || item.dataset); option.value = item.name || item.dataset; historySelect.append(option); }
      if (state.specializedCatalog.some((item) => (item.name || item.dataset) === prior)) historySelect.value = prior;
      if (!state.specializedPlan) {
        const box = $("specialized-result"); box.replaceChildren(node("p", supported.length ? "先预览每只股票的实际续采范围。历史起点未知时会明确提示。" : "当前服务未登记可执行的专用增量接口。", "muted"));
        for (const item of state.specializedCatalog.filter((row) => row.incremental === false)) box.append(node("p", `${item.label || item.name}：${item.reason || "当前不支持按日期增量，未声明历史完整性。"}`, "help"));
      }
    } catch (error) {
      $("specialized-plan").disabled = true; $("specialized-result").replaceChildren(node("p", errorMessage(error), "muted"));
    }
  }
  async function previewSpecialized(event) {
    event.preventDefault(); const dataset = $("specialized-dataset").value; if (!dataset) return;
    const start = $("specialized-start").value; const end = $("specialized-end").value;
    if (!start || !end || start > end) throw new Error("请填写有效的专用数据续采起止日期。");
    const symbols = $("specialized-symbols").value.split(/[,，\s]+/).map((value) => value.trim()).filter(Boolean);
    const body = { dataset, symbols, start_date: compactDate(start), end_date: compactDate(end), overlap_days: Number($("specialized-overlap").value) };
    const plan = await request("/collection/specialized/plan", { method: "POST", body, scope: "specialized-plan" });
    state.specializedPlan = plan; const box = $("specialized-result"); box.replaceChildren();
    box.append(node("p", `${dataset} · ${scopeText(plan.requested || body)} · 日期依据：${plan.date_basis || "按专用接口定义"}`));
    for (const warning of plan.warnings || []) box.append(node("p", text(warning), "notice subtle"));
    const table = node("table"); const head = node("thead"); const tr = node("tr"); ["股票", "本地观察", "续采范围", "依据 / 未确认历史"].forEach((title) => tr.append(node("th", title))); head.append(tr); table.append(head); const rows = node("tbody");
    for (const item of (plan.items || []).slice(0, 200)) { const row = node("tr"); const observed = item.observed || {}; row.append(node("td", item.symbol), node("td", `${displayRange(observed.min_date, observed.max_date)} · ${number(observed.rows)} 条`), node("td", `${displayRange(item.start_date, item.end_date)} · ${item.status || "planned"}`), node("td", `${item.reason || ""}${item.unknown_prefix ? "；此前历史尚未确认" : ""}`, "wrap")); rows.append(row); }
    if (!(plan.items || []).length) emptyRow(rows, 4, "没有需要执行的股票范围。"); table.append(rows); const scroll = node("div", null, "table-scroll"); scroll.append(table); box.append(scroll);
    $("specialized-submit").disabled = !(plan.items || []).some((item) => item.status !== "skipped");
  }
  async function submitSpecialized() {
    if (!state.specializedPlan) return; $("specialized-submit").disabled = true;
    try { const result = await request("/collection/specialized/sync", { method: "POST", body: { plan: state.specializedPlan } }); const id = result.job_id || (result.job && result.job.job_id); await loadJobs(); if (id) await openJob(id); }
    finally { $("specialized-submit").disabled = !state.specializedPlan; }
  }
  async function loadLedger() {
    await Promise.all([loadStatus(), loadLegacyInventory(), loadJobs(), loadSpecializedCatalog(), loadSpecializedHistory(true)]);
    if (!$("legacy-file-panel").hidden) await queryLegacyFiles();
    if (!state.coverage.dataset) await queryCoverage(true); else await queryCoverage();
  }

  async function loadOverview() {
    const settled = await Promise.allSettled([
      request("/system/health", { scope: "health" }).then(setConnection),
      loadStatus(), loadJobs(),
    ]);
    const errors = settled.filter((item) => item.status === "rejected" && item.reason.name !== "AbortError");
    if (errors.length) throw errors[0].reason;
  }
  let stockChart, stockWorkbench, stockDemand, stockFinance;
  function refreshStockChart() {
    if (state.page !== "collection") return;
    if (stockChart) return stockChart.refresh();
    stockChart = window.TradeViewStockChart.mount($("stock-chart"), request);
  }
  async function loadAdvancedCollection() {
    if (!state.catalog.length) await loadCatalog();
    await loadManifests();
  }
  function loadStockDesk() {
    if (!stockWorkbench) stockWorkbench = window.TradeViewStockWorkbench.create({
      request, openJob, refreshChart: refreshStockChart, setRealtime: rt => stockChart?.setRealtime?.(rt)
    });
    const jobs = [stockWorkbench.refresh(), refreshStockChart(), stockDemand?.refresh(), stockFinance?.refresh(),
      request("/system/health", {scope: "health"}).then(setConnection),
    ];
    if ($("stock-advanced").open) jobs.push(loadAdvancedCollection());
    return Promise.all(jobs);
  }
  let activeLocation, workspace;
  function replaceLocation(href) {
    window.history.replaceState(null, "", href);
    activeLocation = location.href;
  }
  function renderLocation() {
    if (activeLocation === location.href) return;
    activeLocation = location.href;
    return selectPage(location.hash.slice(1));
  }

  function navigateConsole(href) {
    const url = new URL(href, location.href);
    if (url.href !== location.href) window.history.pushState(null, "", url.href);
    return renderLocation();
  }

  function followCatalogLink(event, link) {
    if (!link || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey
        || (event.button != null && event.button !== 0) || (link.target && link.target !== "_self")) return;
    const url = new URL(link.href, location.href);
    if (url.origin !== location.origin || url.pathname !== consolePath
        || !["#comtrade", "#hs-catalog"].includes(url.hash)) return;
    event.preventDefault();
    if (state.page === "comtrade" && tradeView === "observations") {
      // Back must restore the outgoing trade query even if the user entered it in the form.
      const previous = new URL(url);
      previous.hash = "comtrade";
      previous.searchParams.set("trade_view", "observations");
      window.history.replaceState(null, "", previous.href);
    }
    return navigateConsole(url.href);
  }

  function revealNavItem(button) {
    if (!button) return;
    // Mobile navigation scrolls horizontally. Keep the current module visible
    // without scrolling the main document during a Back or Forward action.
    const nav = button.parentElement;
    if (nav.scrollWidth > nav.clientWidth) {
      const item = button.getBoundingClientRect(), viewport = nav.getBoundingClientRect();
      if (item.right > viewport.right) nav.scrollLeft += item.right - viewport.right;
      else if (item.left < viewport.left) nav.scrollLeft += item.left - viewport.left;
    }
  }

  function selectPage(page) {
    if (!page || page === "stocks") page = "collection";
    if (!pages[page]) page = "overview";
    if (state.page === "collection" && page !== "collection") { stockWorkbench?.leave(); stockChart?.pause?.(); stockDemand?.leave(); stockFinance?.leave(); }
    if (state.page === "comtrade" && page !== "comtrade") {
      workspace?.leave();
      tradeAnalysis?.leave();
      chinaExports?.leave();
      tradeStats?.reset(true);
      leaveTradeSync();
      state.controllers.get("ct-observations")?.abort();
      state.controllers.get("ct-hs-catalog")?.abort();
    }
    if (state.page === "hs-catalog" && page !== state.page) window.TradeViewHS.leave();
    if (page === "comtrade") applyTradeQueryLink();
    state.page = page;
    Object.keys(pages).forEach((key) => { $(`page-${key}`).hidden = key !== page; });
    document.querySelectorAll(".nav-item").forEach((button) => {
      const active = button.dataset.page === page; button.classList.toggle("active", active);
      if (!active) { button.removeAttribute("aria-current"); return; }
      button.setAttribute("aria-current", "page");
      revealNavItem(button);
    });
    put("current-page-name", pages[page][0]); put("page-title", pages[page][0]); put("page-description", pages[page][1]);
    const section = page === "comtrade" && ({tariffs:"关税历史", gta:"贸易政策 · GTA", customs:"中国海关原表"})[tradeView];
    document.title = [section, pages[page][0], "TradeView"].filter(Boolean).join(" · ");
    clearTimeout(state.poll);
    return refresh({entering: true});
  }
  let refreshNumber = 0;
  async function refresh({entering = false} = {}) {
    const run = ++refreshNumber;
    $("global-error").hidden = true; $("refresh-button").disabled = true;
    try {
      if (!["commodities", "comtrade", "hs-catalog", "collection"].includes(state.page) && !state.catalog.length) await loadCatalog();
      if (state.page === "ledger") await loadLedger();
      else if (state.page === "overview") await loadOverview();
      else if (state.page === "collection") await loadStockDesk();
      else if (state.page === "jobs") await loadJobs();
      else if (state.page === "settings") await loadDiagnostics();
      else if (state.page === "data") { updateUnits(); if (state.data.dataset) await queryData(); }
      else if (state.page === "comtrade") {
        const pending = loadComtrade(!entering);
        if (entering) workspace?.restoreDraft();
        if (workspace && (!state.health || !entering)) {
          await Promise.all([pending, request("/system/health", {scope:"health"}).then(setConnection)]);
        } else await pending;
      }
      else if (state.page === "hs-catalog") {
        await Promise.all([
          entering ? window.TradeViewHS.enter() : window.TradeViewHS.refresh(),
          request("/system/health", {scope: "health"}).then(setConnection),
        ]);
      }
      else if (state.page === "commodities") await loadCommodityCatalog();
      if (run === refreshNumber) markUpdated();
    } catch (error) {
      if (run !== refreshNumber) return;
      showError(error);
      if (error.name !== "AbortError") { put("sidebar-status", "连接或请求异常"); $("sidebar-dot").className = "status-dot bad"; }
    } finally {
      if (run === refreshNumber) { $("refresh-button").disabled = false; schedulePoll(); }
    }
  }
  function schedulePoll() {
    clearTimeout(state.poll);
    const hasActive = state.jobs.some((job) => ["running", "queued"].includes(job.status));
    const visibleJobs = ["ledger", "overview", "jobs"].includes(state.page) || (state.page === "collection" && $("stock-advanced").open);
    const activeDialog = state.jobId && !state.jobTerminal && $("job-dialog").open;
    if (document.hidden || (!(hasActive && visibleJobs) && !activeDialog)) return;
    state.poll = setTimeout(async () => {
      if (document.hidden) return;
      try {
        if (visibleJobs) await loadJobs();
        if (activeDialog) await loadJobDetail(state.jobId);
        if (state.page === "collection" && $("stock-advanced").open && hasActive) await loadManifests();
      } catch (error) { showError(error, state.jobId ? "job-detail-error" : "global-error"); }
      schedulePoll();
    }, 4000);
  }
  function compactDate(value) { return value.replace(/-/g, ""); }
  async function submitSync(event) {
    event.preventDefault(); put("sync-result", ""); $("sync-result").classList.remove("error");
    try {
      const profile = $("sync-mode").value; const body = syncBody();
      const path = profile === "incremental" ? "/collection/incremental/sync" : ["market_core", "market_shortline"].includes(profile) ? "/collection/pipeline" : "/collection/sync";
      $("sync-submit").disabled = true; put("sync-submit", "正在提交…");
      const result = await request(path, { method: "POST", body });
      const jobId = result.job_id || (result.job && result.job.job_id);
      put("sync-result", jobId ? `任务已提交：${jobId}` : "任务已提交，可前往任务中心查看。");
      toast("采集任务已提交，实际结果与分区台账会保存在服务端。");
      await loadJobs(); if (jobId) await openJob(jobId);
    } catch (error) { $("sync-result").classList.add("error"); put("sync-result", errorMessage(error)); }
    finally { $("sync-submit").disabled = false; updateSyncFields(); schedulePoll(); }
  }
  function updateUnits() {
    const item = state.catalog.find((dataset) => dataset.name === $("data-dataset").value);
    put("data-units", item ? `主键：${(item.primary_key || []).join(" + ")} ${unitsFor(item) ? `｜ ${unitsFor(item)}` : ""}` : "");
    const hasDate = Boolean(item && item.date_field);
    for (const id of ["data-start", "data-end"]) $(id).disabled = !hasDate;
    $("data-symbol").disabled = Boolean(item && !(item.params || []).includes("ts_code"));
  }
  async function queryData(reset = false) {
    if (reset) {
      state.data.offset = 0; state.data.dataset = $("data-dataset").value;
      state.data.filters = { ts_code: $("data-symbol").disabled ? "" : $("data-symbol").value.trim().toUpperCase(), start_date: $("data-start").disabled ? "" : compactDate($("data-start").value), end_date: $("data-end").disabled ? "" : compactDate($("data-end").value) };
      if (state.data.filters.start_date && state.data.filters.end_date && state.data.filters.start_date > state.data.filters.end_date) { showError(new Error("结束日期不能早于开始日期。")); return; }
    }
    const dataset = state.data.dataset; if (!dataset) return;
    $("global-error").hidden = true; $("data-empty").hidden = false; put("data-empty", "正在查询…");
    $("data-table").hidden = true; $("data-prev").disabled = true; $("data-next").disabled = true;
    try {
      const result = await request(`/collection/data/${encodeURIComponent(dataset)}${queryString({ ...state.data.filters, limit: state.data.limit, offset: state.data.offset })}`, { scope: "data" });
      const rows = result.items || []; state.data.total = Number(result.total || 0);
      const table = $("data-table"); const head = table.querySelector("thead"); const body = table.querySelector("tbody"); head.replaceChildren(); body.replaceChildren();
      const keys = [...new Set(rows.flatMap((row) => Object.keys(row)))];
      if (keys.length) {
        const tr = node("tr"); keys.forEach((key) => tr.append(node("th", key))); head.append(tr);
        rows.forEach((row) => { const tr = node("tr"); keys.forEach((key) => { const td = node("td", text(row[key])); td.title = text(row[key]); tr.append(td); }); body.append(tr); });
      }
      table.hidden = !rows.length; $("data-empty").hidden = Boolean(rows.length);
      if (!rows.length) put("data-empty", "当前范围没有数据。请检查筛选条件，或先提交采集任务。");
      put("data-count", `共 ${number(state.data.total)} 条`);
      put("data-page-label", state.data.total ? `${number(state.data.offset + (rows.length ? 1 : 0))}–${number(state.data.offset + rows.length)} / ${number(state.data.total)} 条` : "共 0 条，每页 50 条");
      $("data-prev").disabled = state.data.offset === 0; $("data-next").disabled = state.data.offset + rows.length >= state.data.total;
      markUpdated();
    } catch (error) { if (error.name !== "AbortError") { showError(error); put("data-empty", "查询失败，请检查上方错误信息。"); } }
  }
  function newsLink(value, label) {
    if (!value) return null;
    try {
      const url = new URL(value);
      if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) return null;
      const link = node("a", label);
      link.href = url.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      return link;
    } catch (_) { return null; }
  }
  async function loadCommodityCatalog() {
    const picker = $("commodity-series");
    const previous = picker.value;
    const product = $("commodity-product").value.trim();
    const q = $("commodity-query").value.trim();
    state.controllers.get("commodity-observations")?.abort();
    state.commoditySeries = [];
    picker.replaceChildren();
    $("commodity-quotes").hidden = true;
    $("commodity-events").replaceChildren();
    put("commodity-catalog-status", "正在读取序列目录…");
    try {
      const result = await request("/commodities/series" + queryString({ product_id: product, q }), { scope: "commodity-catalog" });
      const link = newsLink(result.events_url, "查看商品事件 ↗");
      if (link) $("commodity-events").append(link);
      state.commoditySeries = result.items;
      for (const item of result.items) {
        const option = node("option", [item.name, item.series_id].filter(Boolean).join(" · "));
        option.value = item.series_id;
        picker.append(option);
      }
      if (!result.items.length) {
        put("commodity-catalog-status", result.mapping_state === "unmapped"
          ? "此商品尚未配置行情序列。"
          : "没有匹配的序列，可调整商品 ID 或关键词。");
        return;
      }
      put("commodity-catalog-status", `找到 ${result.items.length} 条序列${result.truncated ? "（已达显示上限，可用关键词缩小范围）" : ""}。`);
      const keepRange = result.items.some(item => item.series_id === previous);
      if (keepRange) picker.value = previous;
      $("commodity-quotes").hidden = false;
      await selectCommoditySeries(!keepRange);
    } catch (error) {
      if (error.name !== "AbortError") put("commodity-catalog-status", errorMessage(error));
    }
  }

  function selectCommoditySeries(resetDates) {
    const selected = state.commoditySeries.find(item => item.series_id === $("commodity-series").value);
    if (!selected) return;
    const frequency = {D: "日", M: "月", A: "年"}[selected.freq] || selected.freq || "未知";
    put("commodity-meta", `来源 ${selected.source} · 频率 ${frequency} · 单位 ${selected.unit || "未提供"} · 已收录区间 ${displayRange(selected.first_date, selected.last_date)}`);
    if (resetDates) {
      const end = selected.last_date || localToday();
      const start = new Date(end + "T00:00:00Z");
      const days = {A: 3650, M: 730}[selected.freq] || 90;
      start.setUTCDate(start.getUTCDate() - days);
      const first = start.toISOString().slice(0, 10);
      $("commodity-start").value = selected.first_date && selected.first_date > first ? selected.first_date : first;
      $("commodity-end").value = end;
    }
    return queryCommodityObservations();
  }

  async function queryCommodityObservations() {
    const series = $("commodity-series").value;
    const start = $("commodity-start").value;
    const end = $("commodity-end").value;
    $("commodity-table").hidden = true;
    $("commodity-rows").replaceChildren();
    state.controllers.get("commodity-observations")?.abort();
    if (!series || !start || !end || end < start) {
      put("commodity-status", "请选择序列并填写有效的起止日期。");
      return;
    }
    put("commodity-status", "正在读取原始观测…");
    try {
      const result = await request("/commodities/observations" + queryString({series_id: series, start, end}), {scope: "commodity-observations"});
      const rows = $("commodity-rows");
      for (const item of result.items) {
        const row = node("tr");
        row.append(node("td", item.date), node("td", item.value == null ? "缺值" : item.value));
        rows.append(row);
      }
      $("commodity-table").hidden = !result.items.length;
      const missing = result.items.filter(item => item.value == null).length;
      put("commodity-status", result.items.length ? `${start} 至 ${end} · ${result.items.length} 个统计期，${missing} 个缺值` : "该日期范围内没有观测记录。");
    } catch (error) {
      if (error.name !== "AbortError") put("commodity-status", errorMessage(error));
    }
  }
  async function queryNewsEvents(event) {
    event.preventDefault();
    const status = $("news-events-status");
    const submit = $("news-events-submit");
    const resultPanel = $("news-events-result");
    const start = $("news-events-start").value;
    const end = $("news-events-end").value;
    const q = $("news-events-query").value.trim();
    resultPanel.hidden = true;
    if (!start || !end || end < start) {
      status.textContent = "请填写有效的起止日期。";
      return;
    }
    submit.disabled = true;
    status.textContent = "正在查询事件…";
    try {
      const result = await request(`/interop/news-events${queryString({ start, end, q })}`, { scope: "news-events" });
      const rows = $("news-events-rows");
      rows.replaceChildren();
      const timeFormat = new Intl.DateTimeFormat("zh-CN", {
        timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
      });
      for (const item of result.items) {
        const timestamp = item.first_seen_at || "";
        const parsed = timestamp ? new Date(/[zZ]|[+-]\d{2}:?\d{2}$/.test(timestamp) ? timestamp : timestamp + "Z") : null;
        const title = node("td");
        title.append(newsLink(item.event_url, item.title || "查看事件 ↗") || node("span", item.title || "—"));
        const source = node("td");
        source.append(newsLink(item.source_url, "查看原文 ↗") || node("span", "—"));
        const row = node("tr");
        row.append(title, node("td", item.topic || "—"),
          node("td", parsed && Number.isFinite(parsed.getTime()) ? timeFormat.format(parsed) : "—"),
          node("td", item.reviewed_moment_date || "—"), source);
        rows.append(row);
      }
      resultPanel.hidden = !result.items.length;
      status.textContent = result.items.length
        ? `显示 ${result.items.length} 条事件${result.truncated ? "，可缩小日期范围或加关键词继续查找" : ""}。`
        : "这个日期范围内没有匹配事件。";
    } catch (error) {
      if (error.name !== "AbortError") status.textContent = errorMessage(error);
    } finally {
      submit.disabled = false;
    }
  }

  async function loadOverseasCatalog() {
    const picker = $("overseas-series");
    if (picker.options.length) return;
    try {
      const catalog = await request("/overseas/series", {scope: "overseas-catalog"});
      picker.replaceChildren(...catalog.items.map(item => {
        const option = node("option", item.label || item.series_id);
        option.value = item.series_id;
        return option;
      }));
      $("overseas-refresh").disabled = !catalog.collection_enabled;
      if (!catalog.collection_enabled) put("overseas-status", "海外采集未启用，仍可查看已存数据。");
    } catch (error) {
      if (error.name !== "AbortError") put("overseas-status", errorMessage(error));
    }
  }

  async function queryOverseas(event) {
    event.preventDefault();
    const start = $("overseas-start").value;
    const end = $("overseas-end").value;
    const series = $("overseas-series").value;
    if (!series || !start || !end || end < start) {
      put("overseas-status", "请选择指标并填写有效日期。");
      return;
    }
    const refresh = event.submitter?.id === "overseas-refresh";
    const refreshButton = $("overseas-refresh");
    const canRefresh = !refreshButton.disabled;
    const busy = refresh ? "正在补采海外指标…" : "正在读取本地日线…";
    put("overseas-status", busy);
    $("overseas-result").hidden = true;
    refreshButton.disabled = true;
    try {
      const path = "/overseas/series/" + encodeURIComponent(series);
      const result = refresh
        ? await request(path + "/refresh", {method: "POST", body: {start, end, force: $("overseas-force").checked}, scope: "overseas-series"})
        : await request(path + queryString({start, end}), {scope: "overseas-series"});
      const body = $("overseas-rows");
      body.replaceChildren();
      for (const item of result.items) {
        const row = node("tr");
        for (const value of [item.date, item.close, item.adjusted_close, item.volume]) {
          row.append(node("td", text(value)));
        }
        body.append(row);
      }
      const meta = result.metadata || {};
      const coverage = result.coverage || {};
      const missing = Array.isArray(coverage.missing_dates) ? coverage.missing_dates.length : null;
      const count = result.items.length + " 个已存日期";
      const gap = missing == null ? "交易日覆盖未知" : "缺 " + missing + " 个交易日";
      const refreshState = {success: "采集完成", already_cached: "所选窗口已覆盖", empty_response: "上游未返回数据",
        no_due_sessions: "所选窗口没有已结束的交易日",
        partial: "部分日期仍缺数据", failed: "采集失败，旧数据保留"};
      const parts = [meta.label || series, meta.provider, meta.timezone, meta.value_unit, count, gap,
        refreshState[result.refresh?.status || coverage.last_attempt_status],
        coverage.last_attempt_at ? "最近尝试 " + date(coverage.last_attempt_at) : ""];
      put("overseas-status", parts.filter(Boolean).join(" · "));
      $("overseas-result").hidden = !result.items.length;
    } catch (error) {
      if (error.name !== "AbortError") put("overseas-status", errorMessage(error));
    } finally {
      refreshButton.disabled = !canRefresh;
    }
  }
  async function openJob(id) {
    state.jobId = id; put("job-dialog-id", id); put("job-dialog-title", "正在读取任务…");
    $("job-detail-summary").replaceChildren(); emptyRow($("job-items"), 4, "正在读取步骤…"); $("job-detail-error").hidden = true;
    if (!$("job-dialog").open) $("job-dialog").showModal();
    try { await loadJobDetail(id); } catch (error) { showError(error, "job-detail-error"); }
    schedulePoll();
  }
  async function loadJobDetail(id) {
    const [job, response] = await Promise.all([
      request(`/jobs/${encodeURIComponent(id)}`, { scope: "job-detail" }),
      request(`/jobs/${encodeURIComponent(id)}/items?limit=1000`, { scope: "job-items" }),
    ]);
    if (state.jobId !== id) return;
    $("job-detail-error").hidden = true; put("job-dialog-title", jobTitle(job));
    const summary = $("job-detail-summary"); summary.replaceChildren(); summary.append(chip(job.status));
    const grid = node("div", null, "job-summary-grid");
    [["创建时间", date(job.created_at)], ["开始时间", date(job.started_at)], ["结束时间", date(job.finished_at)], ["进度", `${number(job.progress_current || 0)} / ${number(job.progress_total || 0)}`], ["成功 / 失败", `${number(job.success_count || 0)} / ${number(job.failed_count || 0)}`], ["当前项目", job.current_item || "—"]].forEach(([label, value]) => { const div = node("div"); div.append(node("small", label), node("span", value)); grid.append(div); });
    summary.append(grid);
    if (job.message) summary.append(node("p", job.message, "job-message"));
    if (["interrupted", "partial", "partial_failed"].includes(job.status)) summary.append(node("p", job.status === "interrupted" ? "任务因服务中断而结束。请核对已完成步骤，再按原参数补采。" : "任务有未完成项目，请查看下方失败明细并按对应范围补采。", "notice subtle"));
    $("cancel-job").hidden = !["queued", "running"].includes(job.status);
    put("cancel-job", job.status === "running" ? "请求停止后续采集" : "取消排队任务");
    const items = Array.isArray(response) ? response : response.items || [];
    const body = $("job-items"); body.replaceChildren();
    if (!items.length) emptyRow(body, 4, "此任务尚未报告逐项结果。");
    for (const item of items) {
      const tr = node("tr"); const status = node("td"); status.append(chip(item.status));
      tr.append(node("td", item.item_key || item.name || item.seq_no || "—", "wrap"), status, node("td", number(item.rows || 0)), node("td", item.message || "—", "wrap")); body.append(tr);
    }
    put("job-payload", JSON.stringify(parsed(job.payload ?? job.payload_json), null, 2));
    put("job-result", JSON.stringify(parsed(job.result ?? job.result_json), null, 2));
    const error = parsed(job.error ?? job.error_json); put("job-error", JSON.stringify(error, null, 2));
    $("job-error-details").hidden = !error || (typeof error === "object" && Object.keys(error).length === 0);
    if (!["running", "queued"].includes(job.status)) {
      // The dialog remains open, but terminal jobs need no more polling.
      state.jobTerminal = true;
      if (state.lastCompletedJob !== id) { state.lastCompletedJob = id; if (state.page === "ledger") { loadLegacyInventory().catch(showError); loadSpecializedHistory(true).catch(showError); if (!$("legacy-file-panel").hidden) queryLegacyFiles().catch(showError); } }
    } else state.jobTerminal = false;
  }
  function closeJob() {
    state.jobId = null; state.jobTerminal = false;
    for (const scope of ["job-detail", "job-items"]) { const controller = state.controllers.get(scope); if (controller) controller.abort(); }
    $("job-dialog").close(); schedulePoll();
  }
  function init() {
    workspace = window.TradeWorkspace?.create({
      consolePath, navigate:navigateConsole, replace:replaceLocation, readKey
    });
    stockDemand = window.TradeViewStockDemand?.mount($("stock-on-demand"), request, openJob);
    stockFinance = window.TradeViewStockFinance?.mount($("stock-finance"), request, openJob);
    put("origin-label", location.host); put("connection-origin", location.origin);
    $("agent-mcp-url").value = location.origin + rootPath + "/mcp";
    $("sync-date").value = localToday(); $("coverage-end").value = localToday(); $("specialized-end").value = localToday();
    const start = new Date(); start.setDate(start.getDate() - 90); start.setMinutes(start.getMinutes() - start.getTimezoneOffset());
    $("coverage-start").value = start.toISOString().slice(0, 10); $("specialized-start").value = start.toISOString().slice(0, 10);
    document.querySelectorAll("[data-page]").forEach((button) => button.addEventListener("click", () => navigateConsole(button.dataset.page === "comtrade" && workspace ? workspace.home() : consolePath + "#" + button.dataset.page)));
    document.querySelectorAll("[data-go]").forEach((button) => button.addEventListener("click", () => navigateConsole(consolePath + "#" + button.dataset.go)));
    window.addEventListener("resize", () => revealNavItem(document.querySelector(".nav-item.active")));
    window.addEventListener("hashchange", renderLocation);
    window.addEventListener("popstate", renderLocation);
    $("trade-hs-builder-link").addEventListener("click", (event) => followCatalogLink(event, event.currentTarget));
    $("page-hs-catalog").addEventListener("click", (event) => followCatalogLink(event, event.target.closest("a.hs-trade-query")));
    $("refresh-button").addEventListener("click", refresh);
    $("stock-advanced").addEventListener("toggle", () => {
      if (state.page === "collection" && $("stock-advanced").open) loadAdvancedCollection().catch(showError);
    });
    $("catalog-search").addEventListener("input", renderCatalog);
    function clearSyncScope() { state.syncExactParams = null; state.plan = null; $("plan-card").hidden = true; }
    $("sync-dataset").addEventListener("change", () => { clearSyncScope(); updateSyncFields(); });
    $("sync-mode").addEventListener("change", () => { clearSyncScope(); updateSyncFields(); });
    for (const id of ["sync-date", "sync-start", "sync-end", "sync-symbol", "sync-exchange", "sync-list-status", "sync-overlap", "sync-retry-empty", "sync-refresh-reference", "sync-universe"]) { $(id).addEventListener("input", clearSyncScope); $(id).addEventListener("change", clearSyncScope); }
    $("sync-plan").addEventListener("click", () => previewIncremental().catch(showError));
    $("coverage-form").addEventListener("submit", (event) => { event.preventDefault(); queryCoverage(true).catch(showError); });
    $("coverage-dataset").addEventListener("change", () => { const item = state.datasets.find((row) => row.name === $("coverage-dataset").value); setCoverageRange(item); });
    $("coverage-filter").addEventListener("change", () => { queryCoverage(true).catch(showError); });
    $("coverage-prev").addEventListener("click", () => { state.coverage.offset = Math.max(0, state.coverage.offset - state.coverage.limit); queryCoverage().catch(showError); });
    $("coverage-next").addEventListener("click", () => { state.coverage.offset += state.coverage.limit; queryCoverage().catch(showError); });
    $("coverage-to-plan").addEventListener("click", () => { const dataset = $("coverage-dataset").value; const spec = state.catalog.find((item) => item.name === dataset); const allowed = new Set(spec ? spec.params || [] : []); const filters = {}; if (allowed.has("start_date")) { filters.start_date = compactDate($("coverage-start").value); filters.end_date = compactDate($("coverage-end").value); } if (allowed.has("ts_code") && $("coverage-symbol").value.trim()) filters.ts_code = $("coverage-symbol").value.trim().toUpperCase(); selectSyncScope(dataset, filters); previewIncremental().catch(showError); });
    $("legacy-scan").addEventListener("click", () => submitLegacy("scan").catch(showError));
    $("legacy-adopt").addEventListener("click", () => submitLegacy("adopt").catch(showError));
    $("legacy-show-failures").addEventListener("click", () => openLegacyFiles("", "failed"));
    $("legacy-file-form").addEventListener("submit", (event) => { event.preventDefault(); queryLegacyFiles(true).catch(showError); });
    $("legacy-file-prev").addEventListener("click", () => { state.legacyFiles.offset = Math.max(0, state.legacyFiles.offset - state.legacyFiles.limit); queryLegacyFiles().catch(showError); });
    $("legacy-file-next").addEventListener("click", () => { state.legacyFiles.offset += state.legacyFiles.limit; queryLegacyFiles().catch(showError); });
    $("specialized-history-form").addEventListener("submit", (event) => { event.preventDefault(); loadSpecializedHistory(true).catch(showError); });
    $("specialized-history-prev").addEventListener("click", () => { state.specializedHistory.offset = Math.max(0, state.specializedHistory.offset - state.specializedHistory.limit); loadSpecializedHistory().catch(showError); });
    $("specialized-history-next").addEventListener("click", () => { state.specializedHistory.offset += state.specializedHistory.limit; loadSpecializedHistory().catch(showError); });
    $("specialized-form").addEventListener("submit", (event) => previewSpecialized(event).catch(showError));
    $("specialized-submit").addEventListener("click", () => submitSpecialized().catch(showError));
    for (const id of ["specialized-dataset", "specialized-symbols", "specialized-start", "specialized-end", "specialized-overlap"]) $(id).addEventListener("input", () => { state.specializedPlan = null; $("specialized-submit").disabled = true; });
    $("sync-form").addEventListener("submit", submitSync);
    $("sync-date").addEventListener("input", () => { $("sync-start").value = ""; $("sync-end").value = ""; });
    for (const id of ["sync-start", "sync-end"]) $(id).addEventListener("input", () => { $("sync-date").value = ""; });
    $("job-filter").addEventListener("change", () => { const filter = $("job-filter").value; renderJobs("jobs-table", state.jobs.filter((job) => !filter || (job.status === "partial_failed" ? "partial" : job.status) === filter), false); });
    $("refresh-manifests").addEventListener("click", () => loadManifests().catch(showError));
    $("diagnose-button").addEventListener("click", () => loadDiagnostics().catch(showError));
    $("data-dataset").addEventListener("change", updateUnits);
    $("data-form").addEventListener("submit", (event) => { event.preventDefault(); queryData(true); });
    const product = new URLSearchParams(location.search).get("product_id");
    if (product !== null) $("commodity-product").value = product;
    $("commodity-catalog-form").addEventListener("submit", (event) => { event.preventDefault(); return loadCommodityCatalog(); });
    $("commodity-series").addEventListener("change", () => selectCommoditySeries(true));
    $("commodity-observations-form").addEventListener("submit", (event) => { event.preventDefault(); return queryCommodityObservations(); });
    $("news-events-form").addEventListener("submit", queryNewsEvents);
    $("overseas-form").addEventListener("submit", queryOverseas);
    $("overseas-card").addEventListener("toggle", (event) => {
      if (event.currentTarget.open) loadOverseasCatalog();
    });
    $("news-events-card").addEventListener("toggle", (event) => {
      if (!event.currentTarget.open) return;
      for (const part of ["start", "end"]) {
        const marketDate = $(`data-${part}`);
        const newsDate = $(`news-events-${part}`);
        if (!marketDate.disabled && !newsDate.value) newsDate.value = marketDate.value;
      }
    });
    $("data-prev").addEventListener("click", () => { state.data.offset = Math.max(0, state.data.offset - state.data.limit); queryData(); });
    $("data-next").addEventListener("click", () => { state.data.offset += state.data.limit; queryData(); });
    $("connection-button").addEventListener("click", () => { $("api-key-input").value = readKey(); $("connection-dialog").showModal(); });
    $("save-connection").addEventListener("click", () => {
      try { const value = $("api-key-input").value.trim(); if (value) sessionStorage.setItem("tradeview_api_key", value); else sessionStorage.removeItem("tradeview_api_key"); }
      catch (_) { showError(new Error("浏览器禁止保存会话设置，请允许当前站点的会话存储。")); return; }
      $("api-key-input").value = ""; $("connection-dialog").close(); state.catalog = []; refresh();
    });
    $("close-job").addEventListener("click", closeJob);
    $("job-dialog").addEventListener("cancel", (event) => { event.preventDefault(); closeJob(); });
    $("refresh-job-detail").addEventListener("click", () => { if (state.jobId) loadJobDetail(state.jobId).catch((error) => showError(error, "job-detail-error")); });
    $("cancel-job").addEventListener("click", async () => {
      const id = state.jobId; if (!id) return; $("cancel-job").disabled = true;
      try { await request(`/jobs/${encodeURIComponent(id)}/cancel`, { method: "POST", body: {} }); await loadJobDetail(id); await loadJobs(); toast("已提交取消请求。"); }
      catch (error) { showError(error, "job-detail-error"); } finally { $("cancel-job").disabled = false; }
    });
    document.addEventListener("visibilitychange", () => { if (document.hidden) {
        clearTimeout(state.poll); leaveTradeSync(); stockWorkbench?.leave(); stockChart?.pause?.(); stockDemand?.leave(); stockFinance?.leave();
        if (state.page === "hs-catalog") window.TradeViewHS.leave();
      } else refresh({entering: true}); });
    window.addEventListener("beforeunload", () => { if (state.page === "hs-catalog") window.TradeViewHS.leave(); leaveTradeSync(); state.controllers.forEach((controller) => controller.abort()); clearTimeout(state.poll); });
    renderLocation();
  }
  let tradeAnalysis, tradeStats, chinaExports;

  function chinaExportsController() {
    if (!chinaExports) chinaExports = window.TradeViewChinaExports.create({
      request, fileButton: tradeFileButton,
      open: params => navigateConsole(consolePath + queryString(params) + "#comtrade"),
      cancel: scope => state.controllers.get(scope)?.abort(),
    });
    return chinaExports;
  }
  function statisticsController() {
    if (!tradeStats) tradeStats = window.TradeViewStatistics.create({
      request, filters: tradeScopeFilters, fileButton: tradeFileButton,
      cancel: scope => state.controllers.get(scope)?.abort(),
    });
    return tradeStats;
  }

  function analysisController() {
    if (!tradeAnalysis) {
      tradeAnalysis = window.TradeViewAnalysis.create({
        request, fileButton: tradeFileButton,
        open: (params, page = "comtrade") => navigateConsole(consolePath + queryString(params) + "#" + page),
        cancel: scope => state.controllers.get(scope)?.abort(),
      });
    }
    return tradeAnalysis;
  }
  let tradePage = 1;
  let tradeView = "ledger";
  const tradeObservations = { page: 1, pageSize: 50, filters: null };
  const tradeHSCatalog = {
    page: 1, pageSize: 25, filters: null, versions: [{code: "H6", label: "HS 2022"}],
  };
  const tradeMonth = (value) => /^\d{6}$/.test(value ?? "")
    ? `${String(value).slice(0, 4)}-${String(value).slice(4)}` : text(value);
  const tradeFlow = { X: "出口", M: "进口", RX: "再出口", RM: "再进口" };
  const tradeNumber = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 6 });
  const tradeMeasure = (value) => value == null ? "—" : tradeNumber.format(value);

  function tradeLabelCell(code, description, wrap = false) {
    const cell = node("td", text(code), wrap ? "wrap" : "");
    if (description && String(description) !== String(code)) {
      cell.append(node("span", description, "trade-cell-detail"));
    }
    return cell;
  }

  function tradeFileButton(id, filename, label) {
    const button = node("button", label, "text-button");
    button.type = "button";
    button.onclick = async () => {
      button.disabled = true;
      try {
        const response = await fetch(API + "/comtrade/files/" + id + "/download", {
          headers: {"X-API-Key": readKey()},
        });
        if (!response.ok) throw new Error("下载失败（HTTP " + response.status + "）");
        const url = URL.createObjectURL(await response.blob());
        const link = node("a");
        link.href = url;
        link.download = filename;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 60000);
      } catch (error) { showError(error); }
      finally { button.disabled = false; }
    };
    return button;
  }

  function tradeObservationRow(row) {
    const tr = node("tr");
    const flowLabel = tradeFlow[row.flow_code];
    const partner = row.partner_code != null && String(row.partner_code) === "0"
      ? "世界合计" : row.partner_desc;
    const quantity = node("td", tradeMeasure(row.quantity), "trade-amount");
    if (row.quantity != null && row.quantity_unit != null) {
      quantity.append(node("span", row.quantity_unit, "trade-cell-detail"));
    }
    const evidence = tradeLabelCell(`任务 #${row.task_id}`);
    const download = tradeFileButton(row.file_id, `comtrade-file-${row.file_id}.parquet`, `文件 #${row.file_id}`);
    download.title = "下载该行的来源文件";
    evidence.append(node("br"), download);
    tr.append(
      node("td", tradeMonth(row.period)),
      tradeLabelCell(row.reporter_code, row.reporter_desc),
      tradeLabelCell(row.partner_code, partner),
      node("td", flowLabel ? `${flowLabel}（${row.flow_code}）` : text(row.flow_code)),
      tradeLabelCell(row.cmd_code, row.cmd_desc, true),
      node("td", text(row.classification_code)),
      node("td", tradeMeasure(row.primary_value), "trade-amount"),
      node("td", tradeMeasure(row.net_weight), "trade-amount"),
      quantity,
      evidence,
    );
    return tr;
  }

  function tradeCoverageText(coverage) {
    const { files = 0, partial_files = 0, missing_files = 0, empty_tasks = 0 } = coverage || {};
    const evidence = [`已读取 ${number(files)} 个文件`];
    if (partial_files) evidence.push(`跳过 ${number(partial_files)} 个部分结果文件`);
    if (missing_files) evidence.push(`${number(missing_files)} 个文件缺失或无法读取`);
    if (empty_tasks) evidence.push(`${number(empty_tasks)} 个已完成任务返回空结果`);
    return evidence.join(" · ");
  }

  async function loadTradeObservations() {
    if (!tradeObservations.filters) return;
    const body = $("ct-observation-rows");
    $("ct-observation-error").hidden = true;
    $("ct-observation-prev").disabled = true;
    $("ct-observation-next").disabled = true;
    put("ct-observation-coverage", "正在查询本地贸易记录…");
    put("ct-observation-page", "");
    if (!body.children.length) emptyRow(body, 10, "查询中…");
    const { page, pageSize, filters } = tradeObservations;
    if (tradeView === "observations") workspace?.record("observations",observationRoute());
    try {
      const result = await request("/comtrade/observations" + queryString({
        ...filters, page, page_size: pageSize,
      }), { scope: "ct-observations" });
      put("ct-observation-coverage", tradeCoverageText(result.coverage));
      const pages = Math.max(1, Math.ceil(result.total / pageSize));
      if (page > pages) {
        tradeObservations.page = pages;
        return loadTradeObservations();
      }
      if (result.items.length) body.replaceChildren(...result.items.map(tradeObservationRow));
      else {
        const message = result.coverage?.files ? "已读取的文件中没有符合筛选条件的记录。"
          : "所选范围暂无可读取的本地贸易明细，可在「持续同步」查看采集台账。";
        emptyRow(body, 10, message);
      }
      put("ct-observation-page", `第 ${page} / ${pages} 页 · 共 ${number(result.total)} 条`);
      $("ct-observation-prev").disabled = page <= 1;
      $("ct-observation-next").disabled = page >= pages;
    } catch (error) {
      if (error.name === "AbortError") return;
      emptyRow(body, 10, "贸易明细加载失败");
      put("ct-observation-coverage", "");
      showError(error, "ct-observation-error");
    }
  }

  function showTradeView(view) {
    if (tradeView === "analysis" && view !== "analysis") tradeAnalysis?.leave();
    if (tradeView === "china" && view !== "china") chinaExports?.leave();
    if (tradeView === "observations" && view !== "observations") {
      tradeStats?.reset(true);
      state.controllers.get("ct-observations")?.abort();
      state.controllers.get("ct-hs-catalog")?.abort();
    }
    tradeView = view;
    workspace?.show(view);
    if (view !== "ledger") leaveTradeSync();
    for (const name of ["observations", "ledger", "china", "analysis"]) {
      const active = name === view;
      const button = $(`ct-show-${name}`);
      button.setAttribute("aria-pressed", active);
      button.classList.toggle("primary", active);
      button.classList.toggle("secondary", !active);
      $(`ct-${name}`).hidden = !active;
    }
  }

  function setTradeView(view) {
    showTradeView(view);
    return loadComtrade();
  }

  function tradeScopeFilters() {
    const from = $("ct-obs-from").value;
    const to = $("ct-obs-to").value;
    const month = /^\d{4}-(0[1-9]|1[0-2])$/;
    if ((from && !month.test(from)) || (to && !month.test(to))) {
      throw new Error("月份格式应为 YYYY-MM。");
    }
    if (from && to && from > to) {
      throw new Error("结束月份须晚于或等于开始月份。");
    }
    return {
      reporter_code: $("ct-obs-reporter").value,
      partner_code: $("ct-obs-partner").value,
      flow_code: $("ct-obs-flow").value.trim().toUpperCase(),
      period_from: compactDate(from),
      period_to: compactDate(to),
    };
  }

  function applyTradeObservationFilters() {
    tradeStats?.reset();
    try {
      tradeObservations.filters = {
        ...tradeScopeFilters(),
        cmd_code: $("ct-obs-code").value.trim().toUpperCase(),
        classification_code: $("ct-obs-classification").value.trim().toUpperCase(),
      };
    } catch (error) { showError(error, "ct-observation-error"); return false; }
    tradeObservations.page = 1;
    updateTradeHSBuilderLink();
    return true;
  }

  function submitTradeObservationFilters() {
    if (!applyTradeObservationFilters()) return;
    if (workspace) {
      const href = consolePath + queryString(observationRoute()) + "#comtrade";
      if (new URL(href, location.href).href !== location.href) return navigateConsole(href);
    }
    return setTradeView("observations");
  }

  function observationRoute() {
    const {cmd_code,classification_code,...scope} = tradeObservations.filters;
    return {trade_view:"observations", ...scope, hs_code:cmd_code, hs_version:classification_code,
            page:tradeObservations.page > 1 ? tradeObservations.page : null};
  }

  function updateTradeHSBuilderLink() {
    const link = $("trade-hs-builder-link");
    try {
      link.href = consolePath + queryString({
        ...tradeScopeFilters(),
        hs_code: $("ct-obs-code").value.trim().toUpperCase(),
        hs_version: $("ct-obs-classification").value.trim().toUpperCase(),
      }) + "#hs-catalog";
    } catch (_) {
      link.href = consolePath + "#hs-catalog";
    }
  }

  function applyTradeQueryLink() {
    const parameters = new URLSearchParams(location.search);
    const panel = parameters.get("trade_view");
    if (workspace?.isPanel(panel)) return showTradeView(panel);
    if (parameters.get("trade_view") === "china") {
      showTradeView("china");
      return;
    }
    if (parameters.get("trade_view") === "analysis") {
      showTradeView("analysis");
      return;
    }
    const fields = {
      reporter_code: ["ct-obs-reporter", /^\d{1,4}$/],
      partner_code: ["ct-obs-partner", /^\d{1,4}$/],
      flow_code: ["ct-obs-flow", /^[A-Z0-9]{1,8}$/],
      period_from: ["ct-obs-from", /^\d{4}(0[1-9]|1[0-2])$/],
      period_to: ["ct-obs-to", /^\d{4}(0[1-9]|1[0-2])$/],
      hs_version: ["ct-obs-classification", /^H[0-6]$/],
      hs_code: ["ct-obs-code", /^[A-Z0-9]{1,20}$/],
    };
    if (parameters.get("trade_view") === "observations" ||
        Object.entries(fields).some(([key, [, pattern]]) => pattern.test(parameters.get(key)?.toUpperCase() || ""))) {
      for (const [key, [id, pattern]] of Object.entries(fields)) {
        const value = parameters.get(key)?.toUpperCase() || "";
        $(id).value = pattern.test(value) ? (key.startsWith("period_") ? tradeMonth(value) : value) : "";
      }
      if (applyTradeObservationFilters()) {
        const page = Number(parameters.get("page"));
        tradeObservations.page = Number.isSafeInteger(page) && page > 0 ? page : 1;
        return showTradeView("observations");
      }
    } else updateTradeHSBuilderLink();
    showTradeView("ledger");
  }

  function setTradeHSEditions(mode, selected) {
    const select = $("ct-hs-version");
    const options = tradeHSCatalog.versions.map((version) => {
      const label = version.label.includes(version.code) ? version.label : `${version.label} (${version.code})`;
      const option = node("option", label); option.value = version.code;
      return option;
    });
    if (mode === "observed") {
      const all = node("option", "全部版本"); all.value = "";
      options.unshift(all);
    }
    select.replaceChildren(...options);
    select.value = options.some((option) => option.value === selected) ? selected
      : mode === "observed" ? "" : (options.find((option) => option.value === "H6") || options[0]).value;
    put("ct-hs-context", mode === "observed"
      ? "展示当前国家、流向和月份筛选范围内实际出现过的编码。"
      : "UN Comtrade 标准分类参考。找到编码后，可查询本地是否已采到相关记录。");
  }

  function closeTradeHSCatalog() {
    $("ct-hs-panel").hidden = true;
    $("ct-hs-open").setAttribute("aria-expanded", "false");
    state.controllers.get("ct-hs-catalog")?.abort();
    $("ct-hs-open").focus();
  }

  function tradeHSRow(row) {
    const tr = node("tr");
    const action = node("td");
    const button = node("button", "用此编码查询", "text-button");
    button.type = "button";
    button.addEventListener("click", () => {
      $("ct-obs-code").value = row.cmd_code;
      $("ct-obs-classification").value = row.classification_code || "";
      closeTradeHSCatalog();
      return submitTradeObservationFilters();
    });
    action.append(button);
    tr.append(node("td", row.cmd_code, "mono"), node("td", text(row.classification_code)),
      node("td", text(row.cmd_desc), "wrap"), action);
    return tr;
  }

  async function loadTradeHSCatalog() {
    const { filters, page, pageSize } = tradeHSCatalog;
    const body = $("ct-hs-rows");
    $("ct-hs-error").hidden = true;
    $("ct-hs-prev").disabled = true;
    $("ct-hs-next").disabled = true;
    put("ct-hs-status", "正在读取编码目录…");
    put("ct-hs-page", "");
    emptyRow(body, 4, "查询中…");
    try {
      const result = await request("/comtrade/hs-catalog" + queryString({
        ...filters, page, page_size: pageSize,
      }), { scope: "ct-hs-catalog" });
      if (result.standard_versions?.length) {
        tradeHSCatalog.versions = result.standard_versions;
        setTradeHSEditions(filters.mode, filters.classification_code);
      }
      const observed = filters.mode === "observed";
      put("ct-hs-status", observed ? tradeCoverageText(result.coverage) : "来源 UN Comtrade 标准分类参考表");
      const pages = Math.max(1, Math.ceil(result.total / pageSize));
      if (page > pages) {
        tradeHSCatalog.page = pages;
        return loadTradeHSCatalog();
      }
      if (result.items.length) body.replaceChildren(...result.items.map(tradeHSRow));
      else emptyRow(body, 4, observed && !result.coverage?.files
        ? "当前范围暂无可读的已采文件。仍可切换到标准目录。"
        : "没有找到匹配的编码。");
      put("ct-hs-page", `第 ${page} / ${pages} 页 · 共 ${number(result.total)} 个编码`);
      $("ct-hs-prev").disabled = page <= 1;
      $("ct-hs-next").disabled = page >= pages;
    } catch (error) {
      if (error.name === "AbortError") return;
      emptyRow(body, 4, "编码目录读取失败");
      put("ct-hs-status", "");
      showError(error, "ct-hs-error");
    }
  }

  function submitTradeHSCatalog() {
    const mode = $("ct-hs-mode").value;
    try {
      tradeHSCatalog.filters = {
        ...(mode === "observed" ? tradeScopeFilters() : {}),
        mode,
        q: $("ct-hs-query").value.trim(),
        classification_code: $("ct-hs-version").value,
      };
    } catch (error) {
      state.controllers.get("ct-hs-catalog")?.abort();
      emptyRow($("ct-hs-rows"), 4, "请调整贸易数据筛选条件。");
      put("ct-hs-status", "");
      put("ct-hs-page", "");
      $("ct-hs-prev").disabled = true;
      $("ct-hs-next").disabled = true;
      showError(error, "ct-hs-error");
      return;
    }
    tradeHSCatalog.page = 1;
    return loadTradeHSCatalog();
  }

  function groupedTradeCommodity(code) {
    return Boolean(code && (code.includes(",") || ["ALL","AG2","AG4","AG6"].includes(code)));
  }

  function showTradeTaskScope(row) {
    const classification = text(row.classification_code);
    $("ct-obs-code").value = groupedTradeCommodity(row.cmd_code) ? "" : (row.cmd_code ?? "");
    $("ct-obs-classification").value = classification === "HS" ? "" : (row.classification_code ?? "");
    $("ct-obs-reporter").value = row.reporter_code ?? "";
    $("ct-obs-partner").value = row.partner_code ?? "";
    $("ct-obs-flow").value = row.flow_code === "全部" ? "" : (row.flow_code ?? "");
    const month = typeof row.period === "string" && /^\d{6}$/.test(row.period) ? tradeMonth(row.period) : "";
    $("ct-obs-from").value = month;
    $("ct-obs-to").value = month;
    return submitTradeObservationFilters();
  }

  const tradeTaskStates = {
    pending:"待采集", running:"采集中", retry:"等待重试", split:"分片采集中",
    empty:"该范围无记录", failed:"失败", completed:"已完成", incomplete:"总数不符",
    superseded:"已替换", needs_split:"待细分"
  };

  function tradeCell(view, key, row) {
    if (view === "tasks") {
      if (key === "status") {
        const label = tradeTaskStates[row.status] || row.status;
        if (row.status !== "retry" || !row.retry_at) return label;
        // Older external collectors may return naive timestamps without a zone.
        if (!/(Z|[+-]\d\d:\d\d)$/.test(row.retry_at)) return label;
        const due = new Date(row.retry_at);
        return due > new Date() ? `${label} · ${due.toLocaleString("zh-CN", {hour12:false})}` : "重试已到期";
      }
      if (key === "expected_records" && (row.parent_id != null || row.expected_records == null)) return "—";
      if (key === "result_scope") {
        return [row.flow_code || "全部", row.cmd_code, row.breakdown_mode].filter(Boolean).join(" · ");
      }
    }
    if (view === "files" && key === "complete") return row.complete ? "已核对" : "未确认";
    return text(row[key]);
  }

  const tradeColumns = {
    tasks: [["reporter_desc","报告国"],["period","月份"],["classification_code","HS 版本"],["result_scope","流向 / 商品 / 口径"],["status","状态"],["expected_records","目录行数"],["returned_records","任务行数"],["last_error","进度或原因"]],
    availability: [["reporter_desc","报告国"],["period","月份"],["classification_code","HS 版本"],["api_classification","查询码"],["total_records","目录记录数"],["last_released","发布日期"]],
    files: [["task_id","任务"],["file_type","格式"],["path","文件"],["records","记录数"],["complete","完整标记"]]
  };
  let tableGeneration = 0;
  async function loadTradeTable() {
    const run = ++tableGeneration;
    const view = $("ct-view").value;
    const data = await request("/comtrade/" + view + queryString({page:tradePage,page_size:50}), {scope:"ct-table"});
    if (run !== tableGeneration || view !== $("ct-view").value || !syncVisible()) return;
    const rows = view === "files" ? data : data.items;
    const columns = tradeColumns[view];
    const head = $("ct-head");
    const headers = columns.map(([,label]) => label);
    if (view === "files") headers.push("下载");
    if (view === "tasks") headers.push("贸易数据");
    if (head.dataset.view !== view) {
      const heading = node("tr");
      headers.forEach(label => heading.append(node("th",label)));
      head.replaceChildren(heading);
      head.dataset.view = view;
    }
    const body = $("ct-rows");
    const rendered = [];
    rows.forEach(row => {
      const tr = node("tr");
      columns.forEach(([key]) => {
        const active = view === "tasks" && row.id === syncStatus?.current_task?.task_id;
        if (key === "last_error" && active) {
          const td = node("td", taskProgress(syncStatus.current_task));
          if (row.last_error) td.append(node("small", `上一步 · ${row.last_error}`, "ct-previous-note"));
          tr.append(td);
        } else {
          tr.append(node("td",tradeCell(view, key, row)));
        }
      });
      if (view === "files") {
        const td = node("td");
        td.append(tradeFileButton(row.id, row.path.split(/[\\/]/).pop(), "下载"));
        tr.append(td);
      }
      if (view === "tasks") {
        const td = node("td");
        const button = node("button", groupedTradeCommodity(row.cmd_code) ? "查看本月该流向" : "查看同范围数据", "text-button");
        button.type = "button";
        button.addEventListener("click", () => showTradeTaskScope(row));
        td.append(button);
        tr.append(td);
      }
      rendered.push(tr);
    });
    if (rows.length) body.replaceChildren(...rendered);
    else emptyRow(body, headers.length, "暂无记录");
    const pages = view === "files" ? 1 : Math.max(1, Math.ceil(data.total / 50));
    put("ct-page",tradePage + " / " + pages);
    $("ct-prev").disabled = tradePage <= 1; $("ct-next").disabled = tradePage >= pages;
  }
  let syncStatus, syncPoll, syncBusy = false;
  let editingKey = false, savingKey = false, revealPending = false, revealTimer, revealRevision = 0;
  const phaseLabels = {
    paused: "已暂停", waiting_for_key: "等待密钥", refreshing_catalog: "正在更新目录",
    syncing: "正在采集", waiting_retry: "等待重试", quota: "等待配额恢复",
    caught_up: "已追上目录", error: "需要检查", auth_error: "密钥验证失败",
    rate_limit: "服务限流", starting: "正在启动", queued: "等待领取任务",
    pausing: "当前任务收尾后暂停", recovering: "等待恢复任务",
  };
  const taskStages = {
    claimed:"已领取任务", planning:"按流向规划分片", requesting:"等待 UN Comtrade 响应",
    receiving:"接收上游数据", parsing:"解析响应", validating:"校验贸易记录",
    writing_json:"写入 JSON", writing_parquet:"写入 Parquet", checking_files:"核验落盘文件",
    committing:"登记采集结果", split:"已拆分任务", switch_plus:"切换到 plus 口径",
    superseded:"任务已被新版本替换", interrupted:"采集线程已中断",
  };

  function reporterName(code, name) {
    if (Number(code) === 156) return "中国";
    if ([840, 841, 842].includes(Number(code))) return "美国";
    return name || String(code ?? "");
  }

  function taskProgress(task) {
    const parts = [taskStages[task.stage] || "正在处理"];
    if (task.breakdown_mode) parts.push(task.breakdown_mode);
    if (task.attempt) parts.push(`第 ${task.attempt} 次`);
    if (Number.isFinite(task.stage_elapsed_seconds)) parts.push(`本阶段已用 ${task.stage_elapsed_seconds} 秒`);
    if (task.stage === "receiving" && task.received_bytes != null) {
      parts.push(`已接收 ${number(task.received_bytes / 1048576)} MiB`);
    }
    if (task.received_bytes != null && task.idle_seconds >= 15) {
      parts.push(`${task.idle_seconds} 秒无新进展`);
    }
    if (task.parts_total > 0) {
      parts.push(`分片 ${number(task.parts_done)} / ${number(task.parts_total)} · 已核验 ${number(task.parts_rows)} 行`);
    }
    return parts.join(" · ");
  }

  function renderCollectionDetails(s) {
    const enabled = s.supported !== false && Boolean(s.gdp_year);
    $("ct-live-details").hidden = !enabled;
    if (!enabled) return;
    put("ct-order", `采集顺序 · 中国 → 美国 → 其余报告国按 ${s.gdp_year} 年名义 GDP 降序；同一报告国从新到旧`);
    put("ct-last-loop", `最近状态核对 ${localTime(s.server_time)} · 采集循环最近检查 ${localTime(s.worker_last_loop_at)}`);
    const issue = s.latest_issue;
    const issueScope = issue && [reporterName(issue.reporter_code, issue.reporter_desc), tradeMonth(issue.period)].join(" ");
    tradeMessage("ct-last-issue", issue ? `最近仍待处理 · #${issue.id} ${issueScope} · ${issue.last_error}${issue.retry_at ? " · 重试时间 " + localTime(issue.retry_at) : ""}` : "");
    const events = (s.recent_events || []).slice(0, 12).map(event => {
      const location = [reporterName(event.reporter_code, event.reporter_desc), tradeMonth(event.period)].join(" ");
      const stage = taskStages[event.stage] || tradeTaskStates[event.stage] || event.stage;
      return node("li", [localTime(event.at), `#${event.task_id} ${location}`, stage,
        event.rows != null ? `${number(event.rows)} 行` : null, event.message,
        event.retry_at ? "重试时间 " + localTime(event.retry_at) : null].filter(Boolean).join(" · "));
    });
    $("ct-activity").replaceChildren(...(events.length ? events : [node("li", "本次服务运行暂无采集事件。")]));
  }

  function syncVisible() {
    return state.page === "comtrade" && tradeView === "ledger" && !document.hidden;
  }

  function tradeMessage(id, message, error = false) {
    const element = $(id);
    element.textContent = message || "";
    element.hidden = !message;
    element.dataset.error = error ? "yes" : "no";
  }

  function localTime(value) {
    if (!value) return "—";
    if (!/(Z|[+-]\d\d:\d\d)$/.test(value)) return date(value);
    return new Date(value).toLocaleString("zh-CN", {hour12:false});
  }

  function savedKeyState() {
    return syncStatus?.api_key_state || (syncStatus?.api_key_configured === true ? "saved"
      : syncStatus?.api_key_configured === false ? "missing" : "unknown");
  }

  function updateKeyControls() {
    const keyState = savedKeyState();
    const stored = keyState === "saved" || keyState === "unreadable";
    const input = $("ct-key");
    const writable = editingKey || keyState === "missing";
    const visible = input.type === "text";
    const eye = $("ct-key-eye");
    const eyeLabel = visible ? "隐藏密钥" : "显示密钥";
    input.readOnly = !writable || savingKey;
    input.placeholder = writable ? (stored ? "输入新的 API Key" : "输入 Comtrade API Key") : stored ? "••••••••••••" : "";
    put("ct-key-state", {saved:"已保存", missing:"未设置", unreadable:"已保存 · 无法解密", unknown:"状态未确认"}[keyState]);
    $("ct-key-state").dataset.saved = keyState === "saved" ? "yes" : "no";
    eye.disabled = savingKey || (writable ? !input.value : keyState !== "saved" || !syncStatus?.api_key_reveal_supported);
    eye.setAttribute("aria-label", eyeLabel);
    eye.setAttribute("aria-pressed", visible ? "true" : "false");
    eye.title = stored && !writable && !syncStatus?.api_key_reveal_supported ? "当前采集器版本不支持查看已保存密钥" : eyeLabel;
    $("ct-key-save").hidden = !writable;
    $("ct-key-save").disabled = !writable || savingKey || input.value.trim().length < 8;
    $("ct-key-edit").hidden = !stored;
    $("ct-key-edit").disabled = savingKey;
    put("ct-key-edit", editingKey ? "取消" : "更换");
  }

  function hideTradeKey(clearDraft = false) {
    revealRevision++;
    revealPending = false;
    clearTimeout(revealTimer);
    state.controllers.get("ct-key-reveal")?.abort();
    const input = $("ct-key");
    if (clearDraft || (!editingKey && savedKeyState() !== "missing")) input.value = "";
    if (clearDraft) editingKey = false;
    input.type = "password";
    updateKeyControls();
  }

  async function toggleTradeKey() {
    const input = $("ct-key");
    if (!syncVisible() || $("ct-key-eye").disabled) return;
    if (input.type === "text" || revealPending) return hideTradeKey();
    if (!editingKey && savedKeyState() === "saved") {
      const revision = ++revealRevision;
      revealPending = true;
      try {
        const result = await request("/comtrade/settings/api-key/reveal", {method:"POST", body:{}, scope:"ct-key-reveal"});
        if (revision !== revealRevision || !syncVisible()) return;
        if (!result || typeof result.api_key !== "string" || !result.api_key) throw new Error();
        input.value = result.api_key;
      } catch (error) {
        if (error.name !== "AbortError" && revision === revealRevision)
          tradeMessage("ct-key-feedback", "无法显示已保存的密钥，请检查服务连接和访问权限。", true);
        return;
      } finally {
        if (revision === revealRevision) revealPending = false;
      }
    }
    input.type = "text";
    tradeMessage("ct-key-feedback", "");
    updateKeyControls();
    revealTimer = setTimeout(() => hideTradeKey(), 20000);
  }

  function editTradeKey() {
    const edit = !editingKey;
    hideTradeKey(true);
    editingKey = edit;
    tradeMessage("ct-key-feedback", "");
    updateKeyControls();
    if (edit) $("ct-key").focus();
  }

  async function saveTradeKey(event) {
    event.preventDefault();
    const input = $("ct-key");
    if (savingKey || (!editingKey && savedKeyState() !== "missing")) return;
    const key = input.value.trim();
    if (key.length < 8) return tradeMessage("ct-key-feedback", "请输入至少 8 个字符。", true);
    savingKey = true;
    input.type = "password";
    updateKeyControls();
    try {
      await request("/comtrade/settings/api-key", {method:"POST", body:{api_key:key}});
      hideTradeKey(true);
      if (syncVisible()) tradeMessage("ct-key-feedback", "密钥已保存。");
    } catch (_) {
      if (syncVisible()) tradeMessage("ct-key-feedback", "保存失败，请检查服务连接和访问权限后重试。", true);
    } finally {
      savingKey = false;
      updateKeyControls();
      if (syncVisible()) await loadTradeSync();
    }
  }

  function leaveTradeSync() {
    clearTimeout(syncPoll);
    state.controllers.get("ct-sync-status")?.abort();
    state.controllers.get("ct-table")?.abort();
    hideTradeKey(true);
    tradeMessage("ct-key-feedback", "");
    tradeMessage("ct-result", "");
  }

  function renderTradeSync() {
    const s = syncStatus;
    const legacy = s.supported === false;
    put("ct-observation-source", s.collector_mode === "external"
      ? "外置模式可浏览标准 HS 目录。查询逐条贸易明细需启用内置采集器。"
      : "查询本地已采集的 UN Comtrade 记录。金额为美元，净重为千克。");
    const running = s.enabled === true;
    const phase = legacy ? "external" : s.phase;
    const phaseText = legacy ? "外置采集器需升级" : phase === "paused" && !s.has_started ? "尚未开启" : (phaseLabels[phase] || "状态未确认");
    put("ct-phase", phaseText);
    $("ct-phase").dataset.tone = ["syncing","refreshing_catalog","caught_up"].includes(phase) ? "ok"
      : ["waiting_for_key","waiting_retry","rate_limit","quota","starting","queued","pausing","recovering"].includes(phase) ? "wait"
      : ["error","auth_error"].includes(phase) ? "error" : "";
    const button = $("ct-sync-toggle");
    put("ct-sync-toggle", running ? "暂停同步" : s.has_started ? "继续同步" : "开启持续同步");
    button.classList.toggle("primary", !running);
    button.classList.toggle("secondary", running);
    button.disabled = legacy || syncBusy || (!running && savedKeyState() !== "saved");

    let summary = s.gdp_year ? "中国优先，其次美国，其他报告国按 GDP 降序采集。" : "等待下一项采集任务。";
    if (legacy) summary = "升级外置采集器后可启用持续同步。下方台账可查看已有目录、任务和文件。";
    else if (savedKeyState() === "missing") summary = "先在下方保存 Comtrade API Key，再开启持续同步。";
    else if (s.current_task && ["syncing", "pausing"].includes(phase)) {
      const task = s.current_task;
      summary = [reporterName(task.reporter_code, task.reporter_desc), tradeMonth(task.period), taskProgress(task)].join(" · ");
    } else if (phase === "paused") summary = s.has_started ? "同步已暂停。" : summary;
    else if (phase === "waiting_retry" && s.next_retry_at) summary = "自动重试时间 " + localTime(s.next_retry_at);
    else if (phase === "quota" && s.quota_resets_at) summary = "今日配额已用完，恢复时间 " + localTime(s.quota_resets_at);
    else if (phase === "rate_limit" && s.gate_until) summary = "UN Comtrade 暂时限流，恢复时间 " + localTime(s.gate_until);
    else if (phase === "recovering") summary = "台账有未确认的运行任务，等待采集器恢复。";
    else if (phase === "refreshing_catalog") summary = "正在检查新发布或修订的月度目录。";
    else if (phase === "auth_error") summary = "UN Comtrade 拒绝访问，请核对密钥与订阅权限。";
    else if (phase === "error") summary = "展开同步详情可查看最近的错误。";
    else if (!s.gdp_year && s.active_period) summary = "台账运行标记 · " + [tradeMonth(s.active_period),s.active_reporter].filter(Boolean).join(" · ");
    else if (phase === "caught_up") summary = "当前目录已采完，系统会继续检查新发布的数据。";
    else if (running && s.next_task) summary = `下一项 · ${reporterName(s.next_task.reporter_code, s.next_task.reporter_desc)} · ${tradeMonth(s.next_task.period)}${s.next_task.status === "retry" ? " · 重试到期" : ""}`;
    put("ct-summary", summary);

    const progress = $("ct-progress");
    const known = s.catalog_datasets != null && s.completed_datasets != null;
    progress.max = s.catalog_datasets || 1;
    progress.value = known ? s.completed_datasets : 0;
    put("ct-progress-label", known ? (number(s.completed_datasets) + " / " + number(s.catalog_datasets)) : "—");
    put("ct-reporters", number(s.covered_reporters) + (s.catalog_reporters != null ? " / " + number(s.catalog_reporters) : ""));
    put("ct-records", number(s.completed_records));
    put("ct-latest", tradeMonth(s.latest_period));
    put("ct-earliest", tradeMonth(s.earliest_period));
    put("ct-quota", number(s.api_calls_today) + " / " + number(s.planned_limit));
    put("ct-retries", number(s.retry_waiting) + " / " + number(s.retry_ready));
    put("ct-next-retry", localTime(s.next_retry_at));
    put("ct-failed", number(s.failed_count));
    put("ct-last-catalog", localTime(s.last_catalog_sync));
    put("ct-next-catalog", localTime(s.next_catalog_sync));
    put("ct-mode", s.collector_mode === "external" ? "外置采集器" : s.collector_mode === "embedded" ? "内置采集器" : "—");
    const notes = [];
    if (s.scheduler_error) notes.push(s.scheduler_error);
    if (s.catalog_error && s.catalog_error !== s.scheduler_error) notes.push(s.catalog_error);
    if (phase === "auth_error") notes.push("请核对已保存的密钥和订阅权限。");
    if (phase === "rate_limit" && s.gate_until) notes.push("预计恢复时间 " + localTime(s.gate_until));
    if (phase === "quota" && s.quota_resets_at) notes.push("配额重置时间 " + localTime(s.quota_resets_at));
    if (s.failed_count) notes.push(number(s.failed_count) + " 个任务需要处理，可展开台账查看原因。");
    if (savedKeyState() === "unreadable") notes.push(s.api_key_message || "已保存的密钥无法解密，请重新设置。");
    tradeMessage("ct-alert", notes.join("  "));
    renderCollectionDetails(s);
    updateKeyControls();
  }

  async function refreshTradeTable() {
    if (!syncVisible() || !$("ct-details").open) return;
    try {
      await loadTradeTable();
      tradeMessage("ct-table-error", "");
    } catch (error) {
      if (error.name !== "AbortError" && syncVisible())
        tradeMessage("ct-table-error", "台账读取失败 · " + errorMessage(error), true);
    }
  }

  async function loadTradeSync() {
    clearTimeout(syncPoll);
    if (!syncVisible()) return;
    try {
      const status = await request("/comtrade/sync/status", {scope:"ct-sync-status"});
      if (!syncVisible()) return;
      const oldKeyState = savedKeyState();
      syncStatus = status;
      if (oldKeyState !== savedKeyState()) hideTradeKey(true);
      renderTradeSync();
    } catch (error) {
      if (error.name === "AbortError" || !syncVisible()) return;
      $("ct-sync-toggle").disabled = true;
      put("ct-phase", "连接中断");
      $("ct-phase").dataset.tone = "error";
      put("ct-summary", syncStatus?.server_time ? "实时状态暂不可用 · 上次确认 " + localTime(syncStatus.server_time) : "实时状态暂不可用。");
      $("ct-live-details").hidden = true;
      tradeMessage("ct-alert", "同步状态未确认，稍后自动重连。 " + errorMessage(error), true);
    }
    if (syncVisible()) syncPoll = setTimeout(() => loadComtrade(), syncStatus?.enabled ? 5000 : 15000);
  }

  async function toggleTradeSync() {
    if (!syncVisible() || syncBusy || $("ct-sync-toggle").disabled) return;
    const action = syncStatus.enabled ? "pause" : "start";
    syncBusy = true;
    $("ct-sync-toggle").disabled = true;
    hideTradeKey();
    tradeMessage("ct-result", "");
    try {
      await request("/comtrade/sync/" + action, {method:"POST", body:{}});
    } catch (error) {
      if (syncVisible()) tradeMessage("ct-result", "操作未确认 · " + errorMessage(error), true);
    } finally {
      syncBusy = false;
      if (syncVisible()) await loadTradeSync();
    }
  }

  async function loadComtrade(force = false) {
    if (workspace?.isPanel(tradeView)) return workspace.load(tradeView, force);
    if (tradeView === "analysis") return analysisController().load(new URLSearchParams(location.search), force);
    if (tradeView === "china") return chinaExportsController().load(new URLSearchParams(location.search), force);
    if (tradeView === "observations") return loadTradeObservations();
    return Promise.all([loadTradeSync(), refreshTradeTable()]);
  }
  function bindComtrade() {
    $("ct-sync-toggle").addEventListener("click", toggleTradeSync);
    $("ct-key-form").addEventListener("submit", saveTradeKey);
    $("ct-key-edit").addEventListener("click", editTradeKey);
    $("ct-key-eye").addEventListener("click", toggleTradeKey);
    $("ct-key").addEventListener("input", updateKeyControls);
    $("ct-key-form").addEventListener("focusout", (event) => {
      if (!event.relatedTarget || !$("ct-key-form").contains(event.relatedTarget)) hideTradeKey();
    });
    window.addEventListener("blur", () => hideTradeKey());
    window.addEventListener("pagehide", leaveTradeSync);
    $("ct-details").addEventListener("toggle", refreshTradeTable);
    $("ct-stat-run").addEventListener("click", () => statisticsController().run());
    $("ct-stat-prev").addEventListener("click", () => statisticsController().step(-1));
    $("ct-stat-next").addEventListener("click", () => statisticsController().step(1));
    $("ct-stat-group").addEventListener("change", () => tradeStats?.reset());
    $("ct-statistics").addEventListener("toggle", () => { if (!$("ct-statistics").open) tradeStats?.reset(); });
    $("ct-show-analysis").addEventListener("click", () => {
      if (tradeView === "analysis") return;
      const params = {trade_view: "analysis"};
      if (tradeView === "observations" && /^(?:\d{2}){1,3}$/.test($("ct-obs-code").value.trim())) {
        params.hs_code = $("ct-obs-code").value.trim();
        params.hs_version = $("ct-obs-classification").value.trim().toUpperCase() || "H6";
      }
      return navigateConsole(consolePath + queryString(params) + "#comtrade");
    });
    $("ct-show-china").addEventListener("click", () => {
      if (tradeView !== "china") return navigateConsole(consolePath + "?trade_view=china#comtrade");
    });
    $("ct-show-observations").addEventListener("click", () => {
      if (tradeView === "analysis") return analysisController().observations();
      if (workspace) return submitTradeObservationFilters();
      if (tradeView === "china") return navigateConsole(consolePath + "?trade_view=observations#comtrade");
      return setTradeView("observations").catch(showError);
    });
    $("ct-show-ledger").addEventListener("click", () => {
      if (location.search) return navigateConsole(consolePath + "#comtrade");
      return setTradeView("ledger").catch(showError);
    });
    $("ct-observation-form").addEventListener("submit", (event) => {
      event.preventDefault();
      return submitTradeObservationFilters();
    });
    for (const id of ["ct-obs-reporter", "ct-obs-partner", "ct-obs-flow", "ct-obs-from", "ct-obs-to", "ct-obs-code", "ct-obs-classification"]) {
      $(id).addEventListener("input", () => { tradeStats?.reset(); updateTradeHSBuilderLink(); });
    }
    for (const [id, step] of [["ct-observation-prev", -1], ["ct-observation-next", 1]]) {
      $(id).addEventListener("click", () => {
        tradeObservations.page += step;
        return loadTradeObservations();
      });
    }
    $("ct-hs-open").addEventListener("click", () => {
      if (!$("ct-hs-panel").hidden) return closeTradeHSCatalog();
      $("ct-hs-panel").hidden = false;
      $("ct-hs-open").setAttribute("aria-expanded", "true");
      setTradeHSEditions($("ct-hs-mode").value, $("ct-obs-classification").value.trim().toUpperCase());
      $("ct-hs-query").focus();
      return submitTradeHSCatalog();
    });
    $("ct-hs-close").addEventListener("click", closeTradeHSCatalog);
    $("ct-hs-form").addEventListener("submit", (event) => {
      event.preventDefault();
      return submitTradeHSCatalog();
    });
    $("ct-hs-mode").addEventListener("change", () => {
      setTradeHSEditions($("ct-hs-mode").value, "");
      return submitTradeHSCatalog();
    });
    $("ct-hs-version").addEventListener("change", submitTradeHSCatalog);
    for (const [id, step] of [["ct-hs-prev", -1], ["ct-hs-next", 1]]) {
      $(id).addEventListener("click", () => {
        tradeHSCatalog.page += step;
        return loadTradeHSCatalog();
      });
    }
    $("ct-view").addEventListener("change", () => { tradePage = 1; return refreshTradeTable(); });
    for (const [id, step] of [["ct-prev",-1],["ct-next",1]]) {
      $(id).addEventListener("click", () => { tradePage += step; return refreshTradeTable(); });
    }
  }

  bindComtrade();
  init();
})();
