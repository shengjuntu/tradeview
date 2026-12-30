(() => {
  "use strict";
  const $=id=>document.getElementById("tf-"+id), root=document.body.dataset.rootPath;
  const api=root+"/api/v1/tariffs/", markets=JSON.parse($("markets").textContent);
  const yr=new Date().getFullYear();
  const prices=new Intl.NumberFormat("zh-CN",{maximumFractionDigits:4});
  const fmt=(v,unit="%")=>v==null?"—":prices.format(v)+unit;
  const el=(tag,value,cls)=>{const a=document.createElement(tag);if(value!=null)a.textContent=value;if(cls)a.className=cls;return a;};
  const btn=(label,fn)=>{const b=el("button",label);b.type="button";b.onclick=fn;return b;};
  const put=(id,msg="",fail=false)=>{const n=$(id);n.textContent=msg;n.classList.toggle("fail",fail);n.hidden=!msg;};
  const warn=(msg,fail=false)=>put("notice",msg,fail);
  const label=code=>code==="000"?"000 · 最惠国基准":markets[code]?code+" · "+markets[code][1]+" "+markets[code][0]:code;
  const short=code=>code==="000"?"最惠国基准":markets[code]?.[1]||code;
  const codes=Object.fromEntries(Object.entries(markets).map(([k,v])=>[v[0],k]));
  codes.WLD="000";codes.EUU="918";
  let key, generation=0, preview=null, record, edition, lastQuery="", ready=false;
  const order=["156","840","918","392","410","554","076","356","826","704","124","036"];
  function setupMarkets(){
  for(const [id,i] of [["rs",2],["ps",3]]){
    const items=new Set([...order,...Object.keys(markets).sort()]);
    if(i===3)$(id).append(new Option(label("000"),label("000")));
    for(const id2 of items)if(markets[id2]?.[i])$(id).append(new Option(label(id2),label(id2)));
  }
  }
  for(const id of ["r","p"])$(id).addEventListener("focus",()=>$(id).select());
  function read(id){
    const raw=$(id).value.trim().toUpperCase().split(/\s*·/)[0];
    const code=codes[raw]||raw;
    if(!/^[0-9A-Z]{3}$/.test(code))throw Error("请选择经济体，或输入三位数字代码或 ISO3。");
    return code;
  }
  function selection(){
    const start=Number($("start").value),end=Number($("end").value);
    if(start>end)throw Error("请检查起止年份。");
    return {reporter:read("r"),partner:read("p"),hs_code:$("hs").value.trim(),method:$("method").value,start,end};
  }
  async function request(path,body=null,extra={}){
    const headers={...extra};
    if(key)headers["X-API-Key"]=key;
    if(body)headers["Content-Type"]=body instanceof File?"application/octet-stream":"application/json";
    const r=await fetch(api+path,{method:body?"POST":"GET",cache:"no-store",headers,
       body:body instanceof File?body:body?JSON.stringify(body):undefined});
    const obj=await r.json().catch(()=>null);
    if(r.status===401)throw Error("请填写 TradeView 访问密钥。");
    if(!r.ok||!obj?.ok)throw Error(obj?.error?.message||(typeof obj?.detail==="string"&&obj.detail)||"操作失败，请核对参数与网络。");
    return obj.data;
  }
  function fill(r,p,h,m="reported"){
    $("r").value=label(r);$("p").value=label(p);$("hs").value=h;$("method").value=m;
  }
  function row(parent,values,header=false){
    const tr=el("tr");
    for(const value of values){
      const cell=el(header?"th":"td",value===""||value==null?"—":value);
      cell.title=cell.textContent;tr.append(cell);
    }
    parent.append(tr);
  }
  function plot(lines,q){
    const host=$("plot");
    const span=[q.start,q.end,lines.length].join("/");
    const offset=host.dataset.span===span && host.firstChild ? host.scrollLeft : null;
    host.dataset.span=span;
    host.replaceChildren();$("legend").replaceChildren();
    if(!lines.some(l=>l.data.annual.length))return;
    const n=q.end-q.start+1, width=Math.max(Math.min(860,host.clientWidth || 860),55+n*(lines.length===1?61:96));
    const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
    svg.setAttribute("viewBox","0 0 "+width+" 223");svg.style.minWidth=width+"px";
    svg.setAttribute("role","img");svg.setAttribute("aria-label","年度简单平均税率，明细见下表");
    function add(tag,attrs,val){
      const a=document.createElementNS(svg.namespaceURI,tag);
      for(const [k,v]of Object.entries(attrs))a.setAttribute(k,v);
      if(val!=null)a.textContent=val;svg.append(a);return a;
    }
    const max=Math.max(1,...lines.flatMap(x=>x.data.annual.map(o=>o.rate||0)));
    const magnitude=10**Math.floor(Math.log10(max/4));
    const step=[1,2,2.5,5,10,20].find(v=>v*magnitude*4>=1.05*max)*magnitude;
    const ceiling=step*4, stride=(width-55)/n;
    for(let i=0;i<=4;i++){
      const y=184-i*38;
      add("line",{x1:52,y1:y,x2:width-3,y2:y,stroke:"#dce6e9","stroke-dasharray":i?"3 3":"none"});
      add("text",{x:47,y:y+4,"text-anchor":"end"},fmt(Number((i*ceiling/4).toFixed(2))));
    }
    for(let j=0;j<n;j++){
      const x=52+(j+.5)*stride;
      add("text",{x,y:207,"text-anchor":"middle"},q.start+j);
      lines.forEach(({data,color},i)=>{
        const ob=data.annual.find(o=>o.year===q.start+j);
        const pos=x+42*(i-(lines.length-1)/2),v=ob?.rate;
        if(v==null){add("text",{x:pos,y:172,"text-anchor":"middle"},"—");return}
        const h=v*152/ceiling;
        if(v===0)add("circle",{cx:pos,cy:184,r:4,fill:color});
        else add("rect",{x:pos-13,y:184-h,width:26,height:h,rx:3,fill:color});
        add("text",{x:pos,y:174-h,"text-anchor":"middle",class:"rate"},fmt(Number(v.toFixed(2))));
      });
    }
    for(const a of lines){
      const l=el("span",short(a.p));l.style.setProperty("--bar",a.color);$("legend").append(l);
    }
    $("legend").append(el("small","— 缺少记录　● 零税率"));host.append(svg);
    host.scrollLeft=offset ?? host.scrollWidth;
  }
  function drawAnnual(q,lines){
    const body=$("annual"),links=$("links");body.replaceChildren();links.replaceChildren();
    const notes=[],summary=[],versions=new Set();
    $("key").textContent=short(q.reporter)+"进口  /  "+short(q.partner)+"  /  HS "+q.hs_code+"  /  "+q.start+" – "+q.end;
    for(const {p,data} of lines){
      const s=data.series, rows=data.annual, title=short(p);
      summary.push(title+"　"+(s?(s.empty&&!rows.length?"来源无记录":rows.length+" 个年度"):"本地未采集"));
      if(s?.empty&&s.batch)notes.push(title+" 最近检查无记录，保留上次成功取得的历史值。");
      if(s?.empty&&!s.batch)notes.push(title+" 未返回该六位编码的记录，不代表免税。");
      if(!s && lines.length>1)notes.push(title+" 的年度税率尚未采集。");
      if(s?.url){
        const a=el("a",title+" · 核对 WITS ↗");a.href=s.url;a.target="_blank";a.rel="noreferrer";links.append(a);
      }
      if(s)links.append(el("span",title+" 检查于 "+new Date(s.checked).toLocaleString("zh-CN")));
      for(const o of rows){
        versions.add(o.edition);
        row(body,[o.year,title,o.edition,o.kind==="MFN"?"最惠国":"优惠",fmt(o.rate),fmt(o.minimum)+" – "+fmt(o.maximum),
          o.lines,o.non_ad_valorem,o.excluded]);
      }
    }
    if(lines.length>1)notes.push("000 单列作基准，伙伴缺失时不代填。优惠记录还需核对适用范围和原产地条件。");
    if(versions.size>1)notes.push("跨 HS 版本 "+[...versions].join(" / ")+"，请核对商品定义。");
    $("observations").hidden=!body.children.length;
    const found = lines.some(line => line.data.annual.length);
    $("no-data").hidden = found;
    $("no-title").textContent = lines.some(line => line.data.series) ? "所选年份没有年度税率" : "本地暂无年度税率";
    $("no-copy").textContent = lines.some(line => line.data.series)
      ? "请调整查询年份或更新数据。缺少记录不代表零税率。"
      : "点击「更新 WITS」获取该商品的历年税率。未采集与零税率分开显示。";
    $("series-info").textContent = found ? summary.join("   /   ")+" · "+(q.method==="reported"?"报告税率":"含估算从价等值")+"，按国内税目简单平均" : "";
    $("caution").textContent = notes.join("\n");
    const observations = lines[0].data.annual.filter(o => Number.isFinite(o.rate)).sort((a,b) => b.year-a.year);
    const latest = observations[0], previous = observations.find(o => o.year === latest.year-1);
    const metrics = $("metrics");
    metrics.replaceChildren();
    metrics.hidden = !latest;
    if (latest) {
      const diff = previous && latest.edition && latest.edition === previous.edition && latest.kind === previous.kind ? latest.rate-previous.rate : null;
      const stats = [
        [latest.year+" 年 · "+short(q.partner), fmt(latest.rate)],
        ["较上年（百分点）",diff == null ? "—" : (diff>0?"+":"")+fmt(diff,"")],
        ["当年税率范围",fmt(latest.minimum)+" – "+fmt(latest.maximum)],
        ["有值年度",observations.length+" / "+(q.end-q.start+1)]
      ];
      for (const [name,value] of stats) {
        const card=el("div");card.append(el("span",name),el("strong",value));metrics.append(card);
      }
    }
    plot(lines,q);
    const target = new URLSearchParams({trade_view:"analysis",hs_code:q.hs_code});
    if (edition) target.set("hs_version",edition);
    $("market").hidden=false;
    $("market").href = root+"/console?"+target+"#comtrade";
  }
  function updateGta() {
    const target = new URLSearchParams();
    if (/^\d{6}$/.test($("hs").value)) target.set("hs_code",$("hs").value);
    if (edition) target.set("hs_version",edition);
    $("gta").href=root+"/gta/?"+target;
  }
  $("hs").addEventListener("input", updateGta);
  function drawActions(d){
    const options=$("batches");options.replaceChildren();
    for(const b of d.choices)options.add(new Option(b.release+" · "+b.member+" #"+b.id,b.id));
    options.hidden=!d.choices.length;
    if(d.batch)options.value=String(d.batch);
    const choice=d.choices.find(c=>c.id===d.batch);
    $("summary").textContent=choice?d.total+" 条 · "+choice.source_name+" · SHA-256 "+choice.sha.slice(0,14)+"…　仅显示所选文件的原始字段。":
      "所选范围暂无变动记录。可导入 WTO–IMF 文件，按实施日查看税率调整。";
    $("changes").replaceChildren();$("pages").replaceChildren();$("action-table").hidden=!d.actions.length;
    for(const a of d.actions)row($("changes"),[a.effective,a.measure,a.edition,fmt(a.before),fmt(a.after),fmt(a.delta,""),(a.reference||"文件")+" · 行 "+a.line]);
    if(d.total>50){
      const pages=Math.ceil(d.total/50);
      if(d.page>1)$("pages").append(btn("上一页",()=>go(false,d.batch,d.page-1)));
      $("pages").append(el("span",d.page+" / "+pages));
      if(d.page<pages)$("pages").append(btn("下一页",()=>go(false,d.batch,d.page+1)));
    }
  }
  async function catalogue(){
    const data=await request("catalogue");
    $("recent").replaceChildren();$("imports").replaceChildren();
    if(!data.recent.length)$("recent").append(el("span","还没有 WITS 记录。"));
    for(const a of data.recent){
      const [r,p,h,m]=a.series.split("/");
      $("recent").append(btn(short(r)+" · "+short(p)+" · "+h+(m==="reported"?"":" · 估算")+(a.empty?" · 无记录":""),()=>{
        fill(r,p,h,m);go();$("query").scrollIntoView({block:"center"});
      }));
    }
    for(const a of data.imports){
      const line=el("div",null,"batch"),ex=a.example;
      line.append(el("span","WTO–IMF　"+a.release+" · "+a.member+" · "+a.n+" 行"),
        btn("查看首条所在序列",()=>{
          fill(ex.reporter,ex.partner,ex.hs);const y=Number(ex.effective.slice(0,4));$("start").value=Math.min(y,yr-10);$("end").value=Math.max(yr,y);
          go(false,a.id).then(()=>$("summary").scrollIntoView({block:"center"}));
        }));$("imports").append(line);
    }
  }
  async function go(sync=false,batch=null,page=1){
    if(!$("query").reportValidity())return;
    const id=++generation;
    try{
      const q=selection(),ps=q.partner==="000"?[q.partner]:[q.partner,"000"];
      const failures=[];
      const values = {...q,hs_version:edition,batch,page:page>1?page:null};
      record(values);
      updateGta();
      $("data").setAttribute("aria-busy","true");
      $("query-local").textContent = "查询中…";
      warn(sync?"正在向 WITS 请求历年记录，请稍候。":"");
      $("sync").disabled=true;
      if(sync){
        await Promise.all(ps.map(async partner=>{
          try{await request("wits",{reporter:q.reporter,partner,hs_code:q.hs_code,method:q.method,force:true})}
          catch(e){failures.push(short(partner)+" · "+e.message)}
        }));
      }
      const lines=await Promise.all(ps.map(async (p,i)=>{
        const args=new URLSearchParams({...q,partner:p,page:i?1:page});
        if(batch&&!i)args.set("batch",batch);
        return {p,data:await request("history?"+args),color:i?"#526cb2":"#0c8279"};
      }));
      if(id!==generation)return;

      drawAnnual(q,lines);drawActions(lines[0].data);
      lastQuery = JSON.stringify(values);
      $("scope").textContent=short(q.reporter)+"进口 · "+(q.partner==="000"?"伙伴代码 000":short(q.partner))+" · HS "+q.hs_code;
      warn(failures.length?failures.join(" / ")+"。下方仅显示已有本地记录。":sync?"WITS 检查完成，已刷新本地查询。":"",!!failures.length);
      if(sync)await catalogue();
    }catch(e){if(id===generation)warn(e.message+"  下方保留上次查询结果。",true)}
    finally {
      if(id===generation) {
        $("sync").disabled=false;
        $("query-local").textContent="查询本地";
        $("data").removeAttribute("aria-busy");
      }
    }
  }
  $("query").onsubmit=e=>{e.preventDefault();go(e.submitter===$("sync"))};
  $("batches").onchange=()=>go(false,Number($("batches").value));
  $("query").querySelectorAll("[data-ex]").forEach(b=>b.onclick=()=>{fill(...b.dataset.ex.split("/"));go()});
  $("open-import").onclick=()=>$("importer").showModal();$("close").onclick=()=>$("importer").close();
  function reset(){preview=null;$("mapping").hidden=true;put("upload-status")}
  $("file").onchange=()=>{reset();$("parts").hidden=true;$("member").replaceChildren()};
  $("row").oninput=reset;$("member").onchange=reset;
  function setBusy(b){for(const id of ["file","preview","save","row","member","close"])$(id).disabled=b}
  async function upload(op,opts){
    const file=$("file").files[0];if(!file||file.size>256*1024**2)throw Error("请选择不超过 256 MiB 的文件。");
    const h={"X-Filename":encodeURIComponent(file.name)};
    if(opts)h["X-Import-Options"]=JSON.stringify(opts);
    const q=new URLSearchParams({member:$("member").value,header_row:$("row").value});
    return await request("wto/"+op+"?"+q,file,h);
  }
  $("upload").onsubmit=async e=>{
    e.preventDefault();reset();put("upload-status","正在预览…");setBusy(true);
    try{
      preview=await upload("preview");const d=preview;
      $("member").replaceChildren();d.members.forEach(m=>$("member").add(new Option(m,m)));
      $("member").value=d.member;$("parts").hidden=d.members.length<2;
      if(d.choose){preview=null;put("upload-status","文件内含多张表。请在上方选择数据表，再点击「预览文件」。");return}
      $("sample").replaceChildren();row($("sample"),d.headers,true);d.sample.forEach(r=>row($("sample"),r));
      $("fields").replaceChildren();
      for(const [k,v]of Object.entries(d.fields)){
        const required=["reporter","partner","hs","effective"].includes(k);
        const l=el("label",v+(required?" *":"")),s=el("select");s.dataset.field=k;s.required=required;
        s.add(new Option("未映射",""));d.headers.forEach((h,i)=>s.add(new Option((i+1)+" · "+h,i)));
        s.value=d.mapping[k]??"";l.append(s);$("fields").append(l);
      }
      $("mapping").hidden=false;put("upload-status","预览成功，请核对样例、选择发布日及单位。");
    }catch(err){put("upload-status",err.message,true)}
    finally{setBusy(false)}
  };
  $("mapping").onsubmit=async e=>{
    e.preventDefault();if(!preview)return;
    const mapping={};$("fields").querySelectorAll("[data-field]").forEach(s=>{if(s.value!=="")mapping[s.dataset.field]=Number(s.value)});
    put("upload-status","正在校验及写入，请稍候…");setBusy(true);
    try{
      const d=await upload("commit",{sha:preview.sha,release:$("release").value,unit:$("units").value,mapping});
      $("mapping").hidden=true;
      put("upload-status",(d.duplicate?"已存在，未重复写入":"导入完成")+" · 第 "+d.batch+" 批，共 "+d.count+" 行。关闭后在「本地查询与导入记录」查看。");
      $("history").open=true;await catalogue();if ($("query").checkValidity()) await go();
    }catch(err){put("upload-status",err.message,true)}
    finally{setBusy(false)}
  };
  window.TradeTariffs = {
    async enter(params, force, access, update) {
      if (!ready) { setupMarkets(); ready=true; }
      record = update;
      const changed = key !== access;
      if (changed) {
        lastQuery="";
        reset();
        for (const id of ["annual","links","metrics","plot","legend","recent","imports","changes","batches","pages","summary","key","caution","series-info","scope"]) $(id).replaceChildren();
        for (const id of ["observations","action-table","batches","metrics","no-data"]) $(id).hidden=true;
      }
      key = access;
      edition = /^H[0-6]$/.test(params.get("hs_version")) ? params.get("hs_version") : "";
      const deep=(name,fallback)=>{
        const value=params.get(name)?.toUpperCase();
        return /^[A-Z0-9]{3}$/.test(value) ? (codes[value] || value) : fallback;
      };
      const year = name => /^(19|20)\d{2}$/.test(params.get(name)) ? Number(params.get(name)) : null;
      const when = year("year");
      const batch = /^[1-9]\d{0,13}$/.test(params.get("batch")) ? Number(params.get("batch")) : null;
      const page = /^[1-9]\d{0,5}$/.test(params.get("page")) ? Number(params.get("page")) : 1;
      const q = {
        reporter: deep("reporter","156"), partner:deep("partner","000"),
        hs_code:/^\d{6}$/.test(params.get("hs_code"))?params.get("hs_code"):"",
        method:params.get("method")==="aveestimated"?"aveestimated":"reported",
        start:year("start") || (when ? Math.max(1900,when-2) : yr-10),
        end:year("end") || (when ? Math.min(2099,when+1) : yr),
      };
      const signature = JSON.stringify({...q,hs_version:edition,batch,page:page>1?page:null});
      if(!force && !changed && signature===lastQuery && $("data").getAttribute("aria-busy")!=="true") return;
      $("start").value=q.start;
      $("end").value=q.end;
      fill(q.reporter,q.partner,q.hs_code,q.method);
      updateGta();
      if (q.hs_code) {
        await go(false,batch,page);
      } else {
        ++generation;
        lastQuery = "";
        $("data").removeAttribute("aria-busy");
        $("query-local").textContent="查询本地";
        $("sync").disabled=false;
        warn("");
        drawAnnual(q,[{p:q.partner,data:{annual:[]}}]);
        drawActions({choices:[],actions:[],total:0});
        $("key").textContent=$("scope").textContent="";
        $("market").hidden=true;
        $("no-title").textContent="选择要查询的商品";
        $("no-copy").textContent="输入六位 HS 编码，或使用上方的常用查询。先查本地记录，需要时再更新 WITS。";
        $("summary").textContent="选择商品后可查看已导入的变动记录。";
      }
      try { await catalogue(); } catch(e) { warn(e.message,true); }
    }
  };
})();
