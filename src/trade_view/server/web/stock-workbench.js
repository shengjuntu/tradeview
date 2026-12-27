/* Stock sync summary and job polling. All displayed database counts come from the read API. */
(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const numeric = new Intl.NumberFormat("zh-CN");
  const count = value => value == null ? "—" : numeric.format(value);
  const active = job => job && ["running", "queued"].includes(job.status);
  const labels = {
    queued: "排队中", running: "同步中", success: "同步完成", partial: "部分完成",
    partial_failed: "部分完成", failed: "同步失败", interrupted: "已中断", cancelled: "已取消"
  };

  const stageNames = {stock_basic: "股票名单", calendar: "交易日历", daily: "日线", daily_basic: "每日指标"};
  const exchanges = {SSE: "上交所", SZSE: "深交所", BSE: "北交所"};
  const stageStates = {success: "已完成", synced: "已入库", skipped: "本次跳过", cached: "已复用", partial: "部分完成",
    failed: "失败", empty: "空返回", running: "执行中", pending: "待处理", blocked: "受阻", interrupted: "已中断"};


  function marketDate(value) {
    const date = String(value || "");
    return date.replace(/^(\d{4})(\d{2})(\d{2})$/, "$1-$2-$3");
  }
  function detail(id, text) {
    $(id).textContent = text || "";
    $(id).hidden = !text;
  }
  function errorText(error) {
    return typeof error === "string" ? error : error?.message || "";
  }

  function create({request, openJob, refreshChart}) {
    let overview = null;
    let job = null;
    let timer;
    let epoch = 0;
    let visible = false;
    let sending = false;
    let confirmed = false;
    let lastCoverage = 0;
    let stageJobId = null;
    let savedStages = [];

    function buttonState() {
      const button = $("stock-sync-button");
      button.disabled = !confirmed || sending || !!active(job) || overview?.tushare_configured === false;
      $("stock-include-basic").disabled = button.disabled;
      if (sending) button.textContent = "正在提交…";
      else if (active(job)) button.textContent = job.status === "queued" ? "已排队" : "正在更新…";
      else if (overview?.retry_items?.length || ["partial", "partial_failed", "interrupted", "cancelled", "failed"].includes(job?.status)) {
        button.textContent = "继续同步基础行情";
      } else button.textContent = "同步基础行情";
    }
    function renderCoverage(data) {
      const latest = marketDate(data.latest_date);
      const first = marketDate(data.first_date);
      $("stock-latest-date").textContent = latest || "暂无";
      $("stock-latest-count").textContent = count(data.latest_stock_count);
      $("stock-total-rows").textContent = count(data.total_rows);
      let history = latest ? "库中记录从 " + first + " 至 " + latest : "标准库尚无日线记录";
      if (data.legacy_file_count > 0) history += " · 另有 " + count(data.legacy_file_count) + " 个旧日线文件，可查看个股";
      $("stock-history-note").textContent = history;
      const days = data.recent_days || [];
      $("stock-recent-days").hidden = !days.length;
      $("stock-recent-table").replaceChildren(...days.map(day => {
        const row = document.createElement("tr");
        for (const text of [marketDate(day.trade_date), count(day.stock_count)]) {
          const cell = document.createElement("td");
          cell.textContent = text;
          row.append(cell);
        }
        return row;
      }));
      const scope = data.window || {};
      const target = marketDate(scope.target_trade_date);
      const initial = scope.initial_window_days ? "首次覆盖近 " + count(scope.initial_window_days) + " 个自然日" : "首次自动选择日期";
      $("stock-window").textContent = target
        ? "本次目标交易日 " + target + (latest ? " · 自动补采缺口" : " · " + initial)
        : (latest ? "自动补采缺口" : initial) + "，同步时核对交易日历。";
      detail("stock-config-note", data.tushare_configured === false
        ? "服务器尚未配置 " + (data.token_env || "TUSHARE_TOKEN") + "。配置后可更新，本地 K 线仍可查看。"
        : "");
    }
    function renderStages() {
      const result = job?.result || {};
      const stages = result.stages || (job?.job_id && stageJobId === job.job_id ? savedStages : []);
      const visibleStages = stages.filter(stage => stage.status !== "skipped" || !job?.payload?.stage);
      detail("stock-stages", visibleStages.map(stage => {
        let state = stageStates[stage.status] || stage.status;
        if (stage.status === "success" && stage.skipped && !stage.attempted) state = "已复用";
        if (stage.status === "running" && ["cancelled", "interrupted"].includes(job?.status)) state = "中途停止";
        return (stageNames[stage.stage] || stage.stage) + " " + state;
      }).join(" · "));
      const panel = $("stock-issues");
      // Reconciled on the server across the last batch and its individual repairs.
      // While the current job is finishing, keep its terminal error visible in the job line.
      const issues = overview?.retry_items || [];
      if (!issues.length || active(job)) { panel.hidden = true; return; }
      if (panel.dataset.jobId !== job?.job_id) panel.open = true;
      panel.dataset.jobId = job?.job_id || "";
      panel.hidden = false;
      $("stock-issues-label").textContent = "待补采 " + count(issues.length) + " 项";
      $("stock-issue-list").replaceChildren(...issues.map(issue => {
        const scope = {job_id: issue.job_id, stage: issue.stage};
        for (const field of ["trade_date", "exchange", "start_date", "end_date"]) {
          if (issue[field]) scope[field] = issue[field];
        }
        const label = [stageNames[issue.stage], exchanges[issue.exchange] || issue.exchange,
          marketDate(issue.trade_date), [marketDate(issue.start_date), marketDate(issue.end_date)].filter(Boolean).join(" 至 ")
        ].filter(Boolean).join(" ");
        const li = document.createElement("li");
        const reason = document.createElement("span");
        reason.textContent = [label, issue.message || errorText(issue.error) || stageStates[issue.status]].filter(Boolean).join(" · ");
        const action = document.createElement("button");
        action.type = "button";
        action.className = "button secondary small";
        action.textContent = "单独补采";
        action.setAttribute("aria-label", "单独补采 " + label);
        action.disabled = sending || !confirmed || overview?.tushare_configured === false;
        action.addEventListener("click", () => submit(scope));
        li.append(reason, action);
        return li;
      }));
    }
    function renderJob() {
      const chip = $("stock-job-chip");
      const progress = $("stock-progress");
      const status = job?.status;
      chip.className = "chip " + (status && Object.hasOwn(labels, status) ? status.replace("partial_failed", "partial") : "neutral");
      chip.textContent = status ? labels[status] || status : "暂无同步任务";
      const scope = job?.result?.retry || job?.payload?.retry || job?.payload;
      if (scope?.stage) chip.textContent = (stageNames[scope.stage] || scope.stage) + "补采 · " + chip.textContent;
      $("stock-job-detail").hidden = !job?.job_id;
      progress.hidden = !active(job);
      let pieces = [];
      let reason = "";
      if (!status) {
        pieces.push(overview?.total_rows ? "已有本地数据" : "可同步股票名单、交易日历与日线");
      } else if (active(job)) {
        if (job.progress_total > 0) {
          progress.max = job.progress_total;
          progress.value = job.progress_current || 0;
          pieces.push("进度 " + count(job.progress_current || 0) + " / " + count(job.progress_total));
        } else {
          progress.removeAttribute("value");
          pieces.push(status === "queued" ? "等待后台执行" : "正在准备交易日历与数据");
        }
        if (job.current_item) {
          const item = job.current_item;
          pieces.push(stageNames[item] || exchanges[item] || marketDate(item));
        }
        if (job.failed_count) pieces.push(count(job.failed_count) + " 项失败");
      } else {
        const result = job.result || {};
        if (!scope?.stage || scope.stage === "daily") {
          if (result.downloaded_days != null) pieces.push("日线写入 " + count(result.downloaded_days) + " 天");
          if (result.skipped_days != null) pieces.push("已确认 " + count(result.skipped_days) + " 天");
          if (result.empty_days) pieces.push("空返回 " + count(result.empty_days) + " 天");
          if (result.failed_days) pieces.push("失败 " + count(result.failed_days) + " 天");
          if (result.pending_days) pieces.push("待补 " + count(result.pending_days) + " 天");
        } else {
          const stage = (result.stages || []).find(item => item.stage === scope.stage);
          if (stage?.message) pieces.push(stage.message);
        }
        if (job.finished_at) pieces.push("服务时间 " + job.finished_at.replace("T", " ").slice(0, 16));
        const firstFailed = (result.days || []).find(day => day.error);
        reason = errorText(result.error) || errorText(job.error) || errorText(firstFailed?.error);
        if (!reason && status === "interrupted") reason = "服务中断。再次更新会核对已保存的交易日。";
        if (!reason && status === "cancelled") reason = "采集已停止。再次更新可继续补齐。";
        if (!reason && status !== "success") reason = result.message || job.message || "";
        if (result.reference_warning && reason !== result.reference_warning) reason = [reason, result.reference_warning].filter(Boolean).join(" · ");
      }
      if (scope?.trade_date) pieces.unshift(marketDate(scope.trade_date));
      if (scope?.stage === "stock_basic" && scope.exchanges?.length) pieces.unshift(scope.exchanges.map(exchange => exchanges[exchange] || exchange).join("、"));
      if (scope?.stage === "calendar" && scope.start_date && scope.end_date) pieces.unshift(marketDate(scope.start_date) + " 至 " + marketDate(scope.end_date));
      $("stock-job-note").textContent = pieces.join(" · ");
      renderStages();
      detail("stock-job-reason", reason);
      buttonState();
    }
    async function readStages(current) {
      const id = job?.job_id;
      if (!id || job.result || !["running", "interrupted", "cancelled"].includes(job.status)) return;
      let response;
      try {
        response = await request("/jobs/" + encodeURIComponent(id) + "/items?limit=4", {scope: "stock-stages"});
      } catch (error) {
        if (current === epoch && error.name !== "AbortError") detail("stock-stages", "阶段明细暂时无法读取");
        return;
      }
      if (current !== epoch || id !== job?.job_id) return;
      stageJobId = id;
      savedStages = (response.items || []).filter(item => stageNames[item.item_key] && item.detail?.stage === item.item_key)
        .map(item => item.detail);
      renderStages();
    }
    async function readCoverage(current) {
      const data = await request("/stocks/overview", {scope: "stock-overview"});
      if (current !== epoch) return;
      overview = data;
      lastCoverage = Date.now();
      confirmed = true;
      job = data.latest_job || null;
      renderCoverage(data);
      renderJob();
      await readStages(current);
    }
    function warn(error, prefix) {
      if (error?.name !== "AbortError") detail("stock-sync-error", prefix + (errorText(error) || "请刷新后重试。"));
    }
    function schedule() {
      clearTimeout(timer);
      if (visible && !document.hidden && active(job)) timer = setTimeout(poll, 3500);
    }
    async function poll() {
      if (!visible || document.hidden || !active(job)) return;
      const current = epoch;
      try {
        const response = await request("/jobs/" + encodeURIComponent(job.job_id), {scope: "stock-job-poll"});
        if (current !== epoch) return;
        job = response;
        renderJob();
        detail("stock-sync-error", "");
        if (!active(job) || Date.now() - lastCoverage > 15000) {
          if (!active(job)) refreshChart();
          await readCoverage(current);
        } else await readStages(current);
      } catch (error) {
        if (current === epoch) {
          const finished = !active(job);
          if (finished) { confirmed = false; buttonState(); renderStages(); }
          warn(error, finished ? "任务已结束，入库数据暂未能重新核对。请刷新。" : "暂时无法读取进度，将自动重试。");
        }
      } finally {
        if (current === epoch) schedule();
      }
    }
    async function refresh() {
      visible = true;
      clearTimeout(timer);
      const current = ++epoch;
      try {
        await readCoverage(current);
        if (current === epoch) detail("stock-sync-error", "");
      } catch (error) {
        if (current === epoch) {
          confirmed = false;
          buttonState();
          if (!overview) {
            $("stock-window").textContent = "同步范围尚未读到";
            $("stock-job-chip").textContent = "状态未确认";
          }
          warn(error, overview ? "显示上次读取的数据，刷新失败。" : "本地行情状态读取失败。");
        }
      } finally {
        if (current === epoch) schedule();
      }
    }
    function leave() {
      visible = false;
      ++epoch;
      clearTimeout(timer);
    }
    $("stock-job-detail").addEventListener("click", () => { if (job?.job_id) return openJob(job.job_id); });
    async function submit(retryScope) {
      if (sending || active(job) || !confirmed || overview?.tushare_configured === false) return;
      sending = true;
      buttonState();
      renderStages();
      detail("stock-sync-error", "");
      try {
        const path = retryScope ? "/stocks/sync/retry" : "/stocks/sync";
        const options = $("stock-include-basic").checked ? {include_daily_basic: true} : {};
        const response = await request(path, {method: "POST", body: retryScope || options});
        if (!response.job?.job_id) throw new Error("服务器未返回任务编号，请刷新确认。");
        job = response.job;
        if (visible) {
          ++epoch;
          renderJob();
          if (active(job)) await poll();
          else { await refresh(); refreshChart(); }
        }
      } catch (error) {
        if (visible) {
          // A lost response can follow a committed POST. Reattach to the server's latest job.
          await refresh();
          if (!active(job) || error.status) warn(error, error.status ? "提交失败。" : "提交结果待确认。");
        }
      } finally {
        sending = false;
        buttonState();
        renderStages();
      }
    }
    $("stock-sync-button").addEventListener("click", () => submit());
    return {refresh, leave};
  }
  window.TradeViewStockWorkbench = {create};
})();
