(() => {
  "use strict";

  const series = [
    {key:"exports", label:"出口", color:"#187b70"},
    {key:"imports", label:"进口", color:"#376e9c"},
  ];
  const compact = new Intl.NumberFormat("zh-CN", {maximumFractionDigits:1, notation:"compact"});
  const colors = {
    exports: ["#abd7c7", "#c6e4d8", "#92cbbb", "#d5e8df", "#b5d2cf"],
    imports: ["#b6d5e9", "#d2e5f1", "#9ec6e1", "#dae8f1", "#afcddf"],
  };

  function signedText(value, fmt) {
    if (value == null) return "待核验";
    return (value > 0 ? "+" : "") + fmt(value);
  }

  function boxes(items, bounds) {
    if (items.length === 0) return [];
    if (items.length === 1) return [{item:items[0], ...bounds}];
    const {x,y,w,h} = bounds;
    const total = items.reduce((sum, item) => sum + item.amount, 0);
    let cut = 0, tally = 0;
    while (cut < items.length - 1 && tally < total / 2) {
      tally += items[cut++].amount;
    }
    const share = tally / total;
    const first = w >= h ? {x,y,w:w * share,h} : {x,y,w,h:h * share};
    const rest = w >= h ? {x:x + first.w,y,w:w - first.w,h} : {x,y:y + first.h,w,h:h - first.h};
    return [...boxes(items.slice(0,cut),first), ...boxes(items.slice(cut),rest)];
  }

  function create({get, el, button, shape, fmt, month, flowAmount, fileButton, request, cancel, url, setPrefix, close}) {
    let data, lastAddress, decimals = 0, direction = "exports", revision = 0;
    const panel = get("ce-partner-detail");
    const output = get("ce-partner-output");
    const message = get("ce-partner-status");
    const range = (start, end) => start === end ? month(end) : month(start) + " 至 " + month(end);
    const amount = value => value == null ? "—" : flowAmount(value, decimals);
    const signedAmount = value => value == null ? "待核验" :
      (value > 0 ? "+" : value < 0 ? "−" : "") + flowAmount(Math.abs(value), decimals);

    function drawTimeChart(id, bars) {
      const graph = get(id);
      graph.replaceChildren();
      const current = data.trend.current;
      const baseline = get("ce-partner-baseline").checked ? data.trend.baseline : [];
      const plotted = bars
        ? [...current, ...baseline].map(row => row.balance_usd)
        : [...current, ...baseline].flatMap(row => series.map(side => row[side.key].value_usd));
      if (!plotted.some(Number.isFinite)) {
        graph.append(el("p", "该范围暂无已核验金额。可展开逐月明细查看已观测记录。", "help"));
        return;
      }
      const width = Math.max(260, graph.clientWidth);
      const left = 46, right = width - 13, top = 16, bottom = 142;
      const max = Math.max(1, ...plotted.filter(Number.isFinite).map(Math.abs));
      const divisor = max >= 100000000 ? 100000000 : max >= 10000 ? 10000 : 1;
      const title = bars ? "贸易差额" : "贸易额";
      get(id + "-title").textContent = title + (divisor === 100000000 ? "（亿美元）" : divisor === 10000 ? "（万美元）" : "（美元）");
      const min = bars ? -max : 0;
      const y = value => bottom - (value - min) / (max - min) * (bottom - top);
      const step = (right - left) / current.length;
      const x = i => left + step * (i + .5);
      const svg = shape(graph, "svg", {viewBox:`0 0 ${width} 169`, role:"img",
        "aria-label": bars ? "逐月贸易差额柱状图" : "逐月进口和出口额折线图"});
      const ticks = bars ? [max, 0, -max] : [max, max / 2, 0];
      for (const tick of ticks) {
        shape(svg, "line", {x1:left,x2:right,y1:y(tick),y2:y(tick),
          stroke:tick === 0 ? "#8ba0aa" : "#dce6e8"});
        shape(svg, "text", {x:left-6,y:y(tick)+4,"text-anchor":"end",class:"ce-partner-tick"}, compact.format(tick / divisor));
      }
      const stride = Math.max(1, Math.ceil(33 / step));
      current.forEach((row, i) => {
        if ((i % stride === 0 && i + stride < current.length) || i === current.length - 1) {
          const label = current.length > 3 ? month(row.period).slice(5) + "月" : month(row.period);
          shape(svg, "text", {x:x(i),y:161,"text-anchor":"middle",class:"ce-partner-tick"}, label);
        }
      });
      [baseline,current].forEach((rows, isCurrent) => {
        if (bars) {
          const barWidth = Math.min(31, step * (baseline.length ? .27 : .48));
          rows.forEach((row,i) => {
            const value = row.balance_usd;
            if (value == null) return;
            const color = value >= 0 ? "#187b70" : "#ad593d";
            const center = x(i) + (baseline.length ? (isCurrent ? .54 : -.54) * barWidth : 0);
            const mark = shape(svg, "rect", {x:center-barWidth/2, y:Math.min(y(0),y(value))-(value === 0 ? .5 : 0),
              width:barWidth, height:Math.max(1, Math.abs(y(value)-y(0))), rx:1, fill:isCurrent ? color : "#fff",
              stroke:color, "stroke-dasharray":isCurrent ? "" : "3 2", "data-period":row.period});
            shape(mark, "title", {}, month(row.period) + " · 差额 " + signedText(value,fmt) + " 美元");
          });
          return;
        }
        for (const side of series) {
          let path = "", connected = false;
          const points = [];
          rows.forEach((row,i) => {
            const value = row[side.key].value_usd;
            if (value == null) { connected = false; return; }
            points.push([row, i, value]);
            path += `${connected ? "L" : "M"}${x(i)} ${y(value)} `;
            connected = true;
          });
          if (path) shape(svg, "path", {d:path,fill:"none",stroke:side.color,"stroke-width":2.2,
            "stroke-dasharray":isCurrent ? "" : "5 4","vector-effect":"non-scaling-stroke"});
          for (const [row,i,value] of points) {
            const dot = shape(svg, "circle", {cx:x(i),cy:y(value),r:isCurrent ? 2.7 : 2.3,
              fill:isCurrent ? side.color : "#fff",stroke:side.color,"data-period":row.period});
            shape(dot,"title",{},month(row.period) + " · " + side.label + " " + fmt(value) + " 美元");
          }
        }
      });
    }

    function drawMonthly() {
      drawTimeChart("ce-partner-lines", false);
      drawTimeChart("ce-partner-bars", true);
      const rows = [];
      for (const [label, values] of [["本期",data.trend.current], ["上年同期",data.trend.baseline]]) {
        for (const row of values) {
          const tr = el("tr");
          tr.append(el("th", label + " · " + month(row.period)));
          for (const side of [...series].reverse()) {
            const record = row[side.key];
            const cell = el("td", fmt(record.value_usd ?? record.observed_value_usd));
            const sources = el("div", null, "ce-partner-evidence");
            if (record.reason) sources.append(el("small", record.reason));
            for (const [index, proof] of record.evidence.entries()) {
              sources.append(fileButton(proof.file_id, "来源文件", "Parquet #" + proof.file_id));
              if (index === 9 && record.evidence.length > 10) {
                sources.append(el("small", `另有 ${record.evidence.length - 10} 份来源文件`));
                break;
              }
            }
            cell.append(sources);
            tr.append(cell);
          }
          tr.append(el("td", signedText(row.balance_usd,fmt)));
          rows.push(tr);
        }
      }
      get("ce-partner-month-rows").replaceChildren(...rows);
    }

    function focusProduct(code) {
      const row = get("ce-partner-contribution-rows").querySelector(`[data-product="${code}"]`);
      if (row) {
        row.focus({preventScroll:true});
        row.scrollIntoView({block:"nearest"});
      }
    }

    function drawProducts() {
      const root = data.cmd_code || "";
      const active = data.product_prefix || root;
      const crumbs = get("ce-partner-products-crumb");
      crumbs.replaceChildren();
      if (active !== root) {
        crumbs.append(button(root ? "HS " + root : "全部商品", () => setPrefix("")));
        if (active.length === 4 && root === "") crumbs.append(button("HS " + active.slice(0,2), () => setPrefix(active.slice(0,2))));
      }
      crumbs.append(el("span", active ? "HS " + active : "全部商品"));
      crumbs.append(el("small", data.hs_level === 2 ? "章" : data.hs_level === 4 ? "品目" : "子目"));
      for (const side of series) {
        const toggle = get("ce-partner-products-" + side.key);
        toggle.setAttribute("aria-pressed", String(direction === side.key));
        toggle.classList.toggle("primary", direction === side.key);
        toggle.classList.toggle("secondary", direction !== side.key);
      }

      const target = get("ce-partner-treemap");
      const basis = data.composition[direction];
      const trade = series.find(side => side.key === direction).label;
      const items = data.items.map(item => ({...item, amount:item.current[direction].observed_value_usd}))
        .filter(item => item.amount > 0).sort((a,b) => b.amount - a.amount);
      const tiles = items.slice(0,24);
      if (items.length > tiles.length) tiles.push({key:"other", name:"其他已列商品",
        amount:items.slice(tiles.length).reduce((sum,item) => sum + item.amount,0)});
      if (basis.unallocated_usd > 0) tiles.push({key:"residual", name:"未分列金额", amount:basis.unallocated_usd});
      get("ce-partner-product-note").textContent = `${trade}构成 · ${basis.basis === "verified_total" ? "核验合计" : "已观测小计"} ${amount(basis.basis_value_usd)}`;
      target.replaceChildren();
      target.classList.toggle("has-tiles", tiles.length > 0);
      if (!tiles.length) {
        target.append(el("p","所选范围暂无可绘制的商品金额。","help"));
      } else {
        const width = Math.max(270, target.clientWidth);
        const height = target.clientHeight;
        const available = boxes(tiles,{x:0,y:0,w:width,h:height});
        for (const [index, {item,x,y,w,h}] of available.entries()) {
          const isCode = /^\d+$/.test(item.key);
          const tile = isCode ? button(null, () => item.key.length < 6 ? setPrefix(item.key) : focusProduct(item.key), "ce-tree-tile")
            : el("div", null, "ce-tree-tile");
          tile.style.left = 100*x/width + "%";
          tile.style.top = 100*y/height + "%";
          tile.style.width = 100*w/width + "%";
          tile.style.height = 100*h/height + "%";
          tile.style.backgroundColor = isCode ? colors[direction][index % colors[direction].length] : "#e3e9ed";
          const name = (isCode ? "HS " + item.key + " · " : "") + item.name;
          tile.title = name + " · " + fmt(item.amount) + " 美元";
          tile.setAttribute("aria-label", tile.title);
          if (isCode) tile.dataset.product = item.key;
          if (w > 41 && h > 22) tile.append(el("strong", isCode ? item.key : item.name));
          if (isCode && w > 78 && h > 38) tile.append(el("span", item.name));
          if (w > 104 && h > 53) tile.append(el("small", amount(item.amount)));
          target.append(tile);
        }
      }

      const rows = [...data.items].sort((a,b) => Number(a.contribution_usd == null) - Number(b.contribution_usd == null)
        || Math.abs(b.contribution_usd ?? 0) - Math.abs(a.contribution_usd ?? 0)
        || a.key.localeCompare(b.key));
      const table = get("ce-partner-contribution-rows");
      table.replaceChildren(...rows.map(item => {
        const row = el("tr");
        row.tabIndex = -1;
        row.dataset.product = item.key;
        const name = el("th");
        name.scope = "row";
        const label = item.key + " · " + item.name;
        name.append(item.key.length < 6 ? button(label, () => setPrefix(item.key)) : el("span",label));
        row.append(name, el("td",signedText(item.contribution_usd,fmt),item.contribution_usd > 0 ? "ce-balance-surplus"
          : item.contribution_usd < 0 ? "ce-balance-deficit" : ""), el("td",signedText(item.current.balance_usd,fmt)),
          el("td",signedText(item.baseline.balance_usd,fmt)));
        for (const key of ["imports","exports"]) {
          const value = item.current[key];
          const cell = el("td", fmt(value.value_usd ?? value.observed_value_usd));
          if (value.value_usd == null && value.observed_value_usd != null) cell.append(el("small","已观测"));
          row.append(cell);
        }
        return row;
      }));
      get("ce-partner-no-products").hidden = rows.length > 0;
      const totals = data.product_totals;
      const note = [`已核验 ${totals.matched_products}/${rows.length} 个商品的同比贡献`];
      if (totals.unallocated_change_usd != null) {
        note.push("本范围差额变动 " + signedAmount(totals.change_usd));
        if (totals.unallocated_change_usd !== 0) note.push("未分解变动 " + signedAmount(totals.unallocated_change_usd));
      } else {
        note.push("本范围差额变动待核验");
      }
      get("ce-partner-contribution-note").textContent = note.join(" · ");
      window.TradeViewChinaStructure.drawWaterfall(data, code => {
        if (code.length < 6) setPrefix(code);
        else focusProduct(code);
      });
    }

    function draw() {
      get("ce-partner-heading").textContent = data.partner_name + " · 进出口详情";
      get("ce-partner-window").textContent = [
        range(data.period_from,data.period_to),
        "上年同期 " + range(data.baseline_from,data.baseline_to),
        data.classification_code, data.cmd_code ? "HS " + data.cmd_code : "全部商品",
      ].join(" · ");
      const now = data.trend.current_total;
      const before = data.trend.baseline_total;
      const note = [`进口核验 ${now.imports.months_verified}/${data.months} 月 · 出口核验 ${now.exports.months_verified}/${data.months} 月`,
        "本期差额 " + signedAmount(now.balance_usd), "上年同期差额 " + signedAmount(before.balance_usd),
        "同比变动 " + signedAmount(data.trend.change_usd)];
      if (!data.comparable_members && typeof data.partner === "string") note.push("存在报告成员范围变化");
      get("ce-partner-coverage").textContent = note.join(" · ");
      message.textContent = "";
      output.hidden = false;
      drawMonthly();
      drawProducts();
    }

    async function load(args, name, precision, force) {
      const token = ++revision;
      const address = url("/comtrade/china-exports/partner",args);
      panel.hidden = false;
      decimals = precision;
      if (!force && address === lastAddress && data) return draw();
      cancel("ce-partner");
      output.hidden = true;
      get("ce-partner-heading").textContent = name + " · 进出口详情";
      get("ce-partner-window").textContent = "";
      message.textContent = "读取该伙伴的月度记录和商品明细…";
      try {
        const result = await request(address, {scope:"ce-partner"});
        if (token !== revision) return;
        data = result;
        lastAddress = address;
        draw();
      } catch (error) {
        if (token === revision && error.name !== "AbortError") message.textContent = error.message || "暂时无法查看伙伴详情。";
      }
    }

    function hide() {
      revision += 1;
      cancel("ce-partner");
      panel.hidden = true;
    }

    for (const side of series) get("ce-partner-products-" + side.key).addEventListener("click", () => {
      direction = side.key;
      if (data && !output.hidden) drawProducts();
    });
    get("ce-partner-baseline").addEventListener("change", () => { if (data) drawMonthly(); });
    get("ce-partner-close").addEventListener("click", close);
    let mapWidth;
    const map = get("ce-partner-treemap");
    const observer = new ResizeObserver(() => {
      const width = map.clientWidth;
      if (width > 0 && width !== mapWidth && !output.hidden && data) {
        drawProducts();
        drawTimeChart("ce-partner-lines", false);
        drawTimeChart("ce-partner-bars", true);
      }
      mapWidth = width;
    });
    observer.observe(map);
    return {load, hide};
  }

  window.TradeViewChinaPartner = {create};
})();
