(() => {
  "use strict";
  const tables = {income:"利润表", balancesheet:"资产负债表", cashflow:"现金流量表", fina_indicator:"财务指标"};
  const ends = ["0331", "0630", "0930", "1231"];
  function node(tag, text, className) {
    const element = document.createElement(tag);
    if (text != null) element.textContent = text;
    if (className) element.className = className;
    return element;
  }
  function field(caption, input) {
    const label = node("label");
    label.append(node("span", caption), input);
    return label;
  }
  function btn(label, style = "button secondary small") {
    const b = node("button", label, style);
    b.type = "button";
    return b;
  }
  function option(value, label) {
    const opt = node("option", label);
    opt.value = value;
    return opt;
  }
  function grid(headers) {
    const wrapper = node("div", null, "table-wrap");
    const table = node("table"), head = node("thead"), row = node("tr"), body = node("tbody");
    for (const title of headers) row.append(node("th", title));
    head.append(row);
    table.append(head, body);
    wrapper.append(table);
    return {wrapper, body};
  }
  function row(body, values) {
    const tr = node("tr");
    for (const cell of values) {
      const td = node("td");
      if (typeof cell === "object" && cell !== null) td.append(cell);
      else td.textContent = cell == null ? "—" : String(cell);
      tr.append(td);
    }
    body.append(tr);
  }

  function mount(container, request, openJob) {
    if (!container) return {refresh() {}, leave() {}};
    const panel = node("details", null, "stock-advanced");
    const heading = node("summary", "季度财报 ");
    heading.append(node("small", "按报告期采集与查看"));
    panel.append(heading);
    const card = node("div", null, "card");
    const filters = node("div", null, "filter-grid");
    const year = node("select"), quarter = node("select"), scope = node("select"), input = node("input");
    const today = new Date();
    const now = new Date(today.getTime() + 8 * 3600000);
    const y = now.getUTCFullYear(), q = Math.floor(now.getUTCMonth() / 3);
    for (let i = y; i >= 1990; i--) year.append(option(String(i), String(i)));
    ["一季报", "半年报", "三季报", "年报"].forEach((s,i) => quarter.append(option(ends[i],s)));
    year.value = String(q ? y : y - 1);
    quarter.value = ends[(q + 3) % 4];
    scope.append(option("market","全市场（VIP）"),option("symbols","指定股票"));
    input.placeholder = "例如 000001.SZ, 600519.SH";
    const codeField = field("股票代码",input);
    codeField.hidden = true;
    filters.append(field("年份",year),field("报告期",quarter),field("采集范围",scope),codeField);
    const checks = node("div", null, "inline-actions");
    const selections = {};
    for (const [key, label] of Object.entries(tables)) {
      const check = node("input");
      check.type = "checkbox";
      check.checked = true;
      const tag = node("label");
      tag.append(check,document.createTextNode(label));
      selections[key] = check;
      checks.append(tag);
    }
    const status = node("p", "", "form-result"), jobText = node("span"), detail = btn("任务详情"), retry = btn("续采未完成项");
    const sync = btn("采集所选财报","button primary");
    const actions = node("div", null, "inline-actions");
    actions.append(sync,detail,retry,jobText);
    detail.hidden = retry.hidden = true;
    const coverage = grid(["报表", "季度库公司数", "保存版本数", "最晚公告日"]);
    const reports = grid(["股票代码","公告日","报表类型","主要指标"]);
    const display = node("div"), reportTitle = node("h3"), nav = node("div",null,"inline-actions");
    const prev = btn("上一页"), next = btn("下一页"), pageText = node("span");
    nav.append(prev,pageText,next);
    display.append(reportTitle,reports.wrapper,nav);
    display.hidden = true;
    card.append(filters,checks,actions,status,coverage.wrapper,display);
    panel.append(card);
    container.append(panel);
    let activeJob, table, page = 0, epoch = 0, detailEpoch = 0, timer, visible = false, busy = false, configured = false;
    const period = () => year.value + quarter.value;
    const codes = () => scope.value === "symbols" ? input.value.trim().split(/[\s,，;；]+/).filter(Boolean) : [];
    const isActive = () => !!activeJob && ["queued","running"].includes(activeJob.status);
    function buttons() {
      sync.disabled = !configured || busy || isActive() || !Object.values(selections).some(check => check.checked);
      retry.disabled = !configured || busy || isActive();
    }
    function leave() {
      clearTimeout(timer);
      visible = false;
      epoch++;
      detailEpoch++;
    }
    async function readReports() {
      const revision = ++detailEpoch;
      if (!table || !panel.open || !visible) return;
      const params = new URLSearchParams({period:period(),table,offset:String(page * 20),limit:"20"});
      if (codes().length) params.set("symbols", codes().join(","));
      try {
        const result = await request("/stocks/finance/reports?" + params,{scope:"finance-reports"});
        if (revision !== detailEpoch) return;
        display.hidden = false;
        reportTitle.textContent = tables[table] + " · " + result.metric_label;
        reports.body.replaceChildren();
        for (const r of result.items) row(reports.body,[r.ts_code,r.disclosure_date,r.report_type,
          r.metric == null ? null : Number(r.metric).toLocaleString("zh-CN",{maximumFractionDigits:4})]);
        pageText.textContent = result.total ? (page+1) + " / " + Math.ceil(result.total/20) + " 页" : "当前范围暂无记录";
        prev.disabled = page === 0;
        next.disabled = (page + 1) * 20 >= result.total;
      } catch (err) { if (revision === detailEpoch) status.textContent = err.message || "财报明细读取失败"; }
    }
    async function refresh() {
      visible = true;
      if (!panel.open || document.hidden) return;
      clearTimeout(timer);
      const revision = ++epoch;
      if (scope.value === "symbols" && !codes().length) {
        coverage.body.replaceChildren();
        display.hidden = true;
        status.textContent = "输入股票代码后可查看对应公司的财报。";
        return;
      }
      try {
        const requested = Object.keys(tables).filter(t => selections[t].checked);
        const params = new URLSearchParams({period:period(),tables:requested.join(",")});
        if (codes().length) params.set("symbols",codes().join(","));
        const result = await request("/stocks/finance/coverage?" + params,{scope:"finance-coverage"});
        if (revision !== epoch) return;
        coverage.body.replaceChildren();
        for (const item of result.items) {
          const label = btn(item.label, "text-button");
          label.addEventListener("click", () => { table = item.table; page = 0; readReports(); });
          row(coverage.body,[label,item.companies,item.versions,item.latest_disclosure]);
        }
        activeJob = requested.length && (scope.value === "market" || codes().length) ? result.latest_job || null : null;
        configured = result.configured;
        detail.hidden = !activeJob;
        retry.hidden = !activeJob || !["partial","failed","cancelled","interrupted"].includes(activeJob.status);
        const states = {running:"采集中",queued:"排队中",success:"已采集返回数据",partial:"部分完成",failed:"失败",interrupted:"已中断",cancelled:"已取消"};
        jobText.textContent = activeJob ? "最近任务 " + activeJob.payload.period + " · " + (states[activeJob.status] || activeJob.status)
            + " " + (activeJob.progress_current || 0) + "/" + (activeJob.progress_total || 0) : "";
        status.textContent = !configured ? "尚未配置 Tushare，已保存的财报仍可查看。" :
            (activeJob?.result?.message || (isActive() ? activeJob.current_item || "" : ""));
        buttons();
        if (table) await readReports();
      } catch (err) { if (revision === epoch) status.textContent = err.message || "财报覆盖读取失败"; }
      finally { if (epoch === revision && isActive()) timer = setTimeout(refresh,3500); }
    }
    async function submit(resume) {
      const symbols = codes();
      const selected = Object.keys(tables).filter(t => selections[t].checked);
      if (!resume && (!selected.length || (scope.value === "symbols" && !symbols.length))) {
        status.textContent = !selected.length ? "请选择报表。" : "请输入一个或多个股票代码。";
        return;
      }
      busy = true;
      buttons();
      try {
        const path = resume ? "/stocks/finance/retry/" + encodeURIComponent(activeJob.job_id) : "/stocks/finance/sync";
        const opts = {method:"POST"};
        if (!resume) opts.body = {period:period(), scope:scope.value, symbols, tables:selected};
        await request(path,opts);
        if (visible) await refresh();
      } catch (err) { status.textContent = err.message || "财报任务提交失败"; }
      finally { busy = false; buttons(); }
    }
    panel.addEventListener("toggle", () => { if (panel.open) refresh(); else leave(); });
    function clearSelection() {
      activeJob = null;
      detail.hidden = retry.hidden = true;
      status.textContent = jobText.textContent = "";
      buttons();
    }
    for (const control of [year,quarter,scope,input]) control.addEventListener("change", () => {
      clearSelection();
      codeField.hidden = scope.value !== "symbols";
      display.hidden = true;
      table = null; page = 0; detailEpoch++;
      refresh();
    });
    for (const check of Object.values(selections)) check.addEventListener("change", () => { clearSelection(); refresh(); });
    sync.addEventListener("click",() => submit(false));
    retry.addEventListener("click",() => submit(true));
    detail.addEventListener("click",() => { if (activeJob) openJob(activeJob.job_id); });
    prev.addEventListener("click",() => { if (page) { page--; readReports(); } });
    next.addEventListener("click",() => { page++; readReports(); });
    buttons();
    return {refresh,leave};
  }
  window.TradeViewStockFinance = {mount};
})();
