(() => {
  "use strict";

  const field = (name) => document.getElementById(`needs-${name}`);
  const api = document.body.dataset.api;
  const root = document.body.dataset.root;
  const keyName = "tradeview_api_key";
  const dialog = field("key-dialog");
  const queryNeedId = new URLSearchParams(location.search).get("need");
  const needId = queryNeedId && /^[a-f0-9]{64}$/.test(queryNeedId) ? queryNeedId : null;
  const pageSize = 50;
  const labels = {
    pending_check: "待核对", pending_release: "待发布确认", needs_collection: "待补采",
    queued: "已排队", pending_import: "待导入", ready: "已取得", no_record: "暂无可引用值",
    inapplicable: "口径不适用", error: "核对失败", withdrawn: "已撤回",
  };
  const timeFormat = new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "short",
  });
  let nextOffset = null;
  let version = 0;

  function key() {
    try {
      return sessionStorage.getItem(keyName) || "";
    } catch (_) {
      return "";
    }
  }

  function show(name, message = "") {
    const target = field(name);
    target.textContent = message;
    target.hidden = !message;
  }

  function readTime(time) {
    if (!time) return "—";
    const value = new Date(time);
    return Number.isNaN(value.getTime()) ? time : timeFormat.format(value);
  }

  async function request(path = "", method = "GET") {
    const secret = key();
    const response = await fetch(api + path, {
      method, cache: "no-store", credentials: "same-origin",
      headers: secret ? {"X-API-Key": secret} : {},
    });
    const body = await response.json().catch(() => null);
    if (!response.ok || body?.ok === false) {
      if (response.status === 401 && dialog) throw new Error("请检查连接设置中的 TradeView API Key。");
      throw new Error(body?.error?.message || body?.detail || `查询失败（HTTP ${response.status}）。`);
    }
    return body?.data || body;
  }

  function cell(row, text) {
    const node = document.createElement("td");
    node.textContent = text ?? "—";
    row.append(node);
    return node;
  }

  function rowFor(item) {
    const scope = item.query || {};
    const row = document.createElement("tr");
    const month = scope.period;
    const action = scope.flow_code === "X" ? "出口" : "进口";
    const metric = scope.metric === "import_share" ? "进口份额" : "金额";
    const source = scope.source === "gacc" ? "中国海关" : "UN Comtrade";
    const partner = scope.source === "gacc" ? String(scope.partner_code).padStart(3, "0") : scope.partner_code;
    cell(row, source);
    cell(row, month ? `${month.slice(0, 4)}-${month.slice(4)}` : null);
    cell(row, [scope.classification_code, scope.cmd_code, `${action}${metric}`, scope.currency].filter(Boolean).join(" · "));
    cell(row, `${scope.reporter_code ?? "—"} → ${partner ?? "—"}`);

    const stateCell = cell(row, "");
    const state = document.createElement("span");
    state.className = "needs-state";
    state.dataset.state = item.state;
    state.textContent = labels[item.state] || item.state;
    stateCell.append(state);
    if (item.reason) {
      const reason = document.createElement("span");
      reason.className = "needs-subtext";
      reason.textContent = item.reason;
      stateCell.append(reason);
    }
    if (item.state === "pending_import") {
      const link = document.createElement("a");
      link.className = "needs-subtext";
      link.href = `${root}/customs/`;
      link.textContent = "导入该口径";
      stateCell.append(link);
    }
    if (Number.isInteger(item.task_id) && item.task_id > 0) {
      const task = document.createElement("span");
      task.className = "needs-subtext";
      task.textContent = `采集任务 #${item.task_id}`;
      stateCell.append(task);
    }
    cell(row, readTime(item.checked_at));
    return row;
  }

  function paintRows(rows, {append = false} = {}) {
    const target = field("rows");
    if (!append) target.replaceChildren();
    if (!rows.length && !append) {
      const row = document.createElement("tr");
      cell(row, "暂无符合条件的观测需求。").colSpan = 6;
      target.append(row);
      return;
    }
    for (const item of rows) target.append(rowFor(item));
  }

  function addMetric(target, label, value) {
    const item = document.createElement("div");
    const term = document.createElement("dt");
    const definition = document.createElement("dd");
    term.textContent = label;
    definition.textContent = value;
    item.append(term, definition);
    target.append(item);
  }

  function paintOverview(view) {
    const sync = view.sync;
    const metrics = field("metrics");
    metrics.replaceChildren();
    addMetric(metrics, "上次成功", readTime(sync.last_success));
    addMetric(metrics, "同步位置", sync.cursor ?? "—");
    addMetric(metrics, "Comtrade 补采", sync.queue_enabled ? "已启用" : "未启用");
    for (const [state, count] of Object.entries(sync.counts || {})) {
      if (count > 0) addMetric(metrics, labels[state] || state, count);
    }
    field("sync-note").textContent = sync.last_error || (
      !sync.enabled ? "同步未启用。"
        : view.worker_running ? "后台持续拉取观测需求。" : "等待后台启动。"
    );
    field("run").hidden = !view.worker_running || !sync.enabled;
    field("panel").hidden = false;
  }

  async function refresh(offset = 0) {
    const requestVersion = ++version;
    field("more").disabled = true;
    show("alert");
    try {
      if (needId) {
        paintRows([await request(`/status/${needId}`)]);
        return;
      }
      const params = new URLSearchParams({limit: pageSize, offset});
      if (field("filter").value) params.set("state", field("filter").value);
      const view = await request(`?${params}`);
      if (requestVersion !== version) return;
      paintOverview(view);
      paintRows(view.items, {append: offset > 0});
      nextOffset = view.next_offset;
      field("more").hidden = nextOffset === null;
    } catch (error) {
      if (requestVersion === version) show("alert", error.message);
    } finally {
      if (requestVersion === version) field("more").disabled = false;
    }
  }

  field("run").addEventListener("click", async () => {
    field("run").disabled = true;
    try {
      await request("/run", "POST");
      show("notice", "已请求后台同步。");
      window.setTimeout(() => refresh(0), 1500);
    } catch (error) {
      show("alert", error.message);
    } finally {
      field("run").disabled = false;
    }
  });
  field("filter").addEventListener("change", () => refresh(0));
  field("more").addEventListener("click", () => {
    if (nextOffset !== null) refresh(nextOffset);
  });
  field("refresh").addEventListener("click", () => refresh(0));
  field("detail-refresh").addEventListener("click", () => refresh(0));
  if (dialog) {
    field("key-open").addEventListener("click", () => {
      dialog.returnValue = "";
      field("key").value = key();
      dialog.showModal();
    });
    dialog.addEventListener("close", () => {
      if (dialog.returnValue !== "save") return;
      const secret = field("key").value.trim();
      try {
        if (secret) sessionStorage.setItem(keyName, secret);
        else sessionStorage.removeItem(keyName);
      } catch (_) {
        show("alert", "无法保存连接设置。");
        return;
      }
      refresh(0);
    });
  }

  if (needId) {
    field("table-title").textContent = "观测详情";
    field("filters").hidden = true;
    field("detail-actions").hidden = false;
  }
  refresh(0);
})();
