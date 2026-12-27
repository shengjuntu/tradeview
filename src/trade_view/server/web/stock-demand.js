/* Independently requested data is fetched only when this section is opened. */
(() => {
  "use strict";
  const stateNames = {success: "已完成", partial: "部分完成", empty: "未返回记录", failed: "失败",
    interrupted: "已中断", running: "采集中", queued: "已排队", cancelled: "已取消"};
  const pdfStates = {not_requested: "仅索引", exists: "已保存", downloaded: "已保存", failed: "下载失败",
    missing_url: "无附件链接", missing_file: "文件缺失"};
  const kindLabels = {"company_graph.announcements": "公告", "fundamentals.dividend": "分红送股",
    "fundamentals.forecast": "业绩预告", "fundamentals.express": "业绩快报", "fundamentals.fina_audit": "审计意见",
    "fundamentals.disclosure_date": "披露计划"};
  const fmt = value => String(value || "").slice(0, 10).replace(/^(\d{4})(\d\d)(\d\d)$/, "$1-$2-$3");
  const number = new Intl.NumberFormat("zh-CN");
  function node(tag, label, style) {
    const piece = document.createElement(tag);
    if (label != null) piece.textContent = label;
    if (style) piece.className = style;
    return piece;
  }
  function dates(days) {
    const day = new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
    const start = new Date(day + "T00:00:00Z");
    start.setUTCDate(start.getUTCDate() - days + 1);
    return [start.toISOString().slice(0, 10), day];
  }
  function mount(root, request, openJob) {
    if (!root) return;
    root.innerHTML = `<details class="card stock-demand"><summary>公告与专项采集</summary>
      <form class="demand-form">
        <label>数据类型<select id="stock-demand-dataset"></select></label>
        <label data-source>公告来源<select id="stock-demand-provider"><option value="cninfo">巨潮资讯</option><option value="tushare">Tushare 公告（独立权限）</option></select></label>
        <label>股票代码<input id="stock-demand-symbols" required placeholder="如 000001，600519" autocomplete="off"></label>
        <label>采集范围<select id="stock-demand-range"><option value="7">最近 7 天</option><option value="30">最近 30 天</option><option value="90">最近 90 天</option><option value="custom">自选日期</option></select></label>
        <label data-custom hidden>开始日期<input type="date" id="stock-demand-start"></label>
        <label data-custom hidden>结束日期<input type="date" id="stock-demand-end"></label>
        <label data-source class="demand-check"><input type="checkbox" id="stock-demand-pdf">同时下载 PDF</label>
        <button class="button secondary" id="stock-demand-submit" type="submit">采集所选范围</button>
      </form>
      <p class="help" data-scope></p><p class="notice danger" role="alert" data-error hidden></p>
      <div class="demand-status" aria-live="polite" data-status></div>
      <div class="demand-bar"><h3>最近采集记录</h3><button type="button" class="text-button" data-refresh>刷新</button></div>
      <div class="table-scroll"><table><thead><tr><th>股票</th><th>采集范围</th><th>结果</th><th>记录数</th><th>原因与操作</th></tr></thead><tbody data-history></tbody></table></div>
      <div class="demand-pages" data-hpage></div>
      <div class="demand-bar"><h3>已入库公告</h3><label>股票筛选<input type="search" data-doc-symbol placeholder="六位代码" aria-label="筛选已入库公告"></label></div>
      <div class="table-scroll"><table><thead><tr><th>公告日</th><th>股票</th><th>标题</th><th>来源</th><th>PDF</th></tr></thead><tbody data-docs></tbody></table></div>
      <div class="demand-pages" data-dpage></div>
    </details>`;
    const get = selector => root.querySelector(selector);
    const details = get("details"), form = get("form"), dataset = get("#stock-demand-dataset");
    const range = get("#stock-demand-range"), start = get("#stock-demand-start"), end = get("#stock-demand-end");
    const submit = get("#stock-demand-submit"), error = get("[data-error]");
    let visible = true, timer, generation = 0, busy = false, historyPage = 0, docsPage = 0, currentJob;
    for (const [value, label] of Object.entries(kindLabels)) dataset.add(new Option(label, value));
    function updateFields() {
      const ann = dataset.value === "company_graph.announcements", custom = range.value === "custom";
      for (const el of root.querySelectorAll("[data-source]")) el.hidden = !ann;
      for (const el of root.querySelectorAll("[data-custom]")) el.hidden = !custom;
      start.required = end.required = custom;
      if (!custom || !start.value) [start.value, end.value] = dates(custom ? 7 : Number(range.value));
      get("[data-scope]").textContent = dataset.value === "fundamentals.disclosure_date"
        ? "按计划披露日筛选。" : ann && !get("#stock-demand-pdf").checked ? "采集公告标题、披露日和原文链接。" : "按公告日期采集。";
    }
    function button(label, handler) {
      const b = node("button", label, "text-button"); b.type = "button";
      b.addEventListener("click", handler); return b;
    }
    function pages(el, page, total, step, select) {
      el.replaceChildren();
      if (!total) return;
      el.append(node("span", (page * step + 1) + "–" + Math.min((page + 1) * step, total) + " / " + number.format(total)));
      if (page > 0) el.append(button("上一页", () => select(page - 1)));
      if ((page + 1) * step < total) el.append(button("下一页", () => select(page + 1)));
    }
    function placeholder(body, msg) {
      const tr = node("tr"), td = node("td", msg, "muted"); td.colSpan = 5; tr.append(td); body.append(tr);
    }
    const active = job => job && ["running","queued"].includes(job.status);
    function showError(message) { error.textContent = message || ""; error.hidden = !message; }
    function paintJob(job) {
      const box = get("[data-status]"); box.replaceChildren(); submit.disabled = busy || !!active(job);
      if (!job) return;
      const scope = job.payload || {};
      const symbol = job.current_item && /^\d{6}$/.test(job.current_item) ? " · " + job.current_item : "";
      box.append(node("span", (kindLabels[scope.dataset] || "专项") + " · " + (stateNames[job.status] || job.status) +
        " · " + (job.progress_current || 0) + " / " + (job.progress_total || scope.symbols?.length || 0) + " 只" + symbol));
      box.append(button("任务详情", () => openJob(job.job_id)));
      if (["interrupted", "cancelled"].includes(job.status)) {
        box.append(button("续采未完成股票", () => send("/collection/specialized/resume/" + encodeURIComponent(job.job_id))));
      }
    }
    function history(records) {
      const body = get("[data-history]"); body.replaceChildren();
      if (!records.items?.length) placeholder(body, "该类型还没有采集记录");
      for (const item of records.items || []) {
        const row = node("tr"), action = node("td", item.error || "", "wrap");
        if (["failed","partial","interrupted"].includes(item.status) && item.retryable !== false) {
          const retry = button("重试此范围", () => send("/collection/specialized/retry/" + encodeURIComponent(item.attempt_id)));
          retry.disabled = !!active(currentJob); action.append(retry);
        }
        row.append(node("td", item.symbol), node("td",fmt(item.start_date)+" 至 "+fmt(item.end_date)),
          node("td",stateNames[item.status] || item.status),node("td", number.format(item.rows || 0)),action); body.append(row);
      }
      pages(get("[data-hpage]"), historyPage, records.total, 10, page => {historyPage = page; refresh();});
    }
    function docs(data) {
      const body = get("[data-docs]"); body.replaceChildren();
      if (!data.items?.length) placeholder(body, "当前范围尚无已入库公告");
      for (const item of data.items || []) {
        const row = node("tr"), title = node("td", "", "wrap");
        if (/^https?:\/\//i.test(item.url || "")) {
          const a = node("a", item.title || "原文"); a.href = item.url; a.target = "_blank"; a.rel = "noopener noreferrer"; title.append(a);
        } else title.textContent = item.title || "—";
        row.append(node("td",fmt(item.ann_date)), node("td",item.symbol), title,
          node("td",item.source_type === "cninfo" ? "巨潮" : item.source_type === "tushare_anns_d" ? "Tushare" : item.source_type),
          node("td",pdfStates[item.pdf_status] || item.pdf_status || "—")); body.append(row);
      }
      pages(get("[data-dpage]"), docsPage, data.total, 10, page => {docsPage = page; refresh();});
    }
    async function refresh() {
      visible = true; clearTimeout(timer); const ticket = ++generation;
      if (!details.open) return;
      try {
        const symbol = get("[data-doc-symbol]").value.trim(), key = encodeURIComponent(dataset.value);
        const [jobs, records, stored] = await Promise.all([
          request("/jobs/query?job_type=stock_scoped_collection&limit=1", {scope:"demand-job"}),
          request("/collection/specialized/history?dataset="+key+"&limit=10&offset="+historyPage*10,{scope:"demand-history"}),
          request("/collection/specialized/announcements?limit=10&offset="+docsPage*10+(symbol?"&symbol="+encodeURIComponent(symbol):""),{scope:"demand-docs"})
        ]);
        if (ticket !== generation) return;
        currentJob = jobs.items?.[0]; paintJob(currentJob); history(records); docs(stored); showError("");
      } catch (e) {
        if (ticket === generation && e.name !== "AbortError") showError(e.message);
      } finally {
        if (ticket === generation && visible && details.open && active(currentJob)) timer = setTimeout(refresh, 3000);
      }
    }
    function leave() { visible = false; generation++; clearTimeout(timer); }
    async function send(path, body) {
      if (busy) return;
      busy = true; submit.disabled = true; showError("");
      try {
        const reply = await request(path, {method:"POST", body:body || {}});
        currentJob = reply.job; historyPage = docsPage = 0;
        if (visible && details.open) {paintJob(currentJob); await refresh();}
      } catch (e) {showError(e.message);}
      finally {busy = false; submit.disabled = !!active(currentJob);}
    }
    form.addEventListener("submit", event => {
      event.preventDefault(); updateFields();
      const symbols = get("#stock-demand-symbols").value.split(/[,，、\s]+/).filter(Boolean);
      if (!symbols.length || start.value > end.value) {showError("请填写股票代码并检查起止日期。"); return;}
      return send("/collection/specialized/scoped", {dataset:dataset.value, symbols, start_date:start.value,
        end_date:end.value, provider:get("#stock-demand-provider").value,
        download_pdf:dataset.value === "company_graph.announcements" && get("#stock-demand-pdf").checked});
    });
    details.addEventListener("toggle", () => details.open ? refresh() : leave());
    range.addEventListener("change",updateFields); get("#stock-demand-pdf").addEventListener("change",updateFields);
    dataset.addEventListener("change", () => {updateFields();historyPage=0;refresh();});
    get("[data-refresh]").addEventListener("click",refresh);
    get("[data-doc-symbol]").addEventListener("change",() => {docsPage=0;refresh();});
    updateFields(); return {refresh,leave};
  }
  window.TradeViewStockDemand = {mount};
})();
