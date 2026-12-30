(() => {
  "use strict";

  const get = (id) => document.getElementById(`customs-${id}`);
  const api = (document.body.dataset.rootPath || "") + "/api/v1/customs/imports";
  const form = get("upload");
  const check = get("confirm-check");
  const confirmButton = get("confirm");
  const keyName = "tradeview_api_key";
  const region = new Intl.DateTimeFormat("zh-CN", {
    dateStyle: "short", timeStyle: "short", timeZone: "Asia/Shanghai",
  });

  let pending = null;
  let nextBefore = null;
  let running = false;
  let requestedRevision, lastKey, record, detailRequest = 0;
  let versionRequest = 0;

  function readKey() {
    try { return sessionStorage.getItem(keyName) || ""; }
    catch (_) { return ""; }
  }

  function show(id, message = "") {
    const target = get(id);
    target.textContent = message;
    target.hidden = !message;
  }

  async function request(suffix = "", options = {}) {
    const key = readKey();
    const response = await fetch(api + suffix, {
      ...options, credentials: "same-origin", cache: "no-store",
      headers: { ...options.headers, ...(key ? { "X-API-Key": key } : {}) },
    });
    if (response.ok && options.headers?.Accept === "application/octet-stream") return response;
    let json;
    try { json = await response.json(); } catch (_) { /* The fallback reports the HTTP status. */ }
    if (!response.ok || json?.ok !== true) {
      const text = json?.error?.message || json?.detail;
      const authentication = response.status === 401 || response.status === 403;
      throw new Error(authentication
        ? "请在连接设置中检查 TradeView 管理 API Key。"
        : (typeof text === "string" ? text : `请求失败（HTTP ${response.status}）。`));
    }
    return json.data;
  }

  function tradingMonth(month) {
    return month ? `${month.slice(0, 4)}-${month.slice(4)}` : "—";
  }

  function displayTime(value) {
    if (!value) return "—";
    const instant = new Date(value);
    return Number.isNaN(instant.getTime()) ? value : region.format(instant);
  }

  function tableCell(row, value) {
    const cell = document.createElement("td");
    cell.textContent = value ?? "—";
    row.append(cell);
    return cell;
  }

  function putEmpty(body, columns, message) {
    const row = document.createElement("tr");
    row.className = "note-row";
    tableCell(row, message).colSpan = columns;
    body.append(row);
  }

  function relatedQueries(row, code, scope) {
    // National tariff lines and Customs partner IDs cannot be passed through as
    // international HS codes or Comtrade partner IDs.
    const cell = tableCell(row, "");
    cell.className = "customs-related";
    if (!/^H[0-6]$/.test(scope.classification_code) || !/^(?:\d{2}){1,3}$/.test(code)) {
      cell.textContent = "需核对国际 HS 编码";
      return;
    }
    const add = (view, label, params = {}) => {
      const link = document.createElement("a");
      const q = new URLSearchParams({trade_view:view, hs_code:code, hs_version:scope.classification_code, ...params});
      link.href = document.body.dataset.rootPath + "/console?" + q + "#comtrade";
      link.textContent = label;
      link.setAttribute("aria-label", code + " · " + label);
      cell.append(link);
    };
    add("observations", "月度明细", {reporter_code:"156", flow_code:scope.flow_code,
      period_from:scope.period, period_to:scope.period});
    if (code.length === 6) {
      add("gta", "政策");
      add("tariffs", "关税");
    }
  }

  function drawRows(target, rows, scope = null) {
    target.replaceChildren();
    if (!rows.length) putEmpty(target, scope ? 6 : 5, "文件中没有数据行。");
    for (const item of rows) {
      const row = document.createElement("tr");
      const quantity = (value, unit) => value == null ? null : `${value} ${unit || ""}`.trim();
      tableCell(row, item.source_row);
      tableCell(row, item.cmd_code);
      tableCell(row, item.amount);
      tableCell(row, quantity(item.quantity, item.quantity_unit));
      tableCell(row, quantity(item.secondary_quantity, item.secondary_quantity_unit));
      if (scope) relatedQueries(row, item.cmd_code, scope);
      target.append(row);
    }
  }

  function putList(id, messages) {
    const target = get(id);
    target.replaceChildren();
    for (const message of messages) {
      const item = document.createElement("li");
      item.textContent = message;
      target.append(item);
    }
  }

  function fillInfo(item, messages = []) {
    const scope = item.scope;
    const direction = scope.flow_code === "X" ? "出口" : "进口";
    return [
      item.filename, tradingMonth(scope.period), direction, `伙伴 ${scope.partner_code}`,
      `${scope.classification_code} · ${scope.hs_level} 位`, scope.currency,
      `${item.row_count} 行`, ...messages,
    ].join(" · ");
  }

  function options() {
    const source = new FormData(form);
    const rawPeriod = source.get("period");
    const period = rawPeriod.replace("-", "");
    const version = source.get("classification_code");
    const scope = {
      period, flow_code: source.get("flow_code"),
      classification_code: version === "domestic" ? `CNHS${rawPeriod.slice(0, 4)}` : version,
      partner_code: source.get("partner_code").trim(), currency: source.get("currency"),
      hs_level: Number(source.get("hs_level")), amount_scale: Number(source.get("amount_scale")),
      covered_codes: source.get("covered_codes").split(/[，,\s]+/).filter(Boolean),
    };
    const mapping = {};
    for (const [field, value] of source.entries()) {
      if (field.startsWith("map_") && value.trim()) mapping[field.slice(4)] = value.trim();
    }
    return {
      file: form.elements.namedItem("file").files[0],
      metadata: JSON.stringify({
        scope, source_url: source.get("source_url").trim(), published_at: source.get("published_at") || null,
        mapping, sheet: source.get("sheet").trim() || null, header_row: Number(source.get("header_row")),
      }),
    };
  }

  function uploadBody(file, metadata, token) {
    const body = new FormData();
    body.set("file", file, file.name);
    body.set("metadata", metadata);
    if (token) body.set("token", token);
    return body;
  }

  function clearPreview() {
    pending = null;
    get("preview").hidden = true;
    check.checked = false;
    confirmButton.disabled = true;
  }

  function setRunning(status) {
    running = status;
    get("preview-submit").disabled = running;
    confirmButton.disabled = running || !pending || !check.checked;
  }

  form.addEventListener("input", clearPreview);
  form.addEventListener("change", clearPreview);
  check.addEventListener("change", () => setRunning(running));
  form.elements.namedItem("classification_code").addEventListener("change", ({ target }) => {
    const domestic = target.value === "domestic";
    const level = form.elements.namedItem("hs_level");
    for (const choice of level.options) choice.disabled = (choice.value === "8") !== domestic;
    level.value = domestic ? "8" : "6";
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (running) return;
    clearPreview();
    show("error");
    show("status");
    const selected = options();
    if (selected.file.size > 20 * 1024 * 1024) {
      show("error", "文件超过 20 MB。请按统计月份或商品拆分原查询后再导出。");
      return;
    }
    setRunning(true);
    try {
      const result = await request("/preview", { method: "POST", body: uploadBody(selected.file, selected.metadata) });
      const currentSelection = options();
      if (selected.metadata !== currentSelection.metadata || selected.file !== form.elements.namedItem("file").files[0]) {
        return;
      }
      pending = { ...selected, token: result.token };
      show("preview-info", fillInfo(result));
      const lines = [...result.warnings];
      if (result.current) lines.push(`该口径已有版本 ${result.current.scope_version}。确认后保留旧版本。`);
      if (result.row_count > result.rows.length) lines.push(`显示前 ${result.rows.length} 行。`);
      const mapped = Object.entries(result.mapping).map(([name, column]) => `${mappingName[name] || name} → ${column}`);
      if (mapped.length) lines.push(`读取列：${mapped.join("、")}`);
      putList("preview-notes", lines);
      drawRows(get("preview-rows"), result.rows);
      get("preview").hidden = false;
    } catch (error) {
      show("error", error.message);
    } finally {
      setRunning(false);
    }
  });

  confirmButton.addEventListener("click", async () => {
    if (running || !pending || !check.checked) return;
    const checked = pending;
    setRunning(true);
    show("error");
    try {
      const result = await request("/commit", {
        method: "POST", body: uploadBody(checked.file, checked.metadata, checked.token),
      });
      clearPreview();
      show("status", result.duplicate
        ? `原表已归档，保留版本 ${result.scope_version}。`
        : `已保存版本 ${result.scope_version}，共 ${result.row_count} 行。`);
      await loadVersions();
    } catch (error) {
      clearPreview();
      show("error", error.message);
    } finally {
      setRunning(false);
    }
  });

  const mappingName = {
    cmd_code: "商品编码", amount: "金额", quantity: "第一数量", quantity_unit: "第一单位",
    secondary_quantity: "第二数量", secondary_quantity_unit: "第二单位", period: "数据年月",
    partner_code: "伙伴代码", flow_code: "贸易流向", currency: "币种", classification_code: "商品分类",
  };

  function versionButton(label, action) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "button secondary small";
    button.textContent = label;
    button.addEventListener("click", action);
    return button;
  }

  async function loadVersions(cursor = null) {
    const requestNumber = ++versionRequest;
    const status = get("more");
    status.disabled = true;
    try {
      const data = await request(cursor ? `?before=${encodeURIComponent(cursor)}` : "");
      if (requestNumber !== versionRequest) return;
      const target = get("list");
      target.replaceChildren();
      if (!data.items.length) putEmpty(target, 7, "暂无已导入文件。");
      for (const item of data.items) {
        const row = document.createElement("tr");
        const scope = item.scope;
        tableCell(row, tradingMonth(scope.period));
        tableCell(row, `${scope.flow_code === "X" ? "出口" : "进口"} · ${scope.partner_code}`);
        tableCell(row, `${scope.classification_code} · ${scope.currency}`);
        tableCell(row, item.filename);
        tableCell(row, `${item.scope_version} · ${item.row_count} 行`);
        tableCell(row, displayTime(item.imported_at));
        const actions = document.createElement("td");
        actions.append(versionButton("查看", () => readDetail(item.revision_id)),
          " ", versionButton("下载原表", () => download(item.revision_id, item.filename)));
        row.append(actions);
        target.append(row);
      }
      nextBefore = data.next_before;
      status.hidden = nextBefore == null;
    } catch (error) {
      if (requestNumber !== versionRequest) return;
      show("error", error.message);
    } finally {
      if (requestNumber === versionRequest) status.disabled = false;
    }
  }

  async function readDetail(id, scroll = true) {
    const run = ++detailRequest;
    show("error");
    try {
      const data = await request(`/${id}`);
      if (run !== detailRequest) return;
      requestedRevision = String(id);
      record({revision:id});
      const meta = get("detail-meta");
      meta.replaceChildren();
      const pairs = [
        ["范围", fillInfo(data, [`版本 ${data.scope_version}`])], ["来源网址", data.source_url],
        ["发布时间", data.published_at], ["归档时间（北京时间）", displayTime(data.imported_at)],
        ["工作表", data.sheet], ["标题行", data.header_row],
        ["SHA-256", data.sha256], ["明确覆盖的商品", data.scope.covered_codes.join("、")],
      ];
      for (const [name, value] of pairs) {
        const term = document.createElement("dt");
        term.textContent = name;
        const detail = document.createElement("dd");
        detail.textContent = value || "—";
        meta.append(term, detail);
      }
      drawRows(get("detail-rows"), data.rows, data.scope);
      get("detail").hidden = false;
      if (scroll) get("detail").scrollIntoView({ block: "nearest" });
    } catch (error) {
      show("error", error.message);
    }
  }

  async function download(id, filename) {
    show("error");
    try {
      const response = await request(`/${id}/original`, { headers: { Accept: "application/octet-stream" } });
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      show("error", error.message);
    }
  }

  get("refresh").addEventListener("click", () => {
    show("error");
    loadVersions();
  });
  async function openVersions() {
    await loadVersions();
    if (requestedRevision && /^[1-9]\d{0,18}$/.test(requestedRevision)) await readDetail(requestedRevision, false);
  }

  get("more").addEventListener("click", () => loadVersions(nextBefore));
  window.TradeCustoms = {
    async enter(params, force, key, update) {
      record = update;
      const revision = params.get("revision") || "";
      if (lastKey === key && revision === requestedRevision && !force) return;
      if (lastKey !== key) {
        ++versionRequest;
        get("list").replaceChildren();
        get("more").hidden = true;
        clearPreview();
      }
      lastKey = key;
      requestedRevision = revision;
      ++detailRequest;
      get("detail").hidden = true;
      show("error");
      if (document.body.dataset.requiresKey === "1" && !key) {
        putEmpty(get("list"), 7, "请先通过连接设置填写管理 API Key。");
        return;
      }
      await openVersions();
    }
  };
})();
