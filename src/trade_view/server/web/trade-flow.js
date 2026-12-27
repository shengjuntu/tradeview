(() => {
  "use strict";
  const colors = ["#16786e","#557392","#986747","#707198","#6e8251","#a7b8b3"];
  const numbers = new Intl.NumberFormat("zh-CN",{maximumFractionDigits:2});
  const shares = new Intl.NumberFormat("zh-CN",{style:"percent",maximumFractionDigits:2});
  function node(tag,text,cls) {
    const n=document.createElement(tag);
    if(text!=null)n.textContent=text;
    if(cls)n.className=cls;
    return n;
  }
  function shape(parent,tag,attrs) {
    const n=document.createElementNS("http://www.w3.org/2000/svg",tag);
    for(const [key,value] of Object.entries(attrs)) n.setAttribute(key,String(value));
    parent.append(n); return n;
  }
  function renderMarkets(container,markets,onSelect) {
    const status=text=>container.replaceChildren(node("p",text,"help"));
    if (!markets.length || markets.some(m=>!Number.isFinite(m.world)||m.world<=0)) {
      status("世界进口总额未知或为零，暂时没有可绘制的贸易流。");return;
    }
    const all=markets.map(m=>new Map(m.suppliers.map(s=>[s.code,s])));
    for(const [i,m] of markets.entries()) {
      const unique=all[i].size===m.suppliers.length;
      const invalid=m.suppliers.some(s=>!Number.isInteger(s.code)||s.code<=0||!Number.isFinite(s.value)||s.value<0);
      if (!unique || invalid) { status("单列来源含无效编码或金额，暂无法绘制流向。");return; }
      const sum=m.suppliers.reduce((v,s)=>v+s.value,0);
      if (sum-m.world>Math.max(m.world,1)*1e-10) {status("单列来源超出世界进口总额，请核对统计口径。");return;}
    }
    // Missing bilateral records carry no known value. For comparisons, show
    // only the common reported origins and leave the rest in each total.
    const origins=[...all[0].values()].filter(s=>all.every(map=>map.has(s.code)))
      .map(s=>({...s,values:all.map(map=>map.get(s.code).value)}))
      .map(s=>({...s,sum:s.values.reduce((a,b)=>a+b,0)})).filter(s=>s.sum>0)
      .sort((a,b)=>b.sum-a.sum || a.code-b.code).slice(0,5);
    if (!origins.length) { status("当前市场之间缺少可核对的相同供应来源。");return; }
    const rest=markets.map((m,j)=>Math.max(0,m.world-origins.reduce((n,o)=>n+o.values[j],0)));
    if(rest.some(v=>v>0)) origins.push({name:"其他／未单列",code:null,values:rest,sum:rest.reduce((a,b)=>a+b,0)});
    const total=markets.reduce((n,m)=>n+m.world,0);
    const scale=142/total, outer=19, nodeWidth=4, plotWidth=270;
    const padding=36, height=2*outer +142 +(origins.length-1)*padding;
    const frame=node("section",null,"tv-supply-flow"), heading=node("div",null,"sf-head");
    heading.append(node("span","供应来源"),node("span","进口市场"));
    const chart=node("div",null,"sf-chart"), left=node("div",null,"sf-labels"), right=node("div",null,"sf-labels");
    chart.style.height=height+"px"; chart.append(left);
    const svg=shape(chart,"svg",{viewBox:"0 0 "+plotWidth+" "+height,preserveAspectRatio:"none",role:"group","aria-label":"供应来源至所选进口市场，流带宽度表示美元金额"});
    chart.append(right);
    const targetYs=[], used=markets.map(()=>0);
    const targetGap=markets.length>1 ? 45 : 0;
    let targetY=(height-142-targetGap*(markets.length-1))/2;
    for(const m of markets) {
      targetYs.push(targetY);
      const t=m.world*scale, label=node("div",null,"sf-market");
      shape(svg,"rect",{x:plotWidth-nodeWidth,y:targetY,width:nodeWidth,height:t,fill:"#31605d"});
      label.append(node("strong",m.market),node("small",numbers.format(m.world)+" 美元"));
      label.style.top=(targetY+t/2)+"px"; right.append(label); targetY+=t+targetGap;
    }
    let sourceY=outer;
    origins.forEach((origin,i)=>{
      const thickness=origin.sum*scale;
      const selectable=origin.code!=null && typeof onSelect==="function";
      const color=origin.code==null ? colors[5] : colors[i];
      const label=node(selectable && markets.length===1 ? "button" : "span",null,"sf-source");
      label.style.top=(sourceY+thickness/2)+"px";
      label.append(node("span",origin.name || String(origin.code)),node("small",shares.format(origin.sum/total)));
      if(label.tagName==="BUTTON") {label.type="button"; label.addEventListener("click",()=>onSelect(markets[0].code,origin.code));}
      left.append(label);
      shape(svg,"rect",{x:0,y:sourceY,width:nodeWidth,height:thickness,fill:color});
      let consumed=0;
      origin.values.forEach((value,j)=>{
        if(!value) return;
        const t=value*scale, y=sourceY+consumed, b=targetYs[j]+used[j], end=plotWidth-nodeWidth;
        const path=shape(svg,"path",{d:`M${nodeWidth} ${y} C128 ${y} 142 ${b} ${end} ${b} V${b+t} C142 ${b+t} 128 ${y+t} ${nodeWidth} ${y+t} Z`,fill:color,opacity:".78"});
        const title=(origin.name || origin.code)+" → "+markets[j].market+" · "+numbers.format(value)+" 美元 · 占该市场 "+shares.format(value/markets[j].world);
        shape(path,"title",{}).textContent=title;
        if(selectable) {
          path.setAttribute("role","button"); path.setAttribute("tabindex","0"); path.setAttribute("aria-label","查看明细："+title);
          const choose=()=>onSelect(markets[j].code,origin.code);
          path.addEventListener("click",choose);path.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();choose();}});
        }
        consumed+=t;used[j]+=t;
      });
      sourceY+=thickness+padding;
    });
    frame.append(heading,chart,node("p",markets.length===1
      ? "按美元金额绘制；其他／未单列为世界总额扣除单列来源的余额。"
      : "两市场使用同一美元尺度，只单列双方均有金额的前五个来源；各市场剩余额度合并为其他／未单列。","sf-foot"));
    container.replaceChildren(frame);
  }
  function render(container, {market,world,suppliers,onSelect}) {
    renderMarkets(container,[{code:null,market,world,suppliers}],(_,partner)=>onSelect?.(partner));
  }
  window.TradeViewTradeFlow={render,renderMarkets};
})();
