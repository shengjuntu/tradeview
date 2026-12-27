(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const ns = "http://www.w3.org/2000/svg";
  const inks = {china:"#147b6c",us:"#4169a1",eu:"#9a5d2f",asean:"#825099",japan:"#b34b61",korea:"#476e77",india:"#66751d",australia:"#735744"};
  const statusText = {verified:"已核验",partial:"部分覆盖",unavailable:"无可用数据"};
  const number = new Intl.NumberFormat("zh-CN",{maximumFractionDigits:2});
  const integer = new Intl.NumberFormat("zh-CN",{maximumFractionDigits:0});
  const fmt = value => value == null ? "—" : number.format(value);
  const money = value => value == null ? "—" : value >= 1e8
    ? integer.format(value/1e8) + " 亿美元"
    : fmt(value) + " 美元";
  const month = value => value ? value.slice(0,4) + "-" + value.slice(4) : "";
  const ratio = edge => edge.observed_pairs + " / " + edge.expected_pairs;
  const keyOf = edge => edge.origin + "-" + edge.destination;

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }

  function svgEl(parent, tag, attrs, value) {
    const node = document.createElementNS(ns,tag);
    for (const [key, val] of Object.entries(attrs)) node.setAttribute(key,String(val));
    if (value != null) node.textContent = value;
    parent.append(node);
    return node;
  }

  const tau = 2*Math.PI, cx = 302, cy = 260, radius = 175;
  function point(r, a) {
    return (cx + r*Math.cos(a)).toFixed(2) + " " + (cy + r*Math.sin(a)).toFixed(2);
  }

  function arc(r, from, to) {
    return " A " + r + " " + r + " 0 " + (to-from > Math.PI ? 1 : 0) + " 1 " + point(r,to);
  }

  function layout(groups, edges) {
    const nodes = groups.map(group => ({...group, edges:edges.filter(edge => edge.origin===group.key || edge.destination===group.key)}));
    const weights = 2*edges.reduce((sum,edge)=>sum+edge.observed_value_usd,0);
    const gutter = .064, floor = weights ? .14 : tau/nodes.length-gutter;
    const scale = weights ? (tau-nodes.length*(gutter+floor))/weights : 0;
    let cursor = -Math.PI/2;
    const ribbons = new Map(edges.map(edge => [keyOf(edge),{}]));
    for (const [index,node] of nodes.entries()) {
      const span = node.edges.reduce((sum,edge)=>sum+edge.observed_value_usd*scale,0);
      if (index===0) cursor -= (floor+span)/2;
      node.start = cursor;
      node.end = node.start+floor+span;
      cursor = node.end+gutter;
      let start = node.start+floor/2;
      // Keep the outbound segments together and the inbound segments together.
      const ordered = [...node.edges].sort((a,b)=>Number(a.destination===node.key)-Number(b.destination===node.key));
      for (const edge of ordered) {
        const end = start+edge.observed_value_usd*scale;
        const side = edge.origin===node.key ? "out" : "in";
        ribbons.get(keyOf(edge))[side] = {start,end};
        start = end;
      }
    }
    return {nodes,ribbons};
  }

  function chordPath(out, inbound) {
    const tip = (inbound.start+inbound.end)/2;
    const from = point(radius,out.start);
    return "M " + from + arc(radius,out.start,out.end)
      + " Q " + cx + " " + cy + " " + point(radius-18,inbound.start)
      + " L " + point(radius-1,tip) + " L " + point(radius-18,inbound.end)
      + " Q " + cx + " " + cy + " " + from + " Z";
  }

  function create({request,cancel,fileButton}) {
    const panel = $("ta-regional"), form = $("rt-form"), chart = $("rt-chart"), status = $("rt-status");
    const result = $("rt-result"), detail = $("rt-detail");
    let active = false, query, data, contextKey, epoch = 0, detailEpoch = 0, pending = false;
    const base = "/comtrade/analysis/regional-trade?";
    const names = keys => Object.fromEntries(keys.map(row=>[row.key,row.name]));
    const label = (edge, labels) => labels[edge.origin] + " → " + labels[edge.destination];
    const showData = (edge, labels) => label(edge,labels) + " · " + money(edge.observed_value_usd) + " · " + statusText[edge.coverage_status];

    function clearDetail() {
      ++detailEpoch;
      cancel("regional-detail");
      detail.hidden = true;
      $("rt-detail-months").replaceChildren();
    }

    function paintChart(payload, labels) {
      chart.replaceChildren();
      const edges = payload.edges.filter(edge=>edge.observed_value_usd > 0);
      $("rt-hover").textContent = edges.length ? "点弦查看逐月金额、报告方和来源文件。" : "所选范围暂无核验到的正值流量，已报零值和覆盖情况见明细。";
      if (!edges.length) return;
      const {nodes,ribbons} = layout(payload.groups,edges);
      const svg = svgEl(chart,"svg",{viewBox:"0 0 604 520",role:"group","aria-label":"有向区域贸易弦图"});
      svgEl(svg,"circle",{cx,cy,r:radius+14,fill:"#eef4f5",stroke:"#d9e6e7","stroke-width":1});
      for (const edge of [...edges].sort((a,b)=>b.observed_value_usd-a.observed_value_usd)) {
        const {out,in:inbound} = ribbons.get(keyOf(edge));
        const caption = showData(edge,labels);
        const node = svgEl(svg,"path",{d:chordPath(out,inbound),class:"rt-chord "+edge.coverage_status,fill:inks[edge.origin],
          stroke:inks[edge.origin],role:"button",tabindex:0,"aria-label":caption,"aria-pressed":false,"data-flow":keyOf(edge)});
        svgEl(node,"title",{},caption);
        const preview = () => { $("rt-hover").textContent = caption; };
        node.addEventListener("pointerenter",preview);
        node.addEventListener("focus",preview);
        node.addEventListener("click",()=>inspect(edge,labels));
        node.addEventListener("keydown",event=>{
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            inspect(edge,labels);
          }
        });
      }
      for (const node of nodes) {
        svgEl(svg,"path",{d:"M "+point(radius+5,node.start)+arc(radius+5,node.start,node.end),class:"rt-region",
          stroke:inks[node.key],opacity:node.edges.length ? 1 : .45});
        const a = (node.start+node.end)/2;
        const align = Math.cos(a);
        svgEl(svg,"text",{x:cx+208*align,y:cy+211*Math.sin(a),"dominant-baseline":"middle",
          "text-anchor":Math.abs(align)<.14 ? "middle" : align>0 ? "start" : "end",class:"rt-label"},node.name);
      }
    }

    function paint(payload) {
      result.hidden = false;
      const labels = names(payload.groups);
      const window = payload.period_from === payload.period_to ? month(payload.period_to)
        : month(payload.period_from) + " 至 " + month(payload.period_to);
      status.textContent = payload.period_to ? [window,payload.classification_code,
        payload.cmd_code === "TOTAL" ? "全部商品" : "HS " + payload.cmd_code,"出口方申报 · 美元"].join(" · ")
        : "所选区域和版本暂无已发布月份。";
      $("rt-coverage").replaceChildren(...payload.coverage.map(group=>{
        const node = el("li"), name = el("strong",group.name), counts = el("span",
          "已核验 " + group.verified_reporter_months + " / " + group.expected_reporter_months + " 个报告方月份");
        name.style.color = inks[group.key];
        node.append(name,counts);
        return node;
      }));
      paintChart(payload,labels);
      const ranked = [...payload.edges].sort((a,b)=>(b.observed_value_usd ?? -1)-(a.observed_value_usd ?? -1));
      $("rt-table").replaceChildren(...ranked.map(edge=>{
        const tr = el("tr"), th = el("th"), button = el("button",label(edge,labels),"text-button");
        th.scope = "row";
        button.type = "button";
        button.dataset.flow = keyOf(edge);
        button.setAttribute("aria-pressed","false");
        button.addEventListener("click",()=>inspect(edge,labels));
        th.append(button);
        tr.append(th,el("td",fmt(edge.observed_value_usd)),el("td",ratio(edge)),
          el("td",statusText[edge.coverage_status],"rt-"+edge.coverage_status));
        return tr;
      }));
    }

    function monthly(data) {
      const last = data.findLastIndex(row=>row.observed_value_usd != null);
      return data.map((row,i)=>{
        const item = el("details",null,"rt-month");
        item.open = i === (last < 0 ? data.length-1 : last);
        item.append(el("summary",month(row.period) + " · " + money(row.observed_value_usd)
          + " · " + ratio(row) + " · " + statusText[row.coverage_status]));
        const table = el("table",null,"ta-numbers"), wrap = el("div",null,"table-scroll");
        wrap.tabIndex = 0;
        wrap.setAttribute("aria-label",month(row.period)+" 出口报告方");
        const header = el("tr"), head = el("thead"), body = el("tbody");
        for (const heading of ["出口报告方代码","已观测金额（美元）","伙伴覆盖","核验说明与来源"]) {
          const cell = el("th",heading);
          cell.scope = "col";
          header.append(cell);
        }
        head.append(header);
        for (const report of row.reporters) {
          const record = el("tr"), name = el("th",report.reporter_code);
          name.scope = "row";
          const source = el("td");
          if (report.reason) source.append(el("span",report.reason,"rt-reason"));
          for (const id of report.file_ids) {
            source.append(fileButton(id,"区域贸易来源","Parquet #"+id));
          }
          record.append(name,el("td",fmt(report.observed_value_usd)),el("td",ratio(report)),source);
          body.append(record);
        }
        table.append(head,body);
        wrap.append(table);
        item.append(wrap);
        return item;
      });
    }

    async function inspect(edge, labels) {
      if (!data || !data.period_to) return;
      const token = ++detailEpoch;
      const selected = keyOf(edge);
      for (const node of result.querySelectorAll("[data-flow]")) {
        node.setAttribute("aria-pressed",node.dataset.flow === selected);
      }
      detail.hidden = false;
      $("rt-detail-title").textContent = label(edge,labels);
      const note = $("rt-detail-status"), box = $("rt-detail-months");
      note.textContent = "正在追溯逐月报告…";
      box.replaceChildren();
      detail.scrollIntoView({block:"nearest"});
      const params = {...query,end_period:data.period_to,origin:edge.origin,destination:edge.destination};
      try {
        const response = await request(base+new URLSearchParams(params),{scope:"regional-detail"});
        if (token !== detailEpoch) return;
        const found = response.edges[0];
        note.textContent = "所选区间已观测 " + money(found.observed_value_usd) + " · 双边月份覆盖 " + ratio(found);
        box.replaceChildren(...monthly(found.by_month));
      } catch(error) {
        if (token === detailEpoch && error.name !== "AbortError") note.textContent = error.message;
      }
    }

    function inputs() {
      const regions = [...form.querySelectorAll("input[name='rt-region']:checked")].map(box=>box.value).join(",");
      const filters = {regions,cmd_code:$("rt-code").value.trim() || "TOTAL",classification_code:$("rt-edition").value,
        months:$("rt-months").value};
      const end = $("rt-end").value.replace("-","");
      if (end) filters.end_period = end;
      return filters;
    }

    async function load() {
      if (!active || !panel.open) return;
      const filters = inputs();
      if (filters.regions.split(",").length < 2) {
        ++epoch;
        pending = false;
        data = null;
        cancel("regional-trade");
        clearDetail();
        result.hidden = true;
        status.textContent = "请至少选择两个区域。";
        return;
      }
      const token = ++epoch;
      pending = true;
      query = filters;
      data = null;
      status.textContent = "正在核对所选区域的本地出口记录…";
      result.hidden = true;
      clearDetail();
      try {
        const payload = await request(base+new URLSearchParams(query),{scope:"regional-trade"});
        if (token !== epoch) return;
        data = payload;
        paint(payload);
      } catch(error) {
        if (token === epoch && error.name !== "AbortError") status.textContent = error.message;
      } finally {
        if (token === epoch) pending = false;
      }
    }

    form.addEventListener("submit",event=>{event.preventDefault();load();});
    panel.addEventListener("toggle",()=>{if (panel.open && !data && !pending) load();});
    return {
      setContext(filters, force) {
        const key = JSON.stringify([filters.cmd_code,filters.classification_code,filters.end_period]);
        active = true;
        if (key !== contextKey) {
          contextKey = key;
          $("rt-code").value = /^(?:\d{2}){1,3}$/.test(filters.cmd_code) ? filters.cmd_code : "";
          $("rt-edition").value = /^H[0-6]$/.test(filters.classification_code) ? filters.classification_code : "H6";
          $("rt-end").value = month(filters.end_period);
          if (panel.open) load();
        } else if (panel.open && (force || (!data && !pending))) load();
      },
      leave() {
        active = false;
        data = null;
        pending = false;
        result.hidden = true;
        status.textContent = "";
        ++epoch;
        cancel("regional-trade");
        clearDetail();
      },
    };
  }

  window.TradeViewRegionalTrade = {create};
})();
