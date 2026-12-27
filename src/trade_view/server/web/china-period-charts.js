(() => {
  "use strict";

  const compact = new Intl.NumberFormat("zh-CN", {notation:"compact", maximumFractionDigits:1});
  const percent = new Intl.NumberFormat("zh-CN", {maximumFractionDigits:1});
  const series = [["top3", "#15816e", "前 3 大"], ["top5", "#4069a2", "前 5 大"]];
  const pct = value => value == null ? "—" : percent.format(value) + "%";
  const yoy = value => (value > 0 ? "+" : "") + pct(value);
  const unit = data => data.flow_code === "M" ? "进口" : "出口";
  const yoyReasons = {current_unavailable:"本期金额待核验", baseline_unavailable:"缺可比同期", zero_baseline:"上年同期为零，无法计算同比"};

  function create({get, el, shape, fmt, month, url, request, cancel, fileButton}) {
    function section(id, route, clear, paint) {
      const panel = get(id), status = get(id + "-status");
      let address, active = false, result, revision = 0;
      async function refresh() {
        if (!panel.open || !address || active || result) return;
        const token = ++revision;
        active = true;
        status.textContent = "正在核对月度贸易记录…";
        try {
          const data = await request(url("/comtrade/china-exports/" + route, address), {scope:id});
          if (token !== revision) return;
          status.textContent = data.items.length ? "" : "所选范围暂无月度数据。";
          paint(data);
          result = data;
        } catch (error) {
          if (token === revision && error.name !== "AbortError") status.textContent = error.message || "暂时无法读取数据。";
        } finally {
          if (token === revision) active = false;
        }
      }
      panel.addEventListener("toggle", refresh);
      return {set(next, force) {
        if (force || JSON.stringify(next) !== JSON.stringify(address)) {
          address = next;
          ++revision;
          active = false;
          result = null;
          cancel(id);
          clear();
          status.textContent = "";
        }
        panel.hidden = !next;
        refresh();
      }};
    }

    const graph = get("ce-concentration-chart");
    const ranking = get("ce-concentration-ranking");
    let concentrations, concentrationMonth, graphWidth;

    function renderRanking(row) {
      ranking.hidden = false;
      get("ce-concentration-title").textContent = month(row.period) + " · 已列伙伴排名";
      const total = row.world_usd;
      const view = row.reason ? [row.reason] : [];
      if (total != null) view.push("全球合计 " + fmt(total) + " 美元");
      if (row.unallocated_usd > 0) view.push("未分列 " + fmt(row.unallocated_usd) + " 美元");
      for (const [key, , label] of series) {
        const stat = row[key];
        if (stat.lower_bound_pct != null) view.push(label + (stat.share_pct == null ? " ≥" : " ") + pct(stat.lower_bound_pct));
      }
      const facts = get("ce-concentration-facts");
      facts.replaceChildren(el("span", view.join(" · ")));
      if (row.file_id) facts.append(fileButton(row.file_id, "全球合计来源", "Parquet #" + row.file_id));
      const entries = row.partners.map(item => {
        const tr = el("tr");
        const source = el("td");
        if (item.file_id) source.append(fileButton(item.file_id, "伙伴金额来源", "Parquet #" + item.file_id));
        tr.append(el("td", item.rank), el("th", item.partner_name + " (" + item.partner_code + ")"),
          el("td", fmt(item.observed_value_usd)), el("td", pct(item.share_pct)), source);
        tr.children[1].scope = "row";
        return tr;
      });
      if (!entries.length) {
        const tr = el("tr"), td = el("td", "该月暂无可列伙伴。", "empty-state");
        td.colSpan = 5;
        tr.append(td);
        entries.push(tr);
      }
      get("ce-concentration-rows").replaceChildren(...entries);
    }

    function drawConcentration(data) {
      graph.replaceChildren();
      if (!data.items.length) return;
      const width = Math.max(260, graph.clientWidth), height = 246;
      graphWidth = width;
      const left = 46, right = width-14, top = 17, bottom = 209, step = (right-left) / data.items.length;
      const x = index => left + (index + .5) * step;
      const y = value => bottom - value * (bottom-top) / 100;
      const svg = shape(graph, "svg", {viewBox:[0,0,width,height].join(" "),role:"group","aria-label":"贸易伙伴集中度趋势"});
      for (const level of [0,25,50,75,100]) {
        shape(svg,"line",{x1:left,x2:right,y1:y(level),y2:y(level),class:"cs-grid"});
        shape(svg,"text",{x:left-7,y:y(level)+4,"text-anchor":"end",class:"cs-tick"},level+"%");
      }
      const focus = shape(svg,"rect",{y:top,width:step,height:bottom-top,class:"cp-month-focus"});
      // Paint the smaller Top 3 dot last when the two values coincide.
      for (const [key,color] of [...series].reverse()) {
        let path = "", drawing = false;
        data.items.forEach((row,i) => {
          const value = row[key].share_pct;
          if (value == null) drawing = false;
          else {
            path += (drawing ? " L " : " M ") + x(i) + " " + y(value);
            drawing = true;
          }
        });
        shape(svg,"path",{d:path,fill:"none",stroke:color,"stroke-width":2});
        data.items.forEach((row,i) => {
          const {share_pct, lower_bound_pct} = row[key];
          if (lower_bound_pct == null) return;
          const exact = share_pct != null;
          shape(svg,"circle",{cx:x(i),cy:y(lower_bound_pct),r:key === "top3" ? 3 : 4.5,
            stroke:color,"stroke-width":1.6,fill:exact ? color : "#fff"});
        });
      }
      const stride = Math.ceil(62 / step);
      function select(index) {
        const row = data.items[index];
        concentrationMonth = row.period;
        focus.setAttribute("x", left + index*step);
        for (const hit of svg.querySelectorAll("[data-period]")) hit.setAttribute("aria-pressed", hit.dataset.period === row.period);
        renderRanking(row);
      }
      data.items.forEach((row,i) => {
        const last = i === data.items.length - 1;
        if (last || (i % stride === 0 && i + stride <= data.items.length - 1)) {
          const label = last || i === 0 || row.period.endsWith("01") ? month(row.period) : row.period.slice(4)+"月";
          const edge = last && step < 45;
          shape(svg,"text",{x:edge ? right : x(i),y:bottom+20,"text-anchor":edge ? "end" : "middle",class:"cs-tick"},label);
        }
        const parts = series.map(([key,,label]) => label + (row[key].share_pct == null && row[key].lower_bound_pct != null ? " ≥" : " ") +
          pct(row[key].lower_bound_pct));
        const caption = [month(row.period),row.reason || parts.join(" · ")].join(" · ");
        const hit = shape(svg,"rect",{x:left+i*step,y:top,width:step,height:bottom-top,fill:"transparent",
          tabindex:0,role:"button","aria-label":caption,"data-period":row.period,class:"cp-month-hit"});
        shape(hit,"title",{},caption);
        hit.addEventListener("click", () => select(i));
        hit.addEventListener("keydown", event => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            select(i);
          }
        });
      });
      const selected = data.items.findIndex(row=>row.period === concentrationMonth);
      const recent = data.items.findLastIndex(row=>row.top3.lower_bound_pct != null);
      select(selected >= 0 ? selected : recent >= 0 ? recent : data.items.length-1);
    }

    const c = section("ce-concentration", "concentration", () => {
      concentrations = null;
      concentrationMonth = "";
      graph.replaceChildren();
      ranking.hidden = true;
    }, data => {
      concentrations = data;
      if (data.items.length) {
        const span = month(data.period_from) + " 至 " + month(data.period_to);
        get("ce-concentration-status").textContent = span + " · " + data.classification_code
          + " · 占中国申报的同商品全球" + unit(data) + "额";
      }
      drawConcentration(data);
    });
    if (typeof ResizeObserver === "function") new ResizeObserver(() => {
      if (concentrations && graph.clientWidth > 0 && graph.clientWidth !== graphWidth) drawConcentration(concentrations);
    }).observe(graph);

    const heat = get("ce-seasonality-chart"), legend = get("ce-seasonality-legend");
    const metrics = get("ce-seasonality-metric"), years = get("ce-seasonality-years"), facts = get("ce-seasonality-facts");
    let seasonality, heatMonth, seasonScope;
    const color = (value, bound) => {
      if (!value || !bound) return "#f0f4f5";
      const alpha = .15 + .42 * Math.abs(value) / bound;
      return value < 0 ? "rgba(186,104,58," + alpha + ")" : "rgba(32,132,114," + alpha + ")";
    };

    function heatFacts(row) {
      heatMonth = row.period;
      const lines = [month(row.period), row.value_usd == null ? row.reason : "本期 " + fmt(row.value_usd) + " 美元",
        "上年同期 " + (row.baseline.value_usd == null ? row.baseline.reason : fmt(row.baseline.value_usd) + " 美元"),
        row.yoy_pct == null ? yoyReasons[row.yoy_status] : "同比 " + yoy(row.yoy_pct)];
      if (row.value_usd == null && row.observed_value_usd != null) lines.push("本期已观测 " + fmt(row.observed_value_usd) + " 美元");
      facts.replaceChildren(el("span", lines.filter(Boolean).join(" · ")));
      if (row.file_id) facts.append(fileButton(row.file_id, "本期文件", "Parquet #" + row.file_id));
      if (row.baseline.file_id) facts.append(fileButton(row.baseline.file_id, "同期文件", "Parquet #" + row.baseline.file_id));
      for (const button of heat.querySelectorAll("button")) button.setAttribute("aria-pressed", button.dataset.period === row.period);
    }

    function drawHeat(data) {
      heat.hidden = legend.hidden = !data.items.length;
      facts.replaceChildren();
      if (heat.hidden) return;
      const key = metrics.value, comparing = key === "yoy_pct";
      const format = comparing ? yoy : value => compact.format(value);
      const bound = Math.max(0, ...data.items.map(item=>Math.abs(item[key] ?? 0)));
      const marks = comparing ? [-bound, 0, bound] : [0, bound];
      legend.replaceChildren(...[...new Set(marks)].map(value => {
        const tag = el("span");
        tag.append(el("i"), el("span",format(value) + (comparing ? "" : " 美元")));
        tag.firstChild.style.background = color(value,bound);
        return tag;
      }), el("span", "斜纹 · " + (comparing ? "待核验或无可比同期" : "缺报或待核验"), "cp-gap-key"),
        el("span", "左右滑动查看所有月份", "cp-heat-swipe"));
      const columns = Array.from({length:12}, (_,i)=>String(i+1).padStart(2,"0"));
      get("ce-seasonality-head").replaceChildren(...["年份",...columns.map(m=>Number(m)+"月")].map(label=> {
        const th = el("th", label);
        th.scope = "col";
        return th;
      }));
      const byMonth = new Map(data.items.map(row=>[row.period,row]));
      const calendarYears = [...new Set(data.items.map(row=>row.period.slice(0,4)))].reverse();
      const rows = calendarYears.map(year=>{
        const tr = el("tr"), label = el("th",year);
        label.scope = "row";
        tr.append(label);
        for (const m of columns) {
          const entry = byMonth.get(year+m), td = el("td");
          if (!entry) {
            td.className = "cp-heat-unused";
            td.setAttribute("aria-label","超出所选期间");
          } else {
            const value = entry[key], known = value != null;
            const button = el("button", known ? format(value) : "—", known ? "" : "cp-heat-gap");
            button.type = "button";
            button.dataset.period = entry.period;
            button.dataset.status = known ? "verified" : comparing ? entry.yoy_status : entry.status;
            if (known) button.style.background = color(value,bound);
            const caption = known ? (comparing ? yoy(value) : fmt(value)+" 美元")
              : comparing ? yoyReasons[entry.yoy_status] : entry.reason;
            button.setAttribute("aria-label",month(entry.period) + " · " + caption);
            button.title = caption;
            button.addEventListener("click",()=>heatFacts(entry));
            td.append(button);
          }
          tr.append(td);
        }
        return tr;
      });
      get("ce-seasonality-rows").replaceChildren(...rows);
      const latest = data.items.findLast(row=>row[key] != null) || data.items.at(-1);
      heatFacts(byMonth.get(heatMonth) || latest);
    }

    const s = section("ce-seasonality", "seasonality", () => {
      seasonality = null;
      heatMonth = "";
      heat.hidden = legend.hidden = true;
      facts.replaceChildren();
    }, data => {
      seasonality = data;
      if (data.items.length) get("ce-seasonality-status").textContent = month(data.period_from) + " 至 " + month(data.period_to)
        + " · " + data.classification_code + " · 中国申报" + unit(data) + " · " + (data.partner_code ? "所选伙伴" : "全球");
      drawHeat(data);
    });
    function loadSeasonality(force) {
      s.set(seasonScope ? {...seasonScope,years:years.value} : null,force);
    }
    years.addEventListener("change",()=>loadSeasonality(false));
    metrics.addEventListener("change",()=>{if (seasonality) drawHeat(seasonality);});
    return {setContext(scope, months, force) {
      seasonScope = scope;
      c.set(scope && !scope.partner_code ? {...scope,months} : null,force);
      loadSeasonality(force);
    }};
  }

  window.TradeViewChinaPeriods = {create};
})();
