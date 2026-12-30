(() => {
  "use strict";
  const $ = id => document.getElementById("gta-"+id);
  const root = document.body.dataset.rootPath;
  const isoDay = t => new Date(t).toISOString().slice(0,10);
  const demoDay = isoDay(Date.now() + 8*3600000 - 180*86400000);
  const modeText = {missing:"尚未设置 GTA 密钥", environment:"由服务器环境变量提供", memory:"仅在本次服务进程中使用",
    unreadable:"无法解密当前密钥，请检查原加密配置", saved:"已在服务器加密保存"};
  let connected = false, selected = null, last = null, version = 0, searchId = 0, accountId = 0;
  let tradeKey = "";
  let initialized = false, record;

  function node(tag, content, css) {
    const element = document.createElement(tag);
    if (content != null) element.textContent = String(content);
    if (css) element.className = css;
    return element;
  }
  function message(id, text = "") {
    if (id === "error") $(id).classList.toggle("info",text.startsWith("已到最后一页"));
    $(id).textContent = text;
    $(id).hidden = !text;
  }
  async function request(path, method="GET", body) {
    const headers = {"Content-Type":"application/json"};
    if (tradeKey) headers["X-API-Key"] = tradeKey;
    const control = new AbortController();
    const timer = setTimeout(() => control.abort(), 70000);
    try {
      const res = await fetch(root + "/api/v1/" + path, {method, headers, cache:"no-store",
        signal:control.signal, body:body === undefined ? undefined : JSON.stringify(body)});
      const value = await res.json().catch(() => null);
      if (res.status === 401) throw new Error("请在控制台「连接设置」中填写 TradeView 访问密钥。");
      if (!res.ok || value == null) throw new Error(value?.error?.message || value?.detail || "无法读取数据，请检查服务。");
      return value.ok === true ? value.data : value;
    } catch (err) {
      if (err.name === "AbortError") throw new Error("请求超时，请稍后再试。");
      throw err;
    } finally { clearTimeout(timer); }
  }

  function resetResults() {
    ++searchId;
    ++version;
    last = null;
    selected = null;
    $("results").hidden = true;
    $("intro").hidden = false;
    $("detail").hidden = true;
    $("timeline").replaceChildren();
    $("chart").replaceChildren();
    $("facts").replaceChildren();
    $("goods").replaceChildren();
    $("run").disabled = false;
    $("run").textContent = "查询政策";
    message("error");
  }
  function dates() {
    $("start").value = isoDay(Date.parse(demoDay) - 364*86400000);
    $("end").value = demoDay;
  }
  function preset(which = "") {
    resetResults();
    $("filters").reset();
    dates();
    if (which === "soy") $("hs").value = "120190";
    if (which === "tax" || which === "auto") {
      $("start").value = "2026-06-01"; $("end").value = "2026-06-16";
      $("issuer").value = which === "auto" ? "76" : "699";
      $("kind").value = which === "auto" ? "tariff" : "export_tax";
      if (which === "auto") $("hs").value = "853690";
    }
    rememberProduct();
    if (which) $("run").focus();
  }
  function showSettings() {
    message("warning");
    if (!$("settings").open) $("settings").showModal();
  }
  function account(info) {
    const remaining = x => x.remaining == null ? "未设上限" : x.remaining + "/" + x.limit;
    $("balance").textContent = info.tier + " · 剩余记录　24 小时 " + remaining(info.daily) + "　7 天 " + remaining(info.weekly);
  }
  async function quota() {
    const id = ++accountId;
    $("usage").disabled = true;
    try {
      const value = await request("gta/usage","POST",{});
      if (id === accountId) account(value);
    } catch(e) {
      if (id === accountId) $("balance").textContent = e.message;
    } finally { if (id === accountId) $("usage").disabled = !connected; }
  }
  function settings(info) {
    ++accountId;
    resetResults();
    connected = info.configured;
    $("dot").classList.toggle("on",connected);
    $("balance").textContent = $("key-state").textContent = modeText[info.mode];
    $("usage").disabled = !connected;
    $("credentials").hidden = info.mode === "environment";
    $("forget").hidden = !["memory","saved","unreadable"].includes(info.mode);
    $("forget").textContent = info.mode === "memory" ? "移除临时密钥" : "移除已保存密钥";
    $("save").checked = false;
    $("save").disabled = !info.can_save;
    $("storage").textContent = info.can_save ? "不勾选时仅本次服务器进程有效，重启后恢复原设置。" :
      "当前仅支持临时使用。长期使用可设置 TRADE_VIEW_GTA_API_KEY，或配置 TRADE_VIEW_APP_SECRET_KEY 后加密保存。";
    $("intro-title").textContent = connected ? "从一件商品开始" : "先连接 Global Trade Alert";
    $("intro-copy").textContent = (connected ? "" : "点击右上角「数据源设置」输入密钥。") +
      "选择示例填入条件，点击查询后才读取政策。每页最多 10 条，每次翻页都会请求 GTA。";
    if (info.usage) account(info.usage);
  }
  async function init() {
    try {
      settings(await request("gta/settings"));
      return true;
    } catch(e) {
      $("balance").textContent = e.message;
      message("warning",e.message);
      return false;
    }
  }
  $("connect").onclick = showSettings;
  $("close").onclick = () => $("settings").close();
  $("settings").onclose = () => { $("secret").value = ""; };
  $("credentials").onsubmit = async e => {
    e.preventDefault();
    $("verify").disabled = true;
    message("warning");
    const body = {api_key:$("secret").value.trim(),persist:$("save").checked};
    $("secret").value = "";
    try {
      settings(await request("gta/settings","PUT",body));
      $("settings").close();
    } catch(err) { message("warning",err.message); }
    finally { $("verify").disabled = false; }
  };
  $("forget").onclick = async () => {
    if (!confirm("确定从 TradeView 移除当前 GTA 密钥？此操作不会撤销 GTA 账户中的密钥。")) return;
    try { settings(await request("gta/settings","DELETE")); message("warning"); }
    catch(e) { message("warning",e.message); }
  };
  $("usage").onclick = quota;
  $("clear").onclick = () => preset();
  for (const k of ["auto","soy","tax"]) $("example-"+k).onclick = () => preset(k);

  function formValues(){
    return {start:$("start").value,end:$("end").value,hs_code:$("hs").value.trim() || null,
      category:$("kind").value,implementer:Number($("issuer").value) || null,
      affected:Number($("target").value) || null, order:$("order").value, page:1,page_size:10};
  }
  function selectionLabel(q) {
    return [q.start+" 至 "+q.end, q.hs_code ? "HS "+q.hs_code : "全部商品", $("kind").selectedOptions[0].textContent,
      q.implementer && "实施方 "+$("issuer").selectedOptions[0].textContent,
      q.affected && "受影响方 "+$("target").selectedOptions[0].textContent].filter(Boolean).join("　");
  }
  async function run(query) {
    rememberProduct();
    if (!connected) { showSettings(); return; }
    if (query.start > query.end) { message("error","开始日期应早于或等于结束日期。"); return; }
    const id = ++searchId, label = selectionLabel(query);
    message("error");
    $("run").disabled = $("next").disabled = $("prev").disabled = true;
    $("run").textContent = "查询中…";
    try {
      const page = await request("gta/search","POST",query);
      if (id !== searchId) return;
      if (!page.items.length && query.page > 1) {
        last.more = false; message("error","已到最后一页，当前结果已保留。"); return;
      }
      last = {query,more:page.may_have_more};
      $("results").hidden = false; $("intro").hidden = true;
      $("summary").textContent = "第 "+query.page+" 页 · "+page.items.length+" 项措施";
      $("applied").textContent = label;
      const list = $("timeline"); list.replaceChildren();
      if (!page.items.length) {
        list.append(node("p","没有匹配记录。可放宽筛选或将宣布日期提前。空结果不能证明没有政策。","box"));
        $("detail").hidden = true; ++version; return;
      }
      for (const record of page.items) {
        const button = node("button",null,"event");
        const heading = node("span",null,"when");
        heading.append(node("time",record.announced || "宣布日待核"),node("span",record.label,"tag"));
        button.append(heading,node("b",record.title),node("span", (names(record.implementers)||"实施方待核")+
          "　·　"+record.products.length+" 个商品编码","muted excerpt"));
        button.onclick = () => {
          for (const b of list.children) b.setAttribute("aria-pressed", String(button===b));
          render(record,query);
          if (matchMedia("(max-width:920px)").matches && button.matches(":focus")) $("detail").scrollIntoView({block:"start"});
        };
        list.append(button);
      }
      list.firstElementChild.click();
    } catch(e) {
      if (id === searchId) message("error", e.message + (last ? " 已保留上次结果。" : ""));
    } finally {
      if (id === searchId) {
        $("run").disabled = false; $("run").textContent = "查询政策";
        $("next").disabled = !last?.more; $("prev").disabled = !last || last.query.page===1;
        quota();
      }
    }
  }
  $("filters").addEventListener("input",resetResults);
  $("filters").onsubmit = e => { e.preventDefault(); run(formValues()); };
  $("prev").onclick = () => run({...last.query,page:last.query.page-1});
  $("next").onclick = () => run({...last.query,page:last.query.page+1});
  const names = list => list.map(c => c.name).join("、");
  function render(item, query) {
    selected = item;
    $("detail").hidden = false;
    const box = $("facts");
    const top = node("div",null,"source");
    const link = node("a","查看 GTA #"+item.id+" ↗");
    link.href = item.url; link.target="_blank"; link.rel="noopener noreferrer";
    const state = item.in_force == null ? "状态待核" : item.in_force ? "生效中" : (item.removed ? "已结束" : "当前未生效");
    top.append(node("span",item.label+" · "+state,"tag"),link);
    const dates = node("dl",null,"dates");
    for (const [k,t] of [["announced","宣布"],["implemented","生效"],["removed","撤销"],["published","GTA 收录"],["edited","最后编辑"],["act_id","政府文件 ID"]]) {
      const group=node("div");
      group.append(node("dt",t),node("dd",item[k] || "—")); dates.append(group);
    }
    box.replaceChildren(top,node("h2",item.title),dates,node("p","实施方　"+(names(item.implementers)||"待核")));
    const parties=node("details");
    parties.append(node("summary","受影响方（"+item.affected.length+"）"),node("p", names(item.affected)||"未列明"));
    box.append(parties);
    const hasGoods = item.products.length>0;
    $("compare").hidden = !hasGoods;
    $("goods").replaceChildren();
    for (const product of item.products) $("goods").add(new Option(product.hs_code+" · "+product.name,product.hs_code));
    if (query.hs_code && item.products.some(g=>g.hs_code===query.hs_code)) $("goods").value = query.hs_code;
    if (!hasGoods) box.append(node("p","此项措施未返回具体 HS 编码。","muted"));
    $("anchor").options[0].disabled = !item.implemented;
    $("anchor").options[1].disabled = !item.announced;
    $("anchor").value = item.implemented ? "implemented" : "announced";
    $("flow").value = item.type.startsWith("Import") ? "M" : "X";
    updateTrend();
  }
  function month(day,delta) {
    const t = new Date(day+"T00:00:00Z");
    return isoDay(Date.UTC(t.getUTCFullYear(),t.getUTCMonth()+delta,1)).slice(0,7).replace("-","");
  }
  function trendFilters() {
    const day = selected[$("anchor").value];
    return {hs_code:$("goods").value,hs_version:$("edition").value,flow_code:$("flow").value,
      reporter_code:$("reporter").value,partner_code:"0",
      ...(day ? {period_from:month(day,-3),period_to:month(day,3)} : {})};
  }
  function updateTrend() {
    ++version;
    $("chart").replaceChildren();
    if (!selected || !selected.products.length) return;
    const filters=trendFilters();
    $("plot").disabled = !filters.period_from;
    const url = root+"/console?";
    $("market").href=url+new URLSearchParams({trade_view:"analysis",hs_code:filters.hs_code,hs_version:filters.hs_version})+"#comtrade";
    $("records").href=url+new URLSearchParams({...filters,trade_view:"observations"})+"#comtrade";
  }
  $("trend").onchange = updateTrend;
  $("trend").onsubmit = async e => {
    e.preventDefault();
    const id=++version, spec=trendFilters(), anchor=month(selected[$("anchor").value],0);
    const chart=$("chart");
    chart.replaceChildren(node("p","正在核对本地月份…","muted"));
    $("plot").disabled=true;
    try {
      const res = await request("comtrade/statistics?"+new URLSearchParams({...spec,group_by:"period"}));
      if (id!==version) return;
      const valid = res.items.filter(r=>r.status==="complete" && Number.isFinite(r.value_usd));
      const max = Math.max(1,...valid.map(r=>Math.abs(r.value_usd)));
      const usd = new Intl.NumberFormat("zh-CN",{maximumFractionDigits:2});
      const title = $("anchor").selectedOptions[0].textContent;
      chart.replaceChildren(node("p",title+" "+anchor.slice(0,4)+"-"+anchor.slice(4)+" · 美元 · "+valid.length+"/7 个月有完整记录","muted"));
      for (const item of res.items) {
        const line=node("div",null,item.key===anchor?"month anchor":"month");
        const amount = valid.includes(item) ? item.value_usd : null;
        const bar=node("i"); bar.style.width = (amount===null ? 0 : Math.abs(amount)/max*100)+"%";
        line.append(node("span",item.key.slice(0,4)+"-"+item.key.slice(4)),bar,node("em",amount===null?"缺数据":usd.format(amount)));
        chart.append(line);
      }
      if (!valid.length) chart.append(node("p","本地未找到可核对的金额。可在月度明细确认编码、HS 版本和已采月份。","muted"));
    } catch(err) { if (id===version) chart.replaceChildren(node("p",err.message,"error")); }
    finally { if (id===version) $("plot").disabled=false; }
  };
  async function reporters(){
    try {
      const rows = await request("comtrade/reporters");
      const seen = new Set(Array.from($("reporter").options, option => Number(option.value)));
      for (const r of rows) if (Number(r.reporter_code)>0 && !seen.has(Number(r.reporter_code))) {
        $("reporter").add(new Option((r.name || r.iso || "报告方")+" · "+r.reporter_code,r.reporter_code));
        seen.add(Number(r.reporter_code));
      }
    } catch (_) { /* The policy workspace also operates without a local catalogue. */ }
  }
  $("lag").textContent = "DEMO 曾实测约滞后 180 天。默认查到 "+demoDay+"，可改日期。收录日不等于宣布日，空结果不代表没有新政策。";
  dates();
  function rememberProduct() {
    const code = $("hs").value.trim();
    record?.({hs_code:/^\d{6}$/.test(code) ? code : "", hs_version:$("edition").value});
    updateTariffs();
  }
  function updateTariffs() {
    const code = selected && $("goods").value || $("hs").value.trim();
    const q = new URLSearchParams({hs_version:$("edition").value});
    if (/^\d{6}$/.test(code)) q.set("hs_code",code);
    $("tariffs").href = root + "/tariffs/?" + q;
  }
  for (const evt of ["pointerdown","click","focus","contextmenu"]) $("tariffs").addEventListener(evt,updateTariffs);
  $("hs").addEventListener("change",rememberProduct);
  $("edition").addEventListener("change",rememberProduct);
  window.TradeGta = {
    async enter(params, force, key, update) {
      record = update;
      const code = params.get("hs_code") || "";
      if (/^\d{6}$/.test(code) && code !== $("hs").value) {
        resetResults();
        $("hs").value = code;
      }
      if (/^H[0-6]$/.test(params.get("hs_version"))) $("edition").value = params.get("hs_version");
      updateTariffs();
      if (!initialized || key !== tradeKey || force) {
        if (tradeKey !== key) resetResults();
        tradeKey = key;
        initialized = await init();
        if (initialized) return reporters();
      }
    }
  };
})();
