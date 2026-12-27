(() => {
  "use strict";

  const $ = id => document.getElementById(id);
  const ns = "http://www.w3.org/2000/svg";
  const compact = new Intl.NumberFormat("zh-CN", {notation:"compact", maximumFractionDigits:2});
  const full = new Intl.NumberFormat("zh-CN", {maximumFractionDigits:2});
  const palette = ["#378e7e", "#5d8db9", "#db9a62", "#9380b2", "#82a968", "#b16e77",
    "#75a9aa", "#b4a56d", "#7285ad", "#ab895f", "#d49cba", "#7e9384"];
  const money = value => value == null ? "—" : full.format(value) + " 美元";
  const signed = value => (value > 0 ? "+" : "") + money(value);
  const ym = value => value ? value.slice(0,4) + "-" + value.slice(4) : "";
  const formatRange = (start,end) => start === end ? ym(end) : [ym(start), ym(end)].filter(Boolean).join(" 至 ");

  function el(tag, value, cls) {
    const node = document.createElement(tag);
    if (value != null) node.textContent = value;
    if (cls) node.className = cls;
    return node;
  }

  function svgNode(parent, tag, attrs, value) {
    const node = document.createElementNS(ns,tag);
    for (const [key, attr] of Object.entries(attrs)) node.setAttribute(key, String(attr));
    if (value != null) node.textContent = value;
    parent.append(node);
    return node;
  }

  function units(value) {
    const max = Math.abs(value);
    return max >= 1e8 ? [1e8,"亿美元"] : max >= 1e4 ? [1e4,"万美元"] : [1,"美元"];
  }

  function tickGrid(svg,g,steps,y,label) {
    for (const value of steps) {
      const sy = y(value);
      svgNode(svg,"line",{x1:g.left,x2:g.right,y1:sy,y2:sy,class:value === 0 ? "cs-axis-zero" : "cs-grid"});
      svgNode(svg,"text",{x:g.left-6,y:sy+4,"text-anchor":"end",class:"cs-tick"},label(value));
    }
  }

  function drawWaterfall(data, onProduct) {
    const graph = $("ce-waterfall");
    const facts = $("ce-waterfall-facts");
    const summary = $("ce-waterfall-summary");
    graph.replaceChildren();
    facts.textContent = "";
    const waterfall = data.waterfall;
    if (!waterfall) {
      summary.textContent = "两期差额或成员范围待核验，暂无法分解。";
      return;
    }
    const steps = waterfall.steps;
    const first = steps[0], last = steps[steps.length-1];
    const totals = `上年同期 ${signed(first.value_usd)} · 本期 ${signed(last.value_usd)} · 同比变动 ${signed(waterfall.change_usd)}`;
    summary.textContent = totals;
    facts.textContent = "绿色表示正贡献，棕色表示负贡献。点商品可继续下钻。";
    const width = Math.max(276,graph.clientWidth);
    const height = 239, g = {left:47, right:width-10, top:22, bottom:196};
    const values = steps.flatMap(row => [row.from_usd,row.to_usd]);
    const min = Math.min(0,...values), max = Math.max(0,...values);
    const [divisor,unit] = units(Math.max(max, Math.abs(min)));
    const y = value => max === min ? (g.top+g.bottom)/2
      : g.bottom-(value-min)*(g.bottom-g.top)/(max-min);
    const layout = (g.right-g.left)/steps.length;
    const x = i => g.left+(i+.5)*layout;
    const barWidth = Math.min(64,layout*.65);
    const svg = svgNode(graph,"svg",{viewBox:`0 0 ${width} ${height}`,role:"group",
      "aria-label":"本期与上年同期贸易差额瀑布图"});
    const ticks = [...new Set([min, 0, max])];
    if (min === 0 && max) ticks.push(max/2);
    if (max === 0 && min) ticks.push(min/2);
    tickGrid(svg,g,ticks,y,value=>compact.format(value/divisor));
    svgNode(svg,"text",{x:g.left,y:13,class:"cs-tick"},unit);
    const shortLabels = {baseline:"同期",current:"本期",other:"其余",unallocated:layout < 39 ? "未拆" : "未分解"};
    for (const [i, step] of steps.entries()) {
      const {from_usd:from,to_usd:to,value_usd:value} = step;
      const color = step.kind === "total" ? "#395d78" : step.kind === "unallocated" ? "#899ca5"
        : value < 0 ? "#b05f42" : "#238576";
      const caption = `${step.kind === "product" ? "HS " + step.key + " · " : ""}${step.name} · ${signed(value)}`
        + (step.kind === "total" ? "" : " · 累计差额 " + signed(to));
      if (i < steps.length-1) svgNode(svg,"line",{x1:x(i)+barWidth/2,x2:x(i+1)-barWidth/2,
        y1:y(to),y2:y(to),class:"cs-connector"});
      const attrs = {x:x(i)-barWidth/2,y:Math.min(y(from),y(to))-(from === to ? 1 : 0),
        width:barWidth,height:Math.max(2,Math.abs(y(from)-y(to))),fill:color,rx:2,class:"cs-waterfall-step",
        "data-step":step.key,"data-from":from,"data-to":to};
      const interactive = step.kind === "product";
      const group = svgNode(svg,"g",interactive ? {role:"button",tabindex:0,"aria-label":caption,class:"cs-step-link"} : {});
      svgNode(group,"rect",attrs);
      svgNode(group,"title",{},caption);
      if (interactive) {
        group.addEventListener("click",()=>onProduct(step.key));
        group.addEventListener("keydown",event=>{
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            onProduct(step.key);
          }
        });
      }
      group.addEventListener("pointerenter",()=>{facts.textContent=caption;});
      group.addEventListener("focus",()=>{facts.textContent=caption;});
      if (width >= 580) {
        const label = (value > 0 ? "+" : "") + compact.format(value/divisor);
        const sy = Math.max(g.top+1, Math.min(y(from),y(to))-5);
        svgNode(svg,"text",{x:x(i),y:sy,"text-anchor":"middle",class:"cs-tick"},label);
      }
      svgNode(svg,"text",{x:x(i),y:g.bottom+22,"text-anchor":"middle",class:"cs-tick cs-step-label"},shortLabels[step.key] || step.key);
    }
  }

  function stackLayers(data,share) {
    const bases = data.items.map(row => row.total_usd == null || (share && row.total_usd === 0) ? null : 0);
    return data.series.map(({key},i)=> {
      const color = key === "unallocated" ? "#dde6e9" : key === "other" ? "#9cabb3" : palette[i];
      const points = data.items.map((row,j)=>{
        const value = row.values_usd[key];
        if (bases[j] == null || value == null) return null;
        const low = bases[j];
        const high = low + (share ? 100 * value / row.total_usd : value);
        bases[j] = high;
        return {low,high};
      });
      return {key,color,points};
    });
  }

  function drawArea(data,share) {
    const graph = $("ce-structure-chart");
    const legend = $("ce-structure-legend");
    const facts = $("ce-structure-facts");
    graph.replaceChildren();
    legend.replaceChildren();
    facts.textContent = "";
    const ready = data.items.some(row=>row.total_usd !== null && (!share || row.total_usd > 0));
    if (!ready) {
      facts.textContent = share ? "所选期间暂无可计算占比的正金额月份。" : "所选期间暂无可核验的金额。";
      return;
    }
    const width = Math.max(280,graph.clientWidth);
    const height = 271,g = {left:53,right:width-11,top:22,bottom:231};
    const max = share ? 100 : Math.max(1,...data.items.map(row=>row.total_usd ?? 0));
    const [divisor,unit] = units(max);
    const y = value => g.bottom - value * (g.bottom-g.top) / max;
    const space = (g.right-g.left)/data.items.length;
    const x = i => g.left + (i+.5)*space;
    const svg = svgNode(graph,"svg",{viewBox:`0 0 ${width} ${height}`,role:"group",
      "aria-label":share ? "商品结构占比堆叠面积图" : "商品金额堆叠面积图"});
    const defs = svgNode(svg,"defs",{});
    const pattern = svgNode(defs,"pattern",{id:"cs-gap-pattern",patternUnits:"userSpaceOnUse",width:5,height:5,
      patternTransform:"rotate(40)"});
    svgNode(pattern,"rect",{width:5,height:5,fill:"#f0f4f5"});
    svgNode(pattern,"line",{x1:0,x2:0,y1:0,y2:5,stroke:"#cbd8dc","stroke-width":1.5});
    const lanes = stackLayers(data,share);
    data.items.forEach((row,i)=>{
      if (row.total_usd == null || (share && row.total_usd === 0)) {
        svgNode(svg,"rect",{x:x(i)-space/2,y:g.top,width:space,height:g.bottom-g.top,fill:"url(#cs-gap-pattern)",
          "data-gap":row.period});
      }
    });

    tickGrid(svg,g,[0,max/4,max/2,3*max/4,max],y,value=>share ? compact.format(value)+"%" : compact.format(value/divisor));
    svgNode(svg,"text",{x:g.left,y:13,class:"cs-tick"},share ? "占全球合计" : unit);
    for (const [i,lane] of lanes.entries()) {
      let run = [];
      function fill() {
        if (!run.length) return;
        const first = run[0], last = run[run.length-1];
        const points = [{...first,x:first.x-space*.28},...run,{...last,x:last.x+space*.28}];
        const upper = points.map(point=>`${point.x},${y(point.high)}`);
        const lower = [...points].reverse().map(point=>`${point.x},${y(point.low)}`);
        svgNode(svg,"polygon",{points:[...upper,...lower].join(" "),fill:lane.color,class:"cs-area-band","data-series":lane.key});
        run = [];
      }
      for (const [j,point] of lane.points.entries()) {
        if (point) run.push({...point,x:x(j)});
        else fill();
      }
      fill();
      const series = data.series[i];
      const sample = el("i");
      sample.style.backgroundColor = lane.color;
      const label = el("span");
      label.append(sample,el("span",series.kind === "product" ? series.key+" "+series.name : series.name));
      legend.append(label);
    }
    const marker = svgNode(svg,"line",{x1:g.left,x2:g.left,y1:g.top,y2:g.bottom,visibility:"hidden",class:"cs-month-marker"});
    const stride = Math.max(1,Math.ceil(54/space));
    const state = "斜纹表示待核验月份，或金额为零时无法计算占比。";
    facts.textContent = state;
    for (const [i,row] of data.items.entries()) {
      if ((i % stride === 0 && i+stride < data.items.length) || i === data.items.length-1) {
        svgNode(svg,"text",{x:x(i),y:g.bottom+20,"text-anchor":"middle",class:"cs-tick"},ym(row.period));
      }
      const summary = [ym(row.period),row.reason || "全球合计 "+money(row.total_usd)];
      if (row.total_usd === 0 && share) summary.push("零分母，暂无占比");
      if (row.total_usd != null) {
        summary.push(...data.series.map(item=>{
          const value = row.values_usd[item.key];
          return item.name+" "+(share && value != null && row.total_usd > 0 ? compact.format(value/row.total_usd*100)+"%" : money(value));
        }));
      }
      const label = summary.join(" · ");
      const hit = svgNode(svg,"rect",{x:x(i)-space/2,y:g.top,width:space,height:g.bottom-g.top,
        fill:"transparent",tabindex:0,"aria-label":label,"data-month":row.period,class:"cs-month"});
      svgNode(hit,"title",{},label);
      const show = () => {
        marker.setAttribute("visibility","visible");
        marker.setAttribute("x1",x(i));
        marker.setAttribute("x2",x(i));
        facts.textContent = label;
      };
      hit.addEventListener("pointerenter",show);
      hit.addEventListener("focus",show);
      hit.addEventListener("click",show);
    }
  }

  function createTrend({request,cancel,fileButton,url}) {
    const panel = $("ce-structure-panel"), status = $("ce-structure-status");
    const graph = $("ce-structure-chart");
    const duration = $("ce-structure-months"), direction = $("ce-structure-flow"), mode = $("ce-structure-mode");
    let ctx, data, cachedUrl, revision = 0, loading = false, refreshRequested = false, sourceFlow;
    let width;

    function table() {
      const head = $("ce-structure-columns");
      head.replaceChildren(...["月份","已核验全球金额",...data.series.map(item=>item.kind === "product" ? item.key : item.name),"状态与来源"]
        .map(name=>el("th",name)));
      const rows = data.items.map(row=>{
        const tr = el("tr");
        const values = [...data.series.map(item=>row.values_usd[item.key])];
        tr.append(el("th",ym(row.period)),el("td",money(row.total_usd)),...values.map(value=>el("td",money(value))));
        const source = el("td",row.reason || "已核验");
        if (row.total_usd == null && row.observed_total_usd != null) source.append(el("small","已观测合计 "+money(row.observed_total_usd)));
        if (row.file_id) source.append(fileButton(row.file_id,"来源文件","Parquet #"+row.file_id));
        tr.append(source);
        return tr;
      });
      $("ce-structure-rows").replaceChildren(...rows);
    }

    function paint() {
      if (!data) return;
      const flow = data.flow_code === "M" ? "进口" : "出口";
      status.textContent = [formatRange(data.period_from,data.period_to),data.classification_code,
        data.scope_code ? "HS "+data.scope_code : "全部商品","中国申报 · 全球"+flow,
        `核验 ${data.verified_months}/${data.months} 月`].filter(Boolean).join(" · ");
      drawArea(data,mode.value === "share");
      $("ce-structure-evidence").hidden = !data.items.length;
      table();
    }

    function invalidate() {
      ++revision;
      loading = false;
      cancel("ce-structure");
    }

    async function refresh() {
      if (!ctx || panel.hidden || !panel.open || loading) return;
      const address = url("/comtrade/china-exports/structure-trend",
        {...ctx,flow_code:direction.value,months:duration.value});
      if (address === cachedUrl && data && !refreshRequested) return paint();
      const token = ++revision;
      loading = true;
      refreshRequested = false;
      data = null;
      status.textContent = "正在核对各月的全球商品金额…";
      graph.replaceChildren();
      $("ce-structure-legend").replaceChildren();
      $("ce-structure-facts").textContent = "";
      $("ce-structure-evidence").hidden = true;
      try {
        const result = await request(address,{scope:"ce-structure"});
        if (token !== revision) return;
        data = result;
        cachedUrl = address;
        paint();
      } catch (error) {
        if (token === revision && error.name !== "AbortError") status.textContent = error.message || "商品结构趋势暂不可用。";
      } finally {
        if (token === revision) loading = false;
      }
    }

    function setContext(next,flow,force=false) {
      if (force || JSON.stringify(next) !== JSON.stringify(ctx) || (next && flow !== sourceFlow)) invalidate();
      if (next && flow !== sourceFlow) {
        direction.value = flow;
        sourceFlow = flow;
      }
      ctx = next;
      refreshRequested ||= force;
      panel.hidden = !ctx;
      refresh();
    }

    if (typeof ResizeObserver === "function") new ResizeObserver(()=>{
      const size = graph.clientWidth;
      if (size > 0 && size !== width && data && panel.open && !panel.hidden) drawArea(data,mode.value === "share");
      width = size;
    }).observe(graph);

    panel.addEventListener("toggle",()=>{if (panel.open) refresh(); else invalidate();});
    mode.addEventListener("change",()=>{if (data) drawArea(data,mode.value === "share");});
    for (const input of [duration,direction]) input.addEventListener("change",()=>{invalidate();refresh();});
    return {setContext};
  }
  window.TradeViewChinaStructure = {createTrend,drawWaterfall};
})();
