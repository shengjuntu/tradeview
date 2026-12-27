(() => {
  "use strict";

  const ns = "http://www.w3.org/2000/svg";
  const $ = id => document.getElementById(id);
  const money = new Intl.NumberFormat("zh-CN", {maximumFractionDigits:2});
  const compact = new Intl.NumberFormat("zh-CN", {notation:"compact", maximumFractionDigits:2});
  const percent = value => Number.isFinite(value) ? money.format(value) + "%" : "—";
  const amount = value => value == null ? "—" : compact.format(value);
  const month = value => value ? value.slice(0,4) + "-" + value.slice(4) : "";
  const exact = value => value == null ? "—" : money.format(value) + " 美元";

  function node(tag, text, classes) {
    const element = document.createElement(tag);
    if (text != null) element.textContent = text;
    if (classes) element.className = classes;
    return element;
  }

  function shape(parent, tag, attrs, label) {
    const element = document.createElementNS(ns, tag);
    for (const [name, value] of Object.entries(attrs)) element.setAttribute(name, String(value));
    if (label != null) element.textContent = label;
    parent.append(element);
    return element;
  }

  function blend(start, end, value) {
    return "rgb(" + start.map((component, i) => Math.round(component + (end[i] - component) * value)).join(",") + ")";
  }

  function drawScatter(data, picked, supplier, open) {
    const section = $("ta-scatter-section");
    const chart = $("ta-scatter");
    const facts = $("ta-scatter-facts");
    const rows = [...(data.scatter || [])].sort((a,b) => a.current_usd - b.current_usd || a.reporter_code - b.reporter_code);
    section.hidden = false;
    chart.replaceChildren();
    facts.textContent = `${rows.length} / ${data.coverage.total_markets} 个市场有可绘制的进口额和同比。基期为零或缺报时留在排名表。`;
    $("ta-scatter-legend-title").textContent = supplier + "供应份额";
    if (!rows.length) return;

    const width = Math.max(chart.clientWidth, 278), height = 290, left = 59, right = width - 15;
    const top = 19, bottom = 235;
    const positive = rows.filter(row => row.current_usd > 0).map(row => row.current_usd);
    const unit = positive.length ? Math.max(1, 10 ** (Math.floor(Math.log10(Math.min(...positive))) - 1)) : 1;
    const maxX = Math.max(1, ...rows.map(row => Math.log1p(row.current_usd / unit)));
    const maxY = Math.max(0, ...rows.map(row => row.growth_pct));
    const minY = Math.min(0, ...rows.map(row => row.growth_pct));
    const approximate = (maxY - minY) / 4 || 1;
    const base = 10 ** Math.floor(Math.log10(approximate));
    const step = base * [1,2,2.5,5,10].find(multiplier => multiplier >= approximate / base);
    const tickLo = Math.floor(minY / step);
    const tickHi = Math.ceil(maxY / step);
    const spanY = (tickHi - tickLo) * step || 1;
    const x = value => left + (right - left) * Math.log1p(value / unit) / maxX;
    const y = value => tickHi === tickLo ? (top + bottom) / 2
      : top + (bottom - top) * (tickHi * step - value) / spanY;
    const svg = shape(chart, "svg", {viewBox:`0 0 ${width} ${height}`, role:"group",
      "aria-label":"市场机会散点图，横轴进口额，纵轴同比增速"});

    const ticks = width < 510 ? 3 : 5;
    for (let i = 0; i <= ticks; i++) {
      const v = unit * Math.expm1(i * maxX / ticks);
      const sx = left + (right-left) * i / ticks;
      shape(svg,"line",{x1:sx,x2:sx,y1:top,y2:bottom,class:"td-gridline"});
      shape(svg,"text",{x:sx,y:bottom+18,"text-anchor":i === ticks ? "end" : "middle"},amount(v));
    }
    for (let tick = tickLo; tick <= tickHi; tick++) {
      const v = tick * step;
      shape(svg,"line",{x1:left,x2:right,y1:y(v),y2:y(v),class:"td-gridline"});
      const label = v !== 0 && Math.abs(v) < .01 ? v.toPrecision(2) + "%" : percent(v);
      shape(svg,"text",{x:left-5,y:y(v)+4,"text-anchor":"end"},label);
    }
    shape(svg,"line",{x1:left,x2:right,y1:y(0),y2:y(0),class:"td-zero"});
    shape(svg,"text",{x:right,y:height-3,"text-anchor":"end","class":"td-axis-title"},"进口额（美元，对数刻度含零）");
    shape(svg,"text",{x:left,y:11,"class":"td-axis-title"},"进口额同比");

    const marksByIndex = [];
    function describe(row) {
      return [row.reporter_desc || String(row.reporter_code), "进口额 " + exact(row.current_usd),
        "同比 " + percent(row.growth_pct), supplier + "份额 " + percent(row.share_pct)].join(" · ");
    }
    const selected = rows.findIndex(row => row.reporter_code === picked);
    const defaultFacts = facts.textContent;
    function show(row) { facts.textContent = row ? describe(row) : defaultFacts; }

    const labels = [];
    const first = selected >= 0 ? selected : rows.length - 1;
    const candidates = [rows[first], ...[...rows].sort((a,b) => Math.abs(b.growth_pct) - Math.abs(a.growth_pct)).slice(0,3)];
    const limit = width < 450 ? 2 : 4;
    for (const row of candidates) {
      if (labels.length === limit) break;
      const name = row.reporter_desc || String(row.reporter_code);
      const spot = {row, sx:x(row.current_usd), sy:y(row.growth_pct), name};
      if (!labels.some(label => Math.abs(label.sx-spot.sx) < 110 && Math.abs(label.sy-spot.sy) < 29)) labels.push(spot);
    }
    for (const [i,row] of rows.entries()) {
      const active = row.reporter_code === picked;
      const missing = !Number.isFinite(row.share_pct);
      const tone = missing ? "#fff" : blend([213,234,228],[15,106,93],Math.max(0,Math.min(row.share_pct,100))/100);
      const mark = shape(svg,"circle",{cx:x(row.current_usd),cy:y(row.growth_pct),r:active ? 7.5 : 6,
        fill:tone, stroke:active ? "#153749" : missing ? "#7b8b95" : "#42736d", "stroke-width":active ? 2.3 : 1.3,
        class:"td-market-point","data-reporter":row.reporter_code, role:"button",
        tabindex:i===first ? 0 : -1, "aria-label":describe(row)});
      shape(mark,"title",{},describe(row));
      marksByIndex.push(mark);
      mark.addEventListener("pointerenter",()=>show(row));
      mark.addEventListener("pointerleave",()=>show(rows[selected]));
      mark.addEventListener("focus",()=>show(row));
      mark.addEventListener("blur",()=>show(rows[selected]));
      mark.addEventListener("click",()=>open(row.reporter_code));
      mark.addEventListener("keydown",event => {
        if (["Enter"," "].includes(event.key)) {
          event.preventDefault();
          open(row.reporter_code);
        } else {
          const step = {ArrowLeft:-1,ArrowDown:-1,ArrowRight:1,ArrowUp:1}[event.key];
          if (!step) return;
          event.preventDefault();
          const next = marksByIndex[i + step];
          if (next) { mark.tabIndex=-1; next.tabIndex=0; next.focus(); }
        }
      });
    }
    for (const {sx,sy,name} of labels) {
      const short = name.length > 16 ? name.slice(0,15) + "…" : name;
      shape(svg,"text",{x:sx+(sx > width*.67 ? -9 : 9),y:sy < 32 ? sy+15 : sy-6,
        "text-anchor":sx > width*.67 ? "end" : "start",class:"td-point-label"},short);
    }
    show(rows[selected]);
  }

  const modes = {
    trade_usd:{label:"贸易额", tip:"本期进口与出口之和"},
    delta_usd:{label:"同比增减额", tip:"本期贸易额减上年同期贸易额"},
    balance_usd:{label:"贸易差额", tip:"本期出口减进口"},
  };

  function createMatrix({request, cancel, onCell}) {
    const panel = $("ce-matrix-panel");
    const loading = $("ce-matrix-status");
    let current, contextKey = "", result, revision = 0, pending = false;
    let forceRefresh = false;

    function showCell(cell,row,column,metric,months) {
      const value = cell[metric];
      const statement = value == null ? "待核验" : exact(value);
      const coverage = `核验 本期 ${cell.covered_current}/${months} 月 · 上年同期 ${cell.covered_baseline}/${months} 月`;
      const parts = [`HS ${row.code} ${row.name} × ${column.name}`, modes[metric].label + " " + statement, coverage];
      if (metric === "delta_usd" && cell.delta_reason === "member_mismatch") parts.push("区域报告成员范围有变化");
      if (value == null && (cell.observed_imports_usd != null || cell.observed_exports_usd != null)) {
        parts.push("本期已观测进口 " + exact(cell.observed_imports_usd) + "，出口 " + exact(cell.observed_exports_usd));
      }
      return parts.join(" · ");
    }

    function paint() {
      const head = $("ce-matrix-head");
      const body = $("ce-matrix-rows");
      const target = $("ce-matrix-facts");
      head.replaceChildren();
      body.replaceChildren();
      target.textContent = "";
      if (!result) return;
      const {products,partners,cells,months,window:w} = result;
      const metric = $("ce-matrix-metric").value;
      const signed = metric !== "trade_usd";
      const good = cells.filter(cell=>cell[metric] != null);
      const max = Math.max(0,...good.map(cell=>Math.abs(cell[metric])));
      const floor = signed ? -max : 0;
      $("ce-matrix-legend").hidden = !good.length;
      $("ce-matrix-ramp").className = signed ? "td-ramp td-ramp-signed" : "td-ramp";
      $("ce-matrix-low").textContent = amount(floor);
      $("ce-matrix-high").textContent = amount(max);
      $("ce-matrix-middle").textContent = signed && max ? "以 0 为中点" : "";
      loading.textContent = products.length && partners.length
        ? `${month(w.current_from)} 至 ${month(w.current_to)} · 上年同期 ${month(w.base_from)} 至 ${month(w.base_to)} · ${good.length}/${cells.length} 格有可核验的${modes[metric].label}`
        : "所选期间暂无可绘制的商品与伙伴。";
      const table = $("ce-matrix-table");
      table.hidden = !(products.length && partners.length);
      if (table.hidden) return;
      const top = node("tr");
      const corner = node("th","HS 商品");
      corner.scope="col";
      top.append(corner);
      for (const column of partners) {
        const heading = node("th",column.name);
        heading.scope = "col";
        top.append(heading);
      }
      head.append(top);
      const keys = [];
      for (const [i,row] of products.entries()) {
        const tr = node("tr");
        const label = node("th");
        label.scope="row";
        label.append(node("strong",row.code),node("span",row.name));
        tr.append(label);
        const rowKeys = [];
        for (const [j,column] of partners.entries()) {
          const cell = cells[i*partners.length+j];
          const value = cell[metric];
          const td = node("td");
          const title = showCell(cell,row,column,metric,months);
          const toggle = node("button",amount(value), "td-cell");
          toggle.type="button";
          toggle.tabIndex = i===0 && j===0 ? 0 : -1;
          toggle.dataset.code=row.code;
          toggle.dataset.partner=column.key;
          toggle.title = title;
          toggle.setAttribute("aria-label", title);
          if (value == null) toggle.classList.add("td-no-value");
          else {
            const share = max ? Math.abs(value)/max : 0;
            toggle.style.backgroundColor = blend([246,249,248],value < 0 ? [179,71,45] : [16,109,94],share);
            if (share > .64) toggle.classList.add("td-cell-light");
          }
          toggle.addEventListener("pointerenter",()=>{target.textContent=title;});
          toggle.addEventListener("focus",()=>{target.textContent=title;});
          toggle.addEventListener("click",()=>onCell(row.code,column.key,result));
          toggle.addEventListener("keydown",event => {
            const offset = {ArrowLeft:[0,-1],ArrowRight:[0,1],ArrowUp:[-1,0],ArrowDown:[1,0]}[event.key];
            if (!offset) return;
            event.preventDefault();
            const next = keys[i+offset[0]]?.[j+offset[1]];
            if (next) { toggle.tabIndex=-1; next.tabIndex=0; next.focus(); }
          });
          td.append(toggle);
          tr.append(td);
          rowKeys.push(toggle);
        }
        keys.push(rowKeys);
        body.append(tr);
      }
      target.textContent = modes[metric].tip + " · 单位美元。斜纹表示待核验。";
    }

    function invalidate() {
      ++revision;
      cancel("ce-matrix");
      pending=false;
    }

    async function refresh() {
      if (!current || panel.hidden || !panel.open || pending) return;
      const params = new URLSearchParams(Object.entries(current).filter(([,v])=>v != null && v !== ""));
      params.set("limit",$("ce-matrix-size").value);
      const next = params.toString();
      if (next===contextKey && result && !forceRefresh) return paint();
      const token=++revision;
      pending=true;
      result=null;
      forceRefresh=false;
      paint();
      $("ce-matrix-table").hidden=true;
      $("ce-matrix-legend").hidden=true;
      loading.textContent="正在读取两期商品与伙伴记录…";
      try {
        const response=await request("/comtrade/china-exports/matrix?" + next,{scope:"ce-matrix"});
        if (revision!==token) return;
        result=response;
        contextKey=next;
        paint();
      } catch (error) {
        if (revision===token && error.name!=="AbortError") loading.textContent=error.message || "热力图暂时无法加载。";
      } finally {
        if (revision===token) pending=false;
      }
    }

    function setContext(params, force=false) {
      if (force || JSON.stringify(params)!==JSON.stringify(current)) invalidate();
      forceRefresh ||= force;
      current=params;
      panel.hidden=!params;
      if (params) refresh();
    }

    panel.addEventListener("toggle",()=> { if (panel.open) refresh(); else invalidate(); });
    $("ce-matrix-metric").addEventListener("change",paint);
    $("ce-matrix-size").addEventListener("change",()=>{invalidate();refresh();});
    return {setContext};
  }

  window.TradeViewDiscovery = {drawScatter, createMatrix};
})();
