(() => {
  "use strict";

  const $ = id => document.getElementById(id);
  const usd = new Intl.NumberFormat("zh-CN", {maximumFractionDigits: 2});
  const number = n => Number.isFinite(n) ? usd.format(n) : "—";
  const sign = n => Number.isFinite(n) && n > 0 ? "+" : "";
  const change = n => sign(n) + number(n);
  const percent = n => Number.isFinite(n) ? number(n) + "%" : "—";
  const pp = n => Number.isFinite(n) ? change(n) + " 个百分点" : "—";
  const month = n => /^\d{6}$/.test(n || "") ? n.slice(0,4) + "-" + n.slice(4) : "—";
  const realCode = /^(?:\d{2}){1,3}$/;
  const editions = /^H[0-6]$/;
  const monthCode = /^[1-9]\d{3}(?:0[1-9]|1[0-2])$/;
  const sorts = ["delta_usd", "current_usd", "share_change_pp", "growth_pct"];
  const statuses = {
    verified:"已核验", available:"已核验", observed:"已观测", ok:"已核验", complete:"已核验",
    missing:"缺少数据", unavailable:"未发布", not_published:"未发布", no_catalog:"目录无记录",
    not_collected:"未采齐", incomplete:"未采齐", not_verified:"未核验", ambiguous:"口径待核对",
    no_observation:"商品未观测", missing_world:"缺少世界合计", missing_partner:"缺少基准来源",
  };
  const supplierName = code => code === 156 ? "中国" : "基准来源 " + code;
  const apiQuery = params => {
    const q = new URLSearchParams();
    Object.entries(params).forEach(([key,value]) => { if (value !== "" && value != null) q.set(key,String(value)); });
    return "?" + q;
  };
  function el(tag, value) {
    const n = document.createElement(tag);
    if (value != null) n.textContent = value;
    return n;
  }
  function cell(value) { return el("td",value); }
  function btn(label, fn, css = "text-button") {
    const b = el("button",label);
    b.type = "button"; b.className = css; b.addEventListener("click",fn); return b;
  }
  function emptyRow(body, count, message) {
    const tr = el("tr"), td = cell(message);
    td.colSpan = count; td.className = "empty-state"; tr.append(td); body.replaceChildren(tr);
  }
  function named(obj, name, code) { return obj[name] || ("代码 " + obj[code]); }

  function plot(container, rows, partnerName) {
    container.replaceChildren();
    if (!rows.some(r => Number.isFinite(r.world_usd) || Number.isFinite(r.partner_usd))) {
      container.textContent = "所选期间暂无可绘制的月度金额。"; return;
    }
    const max = Math.max(1,...rows.flatMap(r => [r.world_usd || 0, r.partner_usd || 0]));
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns,"svg");
    svg.setAttribute("viewBox","0 0 600 155"); svg.setAttribute("preserveAspectRatio","none");
    svg.setAttribute("class","ta-plot"); svg.setAttribute("role","img");
    svg.setAttribute("aria-label","月度世界与" + partnerName + "进口额；具体数值见逐月明细。");
    function draw(tag, attrs) {
      const item = document.createElementNS(ns,tag);
      for (const [key,value] of Object.entries(attrs)) item.setAttribute(key,String(value));
      svg.append(item); return item;
    }
    [12,77,142].forEach(y=>draw("line",{x1:4,y1:y,x2:596,y2:y,stroke:"#dce6e7","stroke-width":1}));
    const colors = ["#14766b","#b2693d"];
    const monthIndex = value => Number(value.slice(0,4))*12 + Number(value.slice(4));
    const start = monthIndex(rows[0].period), end = monthIndex(rows[rows.length-1].period);
    ["world_usd","partner_usd"].forEach((field,i)=>{
      let path = "", connected = false, lastPeriod = null;
      rows.forEach(r=>{
        if (!Number.isFinite(r[field])) { connected = false; return; }
        const m = monthIndex(r.period);
        const x = start===end ? 300 : 4 + (m-start)*592/(end-start), y = 142 - r[field]*130/max;
        path += (connected && m===lastPeriod+1 ? "L" : "M") + x + " " + y + " ";
        connected = true; lastPeriod = m;
        const dot = draw("circle",{cx:x,cy:y,r:2.8,fill:colors[i]});
        const title = document.createElementNS(ns,"title"); title.textContent = month(r.period)+" · "+number(r[field])+" 美元"; dot.append(title);
      });
      draw("path",{d:path,fill:"none",stroke:colors[i],"stroke-width":1.8,"vector-effect":"non-scaling-stroke"});
    });
    const legend = el("div"); legend.className = "ta-legend";
    legend.append(el("span",month(rows[0].period)));
    for (const [i,text] of ["世界合计",partnerName].entries()) {
      const item = el("span"); item.className = "ta-series-key"; const ink=el("i"); ink.style.background=colors[i];
      item.append(ink,el("span",text)); legend.append(item);
    }
    legend.append(el("span",month(rows[rows.length-1].period)));
    const limits=el("p","纵轴 0 – "+number(max)+" 美元"); limits.className="help";
    container.append(limits,svg,legend);
  }

  function create({request,open,cancel,fileButton}) {
    const regional = window.TradeViewRegionalTrade.create({request,cancel,fileButton});
    let query, wantedMarket = null, ranking = null, market = null, pickedPage = 1, pickerTerm = "";
    let key = "", epoch = 0, flowEpoch = 0, pickerEpoch = 0, active = false;
    let credential = null;
    function message(text) {
      $("ta-error").textContent=text; $("ta-error").hidden=!text;
    }
    function route(next, select=null) {
      return open({trade_view:"analysis", hs_version:next.classification_code, hs_code:next.cmd_code,
        months:next.months, end_period:next.end_period, partner_code:next.partner_code===156 ? null : next.partner_code,
        sort:next.sort === "delta_usd" ? null : next.sort, page:next.page > 1 ? next.page : null,
        comparable_only:next.comparable_only ? "1" : null, reporter_code:select});
    }
    function readQuery(p) {
      const span=Number(p.get("months") || 12), end=p.get("end_period") || p.get("period_to") || "";
      const partner=p.get("partner_code") || "156", sort=p.get("sort");
      return {cmd_code:p.get("hs_code") || "",classification_code:p.get("hs_version") || "H6",
        months:[1,3,6,12].includes(span) ? span : 12,end_period:monthCode.test(end) ? end : "",
        partner_code:/^[1-9]\d{0,2}$/.test(partner) ? +partner : 156,sort:sorts.includes(sort) ? sort : "delta_usd",
        comparable_only:["1","true"].includes(p.get("comparable_only")),page:Math.max(1,Math.min(100000,parseInt(p.get("page"),10)||1)),page_size:25};
    }
    function updateInputs() {
      $("ta-code").value=query.cmd_code; $("ta-version").value=query.classification_code;
      $("ta-months").value=String(query.months); $("ta-end").value=query.end_period ? month(query.end_period) : "";
      $("ta-sort").value=query.sort; $("ta-comparable").checked=query.comparable_only;
      $("ta-share-name").textContent=supplierName(query.partner_code)+"份额";
    }
    function hidePicker() {
      ++pickerEpoch; cancel("ta-picker"); $("ta-picker").hidden=true; $("ta-browse").setAttribute("aria-expanded","false");
    }
    function leave() {
      regional.leave();
      active=false; ranking=null; market=null; credential=null; ++epoch; ++flowEpoch;
      ["ta-rank","ta-detail","ta-compare"].forEach(cancel); hidePicker();
    }
    async function load(params,force=false) {
      const next=readQuery(params), nextKey=JSON.stringify(next);
      const id=params.get("reporter_code"), selected=/^[1-9]\d{0,2}$/.test(id||"") ? Number(id) : null;
      let access="";
      try { access=sessionStorage.getItem("tradeview_api_key") || ""; } catch (_) { /* optional session storage */ }
      const changed=nextKey!==key || access!==credential;
      active=true; credential=access; query=next; key=nextKey; wantedMarket=selected;
      regional.setContext(query, force);
      const run=++epoch; ++flowEpoch; cancel("ta-compare"); cancel("ta-detail");
      updateInputs(); hidePicker(); message("");
      if (changed || force) { ranking=null; market=null; cancel("ta-rank"); $("ta-scatter-section").hidden=true; }
      $("ta-prompt").hidden=Boolean(query.cmd_code); $("ta-ranking").hidden=!query.cmd_code;
      $("ta-detail").hidden=true;
      if (!query.cmd_code) return;
      if (!realCode.test(query.cmd_code) || !editions.test(query.classification_code)) {
        $("ta-ranking").hidden=true; message("请选择一个 2、4 或 6 位商品编码和具体 HS 修订版本。"); return;
      }
      if (!ranking) {
        $("ta-coverage").textContent="正在核对本地已采数据…"; $("ta-caption").textContent="";
        $("ta-page").textContent=""; $("ta-prev").disabled=$("ta-next").disabled=true;
        emptyRow($("ta-market-rows"),8,"查询中…");
        try {
          const result=await request("/comtrade/analysis/markets"+apiQuery({...query, include_scatter:true}),{scope:"ta-rank"});
          if (!active || epoch!==run) return;
          const pages=Math.max(1,Math.ceil(result.total/query.page_size));
          if(query.page>pages) return route({...query,page:pages},wantedMarket);
          ranking=result;
        } catch(error) {
          if (active && epoch===run && error.name!=="AbortError") {
            message(error.message); $("ta-coverage").textContent=""; emptyRow($("ta-market-rows"),8,"市场统计暂不可用。");
          }
          return;
        }
      }
      paintRanking();
      if (selected) await loadDetail(selected,run);
    }
    function paintScatter() {
      window.TradeViewDiscovery.drawScatter(ranking, wantedMarket, supplierName(query.partner_code), code => {
        const end_period = ranking.window?.end_period || query.end_period;
        Promise.resolve(route({...query, end_period}, code)).then(() => {
          if (wantedMarket === code && !$("ta-detail").hidden) $("ta-detail").scrollIntoView({block:"start"});
        });
      });
    }
    let scatterWidth;
    if (typeof ResizeObserver === "function") new ResizeObserver(() => {
      const width = $("ta-scatter").clientWidth;
      if (width > 0 && width !== scatterWidth && active && ranking) paintScatter();
      scatterWidth = width;
    }).observe($("ta-scatter"));
    function paintRanking() {
      paintScatter();
      const {window:w,coverage:c}=ranking;
      $("ta-caption").textContent = query.classification_code+" · "+query.cmd_code+"　"+
        (w?.current_from ? "本期 "+month(w.current_from)+" 至 "+month(w.current_to)+"　基期 "+month(w.base_from)+" 至 "+month(w.base_to) : "尚无可用比较期");
      $("ta-coverage").textContent = "可比市场 "+number(c.comparable_markets)+" / "+number(c.total_markets)+"　·　各市场采用同一比较期，缺报金额显示为 —。";
      const body=$("ta-market-rows"); body.replaceChildren();
      for (const row of ranking.items) {
        const tr=el("tr"), name=cell();
        tr.setAttribute("aria-selected",String(row.reporter_code===wantedMarket));
        name.append(btn(named(row,"reporter_desc","reporter_code"),()=>route(query,row.reporter_code)));
        tr.append(name,cell(number(row.current_usd)),cell(change(row.delta_usd)),cell(percent(row.growth_pct)),cell(percent(row.share_pct)),
          cell(pp(row.share_change_pp)),cell(number(row.covered_current)+" / "+number(row.covered_base)),cell(month(row.latest_observed_period)));
        body.append(tr);
      }
      if (!ranking.items.length) emptyRow(body,8,c.total_markets ? "当前条件下没有可比较的市场，可关闭「只看可比市场」查看覆盖。" : "所选商品和期间暂无可核验的本地进口市场数据。");
      const pages=Math.max(1,Math.ceil(ranking.total/query.page_size));
      $("ta-page").textContent = "共 "+number(ranking.total)+" 个市场 · 第 "+query.page+" / "+pages+" 页";
      $("ta-prev").disabled=query.page<=1; $("ta-next").disabled=query.page>=pages;
    }
    function detailParams() {
      const {cmd_code,classification_code,months,partner_code}=query;
      return {cmd_code,classification_code,months,partner_code,end_period:ranking.window?.end_period || query.end_period};
    }
    function marketRequest(code,scope) {
      return request("/comtrade/analysis/market/"+code+apiQuery(detailParams()),{scope});
    }
    async function loadDetail(code,run) {
      $("ta-detail").hidden=false; $("ta-detail-body").hidden=true; $("ta-market-data").disabled=true;
      $("ta-market-title").textContent="市场详情"; $("ta-market-meta").textContent=""; $("ta-detail-status").textContent="正在加载市场详情…";
      try {
        const result=market?.market?.reporter_code===code ? market : await marketRequest(code,"ta-detail");
        if (!active || epoch!==run) return;
        market=result; $("ta-market-data").disabled=false; $("ta-detail-body").hidden=false; paintDetail();
      } catch(error) {
        if (active && epoch===run && error.name!=="AbortError") $("ta-detail-status").textContent=error.message;
      }
    }
    function openEvidence(code,partner,from,to) {
      return open({trade_view:"observations",hs_code:query.cmd_code,hs_version:query.classification_code,
        flow_code:"M",reporter_code:code,partner_code:partner,period_from:from,period_to:to});
    }
    function observations() {
      if (!query?.cmd_code) return open({trade_view:"observations"});
      const w=ranking?.window;
      return openEvidence(wantedMarket,null,w?.current_from,w?.current_to);
    }
    function flowData(result) {
      const item=result.market, w=result.window;
      const complete=Number.isFinite(item.current_usd);
      const list=complete ? result.suppliers : result.latest_suppliers;
      return {code:item.reporter_code,market:named(item,"reporter_desc","reporter_code"),
        from:complete ? w.current_from : item.latest_observed_period,to:complete ? w.current_to : item.latest_observed_period,
        world:complete ? item.current_usd : item.latest_observed_usd,
        available:complete ? result.flow_available : result.latest_flow_available,
        list:(list || []).filter(r=>Number.isFinite(r.current_usd) && r.partner_code>0),
        complete};
    }
    function paintDetail() {
      const {market:m,effects,trend}=market, who=supplierName(query.partner_code);
      $("ta-market-title").textContent=named(m,"reporter_desc","reporter_code")+" · 市场详情";
      $("ta-market-meta").textContent=query.classification_code+" · "+query.cmd_code+"　进口方申报，金额为美元";
      $("ta-detail-status").textContent=m.comparable ? "" : "可比期数据不足；以下保留已核验的月份。";
      const info=flowData(market);
      $("ta-market-data").onclick=()=>openEvidence(m.reporter_code,0,info.from,info.to);
      plot($("ta-trend"),trend,who);
      $("ta-effects-title").textContent=who+"供应额变化";
      const effectsNode=$("ta-effects"); effectsNode.replaceChildren();
      for (const [field,label] of [["market_effect_usd","市场扩张贡献"],["share_effect_usd","份额变化贡献"],["partner_delta_usd","供应额净变化"]]) {
        const box=el("div"); box.append(el("dt",label+"（美元）"),el("dd",change(effects?.[field]))); effectsNode.append(box);
      }
      $("ta-effects-note").textContent=Number.isFinite(effects?.market_effect_usd)
        ? "市场扩张贡献按基期份额计算，两项贡献之和为供应额净变化。" : "两期均需完整金额与有效份额，才可进行增长分解。";
      $("ta-flow-caption").textContent=(info.complete ? "本期 " : "最近可核验单月 ")+
        (info.from===info.to ? month(info.from) : month(info.from)+" 至 "+month(info.to))+" · 点击供应来源可查看该市场的进口明细。";
      const body=$("ta-supplier-rows"); body.replaceChildren();
      for(const s of info.list) {
        const tr=el("tr"),first=cell();
        first.append(btn(named(s,"partner_desc","partner_code"),()=>openEvidence(m.reporter_code,s.partner_code,info.from,info.to)));
        tr.append(first,cell(number(s.current_usd)),cell(percent(s.share_pct)),cell(change(s.delta_usd)),cell(pp(s.share_change_pp))); body.append(tr);
      }
      if (!info.list.length) emptyRow(body,5,"暂无可核验的单列供应来源。");
      const select=$("ta-compare");select.replaceChildren(new Option("仅当前市场",""));
      for (const row of ranking.items) {
        if(row.reporter_code===m.reporter_code) continue;
        const eligible=info.complete ? Number.isFinite(row.current_usd)&&row.current_usd>0 :
          row.latest_observed_period===info.to && Number.isFinite(row.latest_observed_usd) && row.latest_observed_usd>0;
        if(eligible) select.add(new Option(named(row,"reporter_desc","reporter_code"),String(row.reporter_code)));
      }
      select.disabled=select.options.length===1;
      renderFlow(info);
      paintMonths(trend,who);
    }
    function paintMonths(rows,who) {
      const body=$("ta-month-rows"); body.replaceChildren();
      for (const r of [...rows].reverse()) {
        const tr=el("tr"), t=cell(), evidence=cell();
        t.append(btn(month(r.period),()=>openEvidence(market.market.reporter_code,null,r.period,r.period)));
        const files=new Map();
        if (r.world_file_id) files.set(r.world_file_id,"世界");
        if (r.partner_file_id) files.set(r.partner_file_id,files.has(r.partner_file_id) ? "世界 / "+who : who);
        for(const [id,label] of files) evidence.append(fileButton(id,"comtrade-file-"+id+".parquet",label+" #"+id));
        tr.append(t,cell(number(r.world_usd)),cell(number(r.partner_usd)),cell(percent(r.share_pct)),
          cell(r.reason || statuses[r.status] || r.status || "—"),evidence); body.append(tr);
      }
      if (!rows.length) emptyRow(body,6,"暂时没有逐月证据。");
    }
    function renderFlow(info,other=null) {
      const container=$("ta-flow");
      $("ta-flow-status").textContent="";
      if(info.available===false || other?.available===false) {
        container.replaceChildren(el("p","当前来源与世界合计无法核对，暂不绘制流向。")); return;
      }
      const markets=other ? [info,other] : [info];
      const spec=markets.map(x=>({code:x.code,market:x.market,world:x.world,
        suppliers:x.list.map(r=>({code:r.partner_code,name:named(r,"partner_desc","partner_code"),value:r.current_usd}))}));
      if (spec.length===1) {
        window.TradeViewTradeFlow.render(container,{...spec[0],onSelect:partner=>openEvidence(info.code,partner,info.from,info.to)});
      } else {
        window.TradeViewTradeFlow.renderMarkets(container,spec,(code,partner)=>openEvidence(code,partner,info.from,info.to));
      }
    }
    async function compareFlow() {
      const chosen=$("ta-compare").value, run=++flowEpoch, info=flowData(market);
      cancel("ta-compare"); renderFlow(info);
      if (!chosen) return;
      $("ta-flow-status").textContent="正在核对对比市场的相同期间…";
      try {
        const other=flowData(await marketRequest(Number(chosen),"ta-compare"));
        if(!active || run!==flowEpoch) return;
        if (info.from!==other.from || info.to!==other.to) {
          $("ta-flow-status").textContent="两市场可用期间不同，保留当前市场的流向。"; return;
        }
        renderFlow(info,other);
      } catch(e) { if(active && run===flowEpoch && e.name!=="AbortError") $("ta-flow-status").textContent=e.message; }
    }
    async function picker() {
      const run=++pickerEpoch; $("ta-picker").hidden=false; $("ta-browse").setAttribute("aria-expanded","true");
      $("ta-picker-status").textContent="正在读取本地已采编码…"; $("ta-choices").replaceChildren();
      $("ta-picker-prev").disabled=$("ta-picker-next").disabled=true;
      try {
        const result=await request("/comtrade/hs-catalog"+apiQuery({mode:"observed",classification_code:$("ta-version").value,
          q:pickerTerm,page:pickedPage,page_size:15}),{scope:"ta-picker"});
        if (!active || run!==pickerEpoch) return;
        for(const item of result.items.filter(i=>realCode.test(i.cmd_code))) {
          const choose=btn(item.cmd_code+"　"+(item.cmd_desc || item.classification_code),()=>{
            $("ta-code").value=item.cmd_code; $("ta-version").value=item.classification_code;
            hidePicker(); submit();
          },"button secondary small");
          $("ta-choices").append(choose);
        }
        const pages=Math.max(1,Math.ceil(result.total/15));
        $("ta-picker-status").textContent=result.total ? "第 "+pickedPage+" / "+pages+" 页 · 只可分析 2、4、6 位商品编码" : "暂无匹配的已采编码；可更换版本、关键词或使用完整 HS 目录。";
        $("ta-picker-prev").disabled=pickedPage<=1; $("ta-picker-next").disabled=pickedPage>=pages;
      } catch(e) { if (active && run===pickerEpoch && e.name!=="AbortError") $("ta-picker-status").textContent=e.message; }
    }
    function submit() {
      const code=$("ta-code").value.trim(); if(!realCode.test(code)) { message("请输入 2、4 或 6 位数字商品编码。");return; }
      const next={...query,cmd_code:code,classification_code:$("ta-version").value,months:Number($("ta-months").value),
        end_period:$("ta-end").value.replace("-",""),page:1};
      if(JSON.stringify(next)===key && !wantedMarket) return load(new URLSearchParams(location.search),true);
      return route(next);
    }
    $("ta-form").addEventListener("submit",e=>{e.preventDefault();submit();});
    $("ta-browse").addEventListener("click",()=>{
      if(!$("ta-picker").hidden) return hidePicker();
      pickerTerm=""; pickedPage=1; $("ta-keyword").value=""; picker(); $("ta-keyword").focus();
    });
    $("ta-version").addEventListener("change",()=>{ if (!$("ta-picker").hidden) {pickedPage=1;picker();} });
    $("ta-hs-link").addEventListener("click",e=>{ if(e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return; e.preventDefault(); open({}, "hs-catalog"); });
    $("ta-picker-form").addEventListener("submit",e=>{e.preventDefault();pickerTerm=$("ta-keyword").value.trim();pickedPage=1;picker();});
    $("ta-picker-prev").addEventListener("click",()=>{--pickedPage;picker();});
    $("ta-picker-next").addEventListener("click",()=>{++pickedPage;picker();});
    $("ta-prev").addEventListener("click",()=>route({...query,page:query.page-1}));
    $("ta-next").addEventListener("click",()=>route({...query,page:query.page+1}));
    $("ta-sort").addEventListener("change",()=>route({...query,sort:$("ta-sort").value,page:1}));
    $("ta-comparable").addEventListener("change",()=>route({...query,comparable_only:$("ta-comparable").checked,page:1}));
    $("ta-compare").addEventListener("change",compareFlow);
    return {load,leave,observations};
  }
  window.TradeViewAnalysis={create};
})();
