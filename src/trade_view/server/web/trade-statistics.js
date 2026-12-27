(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const groupNames = {period:"月份", reporter:"报告国", partner:"伙伴国"};
  const stateNames = {complete:"样本完整", partial:"部分有值", unavailable:"无可用金额"};
  const hint = "沿用上方的商品与筛选。流向留空取进口，月份留空取该商品和流向最近采到的单月。";
  const currency = new Intl.NumberFormat("zh-CN", {maximumFractionDigits:2});
  const amount = value => Number.isFinite(value) ? currency.format(value) : "—";
  const date = value => value.slice(0,4) + "-" + value.slice(4);
  const monthIndex = value => Number(value.slice(0,4)) * 12 + Number(value.slice(4));
  function url(path, params) {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== "" && value != null) search.set(key, String(value));
    }
    return path+"?"+search;
  }
  function cell(value) {
    const item = document.createElement("td");
    if (value != null) item.textContent = String(value);
    return item;
  }

  function create({request, filters, fileButton, cancel}) {
    const pageSize = 25;
    let current = null, page = 1, epoch = 0;
    function reset(close = false) {
      ++epoch;
      current = null;
      cancel("ct-statistics");
      $("ct-stat-results").hidden = true;
      $("ct-stat-run").disabled = false;
      $("ct-stat-status").textContent = hint;
      if (close) $("ct-statistics").open = false;
    }
    function read() {
      const hs_code = $("ct-obs-code").value.trim(), hs_version = $("ct-obs-classification").value.trim().toUpperCase();
      if (!/^(?:\d{2}){1,3}$/.test(hs_code) || !/^H[0-6]$/.test(hs_version)) {
        throw new Error("请先在上方选择 2、4 或 6 位 HS 商品编码和对应版本（H0–H6）。");
      }
      const {flow_code,reporter_code,partner_code,period_from,period_to} = filters();
      if (flow_code && !["M","X"].includes(flow_code)) throw new Error("分组统计支持单一流向，请在上方选择进口 M 或出口 X。");
      if ((reporter_code && !/^[1-9]\d{0,3}$/.test(reporter_code)) ||
          (partner_code && !/^(?:0|[1-9]\d{0,3})$/.test(partner_code))) {
        throw new Error("请检查报告国和伙伴国代码。伙伴国 0 表示世界合计。");
      }
      if (period_from && period_to && monthIndex(period_to) - monthIndex(period_from) >= 36) {
        throw new Error("每次最多可统计 36 个月，请缩短上方的月份范围。");
      }
      return {hs_code,hs_version,flow_code:flow_code || "M",reporter_code,partner_code,
        period_from:period_from || period_to,period_to:period_to || period_from,group_by:$("ct-stat-group").value};
    }
    async function run() {
      reset();
      const sequence = epoch;
      try {
        const spec = read();
        $("ct-stat-run").disabled = true;
        if (!spec.period_from) {
          $("ct-stat-status").textContent = "正在查找该商品、版本和流向最近采到的月份…";
          const observed = await request(url("/comtrade/observations", {
            cmd_code:spec.hs_code,classification_code:spec.hs_version,flow_code:spec.flow_code,
            reporter_code:spec.reporter_code,partner_code:spec.partner_code,page:1,page_size:1,
          }), {scope:"ct-statistics"});
          if (sequence !== epoch) return;
          const latest = observed.items[0]?.period;
          if (!/^[1-9]\d{3}(0[1-9]|1[0-2])$/.test(latest || "")) {
            throw new Error("此商品和流向暂无已采明细，无法选择最近月份。可在上方指定月份查看目录覆盖。");
          }
          spec.period_from = spec.period_to = latest;
        }
        current = spec;
        page = 1;
        await loadPage(sequence);
      } catch (err) {
        if (sequence === epoch && err.name !== "AbortError") $("ct-stat-status").textContent = err.message;
      } finally {
        if (sequence === epoch) $("ct-stat-run").disabled = false;
      }
    }
    async function loadPage(sequence) {
      const spec = current;
      $("ct-stat-results").hidden = true;
      $("ct-stat-status").textContent = "正在核验来源并汇总…";
      const data = await request(url("/comtrade/statistics",{...spec,page,page_size:pageSize}),{scope:"ct-statistics"});
      if (sequence !== epoch) return;
      const pages = Math.max(1, Math.ceil(data.total/pageSize));
      if (page > pages) { page = pages; return loadPage(sequence); }

      const scope = spec.partner_code !== "" && spec.partner_code != null
        ? (Number(spec.partner_code) === 0 ? "世界合计" : "伙伴 "+spec.partner_code)
        : spec.group_by === "partner" ? "单列伙伴" : "世界合计";
      const span = spec.period_from === spec.period_to ? date(spec.period_to) : date(spec.period_from)+" 至 "+date(spec.period_to);
      $("ct-stat-status").textContent = [spec.hs_version+" · "+spec.hs_code, spec.flow_code==="X" ? "出口" : "进口", span,
        spec.reporter_code ? "报告国 "+spec.reporter_code : "本地目录中的报告国", scope].join("　");
      const cov = data.coverage;
      $("ct-stat-coverage").textContent = "样本含 "+cov.reporter_count+" 个报告方。应有 "+cov.expected_reporter_months+
        " 个报告国月，已核验 "+cov.verified_reporter_months+" 个，缺目录 "+cov.missing_catalog_reporter_months+
        " 个。完整合计要求样本内每个报告国月均有金额。";
      $("ct-stat-key").textContent = groupNames[spec.group_by];
      const body = $("ct-stat-rows");
      body.replaceChildren();
      for (const row of data.items) {
        const tr = document.createElement("tr"), sources = cell();
        const files = new Set();
        for (const entry of row.evidence_sample) {
          if (files.has(entry.file_id)) continue;
          files.add(entry.file_id);
          const link = fileButton(entry.file_id,"comtrade-file-"+entry.file_id+".parquet","#"+entry.file_id);
          link.title = "任务 #"+entry.task_id+" · "+date(entry.period)+" · 报告国 "+entry.reporter_code+" · 伙伴 "+entry.partner_code;
          sources.append(link);
        }
        if (!files.size) sources.textContent = "—";
        const name = spec.group_by === "period" ? date(String(row.key))
          : Number(row.key) === 0 ? "世界合计（0）" : row.label && row.label !== String(row.key) ? row.label+"（"+row.key+"）" : String(row.key);
        tr.append(cell(name),cell(amount(row.value_usd)),cell(amount(row.observed_value_usd)),
          cell(row.observed_reporter_months+" / "+row.expected_reporter_months),cell(stateNames[row.status] || row.status),sources);
        body.append(tr);
      }
      if (!data.items.length) {
        const tr = document.createElement("tr"), empty = cell("当前样本暂无符合条件的分组。");
        empty.colSpan = 6; tr.append(empty); body.append(tr);
      }
      $("ct-stat-page").textContent = "共 "+data.total+" 组 · 第 "+page+" / "+pages+" 页";
      $("ct-stat-prev").disabled = page <= 1; $("ct-stat-next").disabled = page >= pages;
      $("ct-stat-results").hidden = false;
    }
    async function step(delta) {
      if (!current) return;
      const sequence = ++epoch;
      page += delta;
      try { await loadPage(sequence); }
      catch (err) { if (sequence===epoch && err.name!=="AbortError") $("ct-stat-status").textContent=err.message; }
    }
    return {reset,run,step};
  }
  window.TradeViewStatistics = {create};
})();
