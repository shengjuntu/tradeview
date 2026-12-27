(() => {
  "use strict";
  const get = id => document.getElementById(id);
  const number = new Intl.NumberFormat("zh-CN", {maximumFractionDigits: 2});
  const short = new Intl.NumberFormat("zh-CN", {notation: "compact", maximumFractionDigits: 2});
  const fmt = value => Number.isFinite(value) ? number.format(value) : "—";
  const percent = value => Number.isFinite(value) ? fmt(value) + "%" : "—";
  const month = value => value ? value.slice(0, 4) + "-" + value.slice(4) : "";
  const monthCode = /^[1-9]\d{3}(?:0[1-9]|1[0-2])$/;
  const product = /^(?:\d{2}){1,3}$/;
  const edition = /^H[0-6]$/;
  const colors = ["#117d75", "#3973a4", "#bc8350", "#6a659d", "#809154", "#b35f79", "#3c889c", "#8b6656", "#92a9ad", "#bec8ca"];
  const ns = "http://www.w3.org/2000/svg";

  function el(tag, label, cls) {
    const node = document.createElement(tag);
    if (label != null) node.textContent = label;
    if (cls) node.className = cls;
    return node;
  }
  function button(label, action, cls = "text-button") {
    const node = el("button", label, cls);
    node.type = "button";
    node.addEventListener("click", action);
    return node;
  }
  function shape(parent, tag, attrs, value) {
    const node = document.createElementNS(ns, tag);
    for (const [name, attr] of Object.entries(attrs)) node.setAttribute(name, String(attr));
    if (value != null) node.textContent = value;
    parent.append(node);
    return node;
  }
  function url(path, query) {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) if (value != null && value !== "") params.set(key, value);
    return path + "?" + params;
  }
  function palette(part, index) {
    return part.key === "unallocated" ? colors[9] : part.key === "other" ? colors[8] : colors[index % 8];
  }
  function isItem(part) {
    return part.key !== "other" && part.key !== "unallocated";
  }
  const dollars = value => "US$ " + short.format(value);
  const flowNotes = {
    coverage_unverified: "该月尚未采齐或核验。线宽按已观测金额绘制。",
    world_total_missing: "有月份缺少全球合计。线宽按已观测金额绘制。",
    world_total_mismatch: "已列伙伴金额与全球合计无法对齐。线宽按已观测金额绘制。",
    world_total_zero: "全球合计为零。线宽按已观测金额绘制。",
    overlap_conflict: "重叠关税区金额存在冲突。图中采用较细的已观测金额。",
  };
  const flowNames = {
    X: {trade:"出口", partner:"目的地", sankey:"出口目的地桑基图"},
    M: {trade:"进口", partner:"来源地", sankey:"进口来源桑基图"},
  };
  const periodLabel = mix => mix.period_from && mix.period_from !== mix.period_to
    ? month(mix.period_from) + " 至 " + month(mix.period_to) : month(mix.period);

  function pie(container, parts, total, choose, selection, trade) {
    let used = 0;
    const stops = parts.map((part, i) => {
      const start = used;
      used = Math.min(360, used + 360 * part.value_usd / total);
      return palette(part, i) + " " + start + "deg " + used + "deg";
    });
    const fig = el("figure", null, "ce-pie-row");
    const graph = el("div", null, "ce-pie");
    graph.setAttribute("role", "img");
    graph.setAttribute("aria-label", `中国${trade}商品占比图，逐项金额与比例见图例`);
    graph.title = trade + "额 " + fmt(total) + " 美元";
    graph.style.backgroundImage = "conic-gradient(from -90deg, " + stops.join(",") + ")";
    const center = el("div", null, "ce-pie-center");
    center.append(el("small", "本范围" + trade + "额"), el("strong", dollars(total)));
    graph.append(center);
    const list = el("ul", null, "ce-legend");
    parts.forEach((part, i) => {
      const row = el("li");
      const marker = el("span", null, "ce-swatch");
      marker.style.backgroundColor = palette(part, i);
      const label = isItem(part) ? button(part.name, () => choose(part.key)) : el("span", part.name);
      label.title = part.name;
      if (String(part.key) === selection) row.classList.add("ce-chart-selected");
      row.append(marker, label, el("small", part.observed_only ? "已观测" : percent(100 * part.value_usd / total)));
      list.append(row);
    });
    fig.append(graph, list);
    container.replaceChildren(fig);
  }

  const groupingLabels = {country:"国家或地区", bloc:"欧盟、东盟各自合并", eu:"仅合并欧盟",
    asean:"仅合并东盟", continent:"按大洲（UN M49）"};
  const amountFormats = {
    0: new Intl.NumberFormat("zh-CN", {maximumFractionDigits:0}),
    2: new Intl.NumberFormat("zh-CN", {minimumFractionDigits:2, maximumFractionDigits:2}),
  };
  function flowAmount(value, decimals) {
    const billions = value / 100000000;
    const min = decimals ? 0.01 : 1;
    return (billions > 0 && billions < min ? "<" + min : amountFormats[decimals].format(billions)) + " 亿美元";
  }
  function flowFacts(band, {mode, basis_value_usd: total}, decimals) {
    const output = [flowAmount(band.value_usd, decimals)];
    if (mode === "world") output.push(band.observed_only ? "已观测" : percent(100 * band.value_usd / total));
    return output.join(" · ");
  }
  function flowBasis(data, trade) {
    return data.mode === "world" ? "全球" + trade + "额" : "已观测小计";
  }
  function flowLayout(bands, total) {
    const sourceHeight = Math.min(220, 100 + bands.length * 17);
    let height = 0;
    const nodes = bands.map((band, index) => {
      const thickness = sourceHeight * band.value_usd / total;
      const slot = Math.max(52, thickness + 12);
      const center = height + slot / 2;
      height += slot;
      return {band, color:palette(band, index), thickness, center};
    });
    const origin = Math.min(height / 2, 235) - sourceHeight / 2;
    let from = origin;
    for (const node of nodes) {
      const {thickness, center} = node;
      const to = center - thickness / 2;
      node.to = to;
      node.path = `M13 ${from} C255 ${from} 386 ${to} 629 ${to} V${to+thickness} C386 ${to+thickness} 255 ${from+thickness} 13 ${from+thickness} Z`;
      from += thickness;
    }
    return {nodes, height, origin, sourceHeight};
  }

  function flow(container, data, choose, selection, decimals, direction) {
    const inbound = direction === "M";
    const names = flowNames[direction];
    const {basis_value_usd: total} = data;
    const {nodes, height, origin, sourceHeight} = flowLayout(data.bands, total);
    const fig = el("figure", null, inbound ? "ce-sankey ce-sankey-import" : "ce-sankey");
    const reporter = el("div", null, "ce-sankey-source");
    const partners = el("div", null, "ce-sankey-destinations");
    const figureTitle = flowBasis(data, names.trade);
    reporter.append(el("small", "报告方"), el("strong", "中国"), el("span", flowAmount(total, decimals)), el("small", figureTitle));
    reporter.title = figureTitle + " " + fmt(total) + " 美元";

    const graph = el("div", null, "ce-sankey-plot");
    const svg = shape(graph, "svg", {viewBox:"0 0 640 " + height, preserveAspectRatio:"none", role:"group",
      "aria-label":"中国" + names.sankey + (inbound ? "，从来源地流向中国" : "，从中国流向目的地")});
    const plot = inbound ? shape(svg, "g", {transform:"translate(640 0) scale(-1 1)"}) : svg;
    fig.style.setProperty("--ce-flow-height", height + "px");
    reporter.style.marginTop = (origin + sourceHeight / 2) + "px";
    shape(plot, "rect", {x:0, y:origin, width:13, height:sourceHeight, fill:colors[0], rx:1.5});
    let hovered = "", focused = "";
    const entries = [];
    const paint = () => {
      const active = focused || hovered || selection;
      for (const entry of entries) {
        const match = active === entry.code;
        entry.ribbon.classList.toggle("ce-flow-emphasis", match);
        entry.ribbon.classList.toggle("ce-flow-dim", Boolean(active) && !match);
        entry.label.classList.toggle("ce-chart-selected", match);
      }
    };
    nodes.forEach(({band, thickness, center, color, to, path}) => {
      const ribbon = shape(plot, "path", {fill:color, class:"ce-flow-band", d:path});
      shape(plot, "rect", {x:629,y:to,width:11,height:thickness,fill:color,rx:1});
      const caption = band.name + " · " + fmt(band.value_usd) + " 美元";
      shape(ribbon, "title", {}, (inbound ? band.name + " → 中国" : "中国 → " + band.name)
        + " · " + fmt(band.value_usd) + " 美元");
      const code = String(band.key);
      const label = isItem(band) ? button(null, () => choose(band.key), "ce-sankey-label")
        : el("span", null, "ce-sankey-label");
      label.style.top = center + "px";
      label.style.setProperty("--ce-band", color);
      label.title = caption;
      const action = typeof band.key === "number" ? "，查看月度趋势" : "，查看组成地区";
      label.setAttribute("aria-label", caption + (isItem(band) ? action : ""));
      const facts = flowFacts(band, data, decimals);
      label.append(el("span", band.name, "ce-sankey-name"), el("small", facts));
      partners.append(label);
      for (const target of [ribbon, label]) {
        target.addEventListener("pointerenter", () => { hovered = code; paint(); });
        target.addEventListener("pointerleave", () => { hovered = ""; paint(); });
      }
      if (isItem(band)) {
        ribbon.classList.add("ce-flow-link");
        ribbon.addEventListener("click", () => choose(band.key));
        label.addEventListener("focus", () => { focused = code; paint(); });
        label.addEventListener("blur", () => { focused = ""; paint(); });
      }
      entries.push({code, ribbon, label});
    });
    fig.append(...(inbound ? [partners, graph, reporter] : [reporter, graph, partners]));
    paint();
    container.replaceChildren(fig);
  }

  async function saveFlowPng(mix, decimals, note) {
    const data = mix.flow;
    const inbound = mix.flow_code === "M";
    const names = flowNames[mix.flow_code];
    const {nodes, height, origin, sourceHeight} = flowLayout(data.bands, data.basis_value_usd);
    const width = 1260, top = 118, fullHeight = height + top + 64;
    const scale = Math.min(2, 16384 / fullHeight, Math.sqrt(17000000 / (width * fullHeight)));
    const canvas = document.createElement("canvas");
    canvas.width = Math.ceil(width * scale);
    canvas.height = Math.ceil(fullHeight * scale);
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("当前浏览器无法生成图片。");
    ctx.scale(scale, scale);
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, width + 1, fullHeight + 1);
    ctx.textBaseline = "middle";
    function label(value, x, y, size = 17, color = "#536774", weight = 400, maxWidth = 350) {
      ctx.font = `${weight} ${size}px system-ui, "Microsoft YaHei", "Noto Sans CJK SC", sans-serif`;
      ctx.fillStyle = color;
      ctx.fillText(value, x, y, maxWidth);
    }
    label("中国" + names.sankey, 30, 34, 29, "#153a40", 650, 1140);
    const scope = mix.cmd_code ? "HS " + mix.cmd_code : "全部商品";
    const coverage = mix.coverage;
    const verified = mix.months > 1 ? `核验 ${coverage.months_verified}/${coverage.months_requested} 月` : "";
    label([periodLabel(mix), mix.classification_code, scope, groupingLabels[mix.destination_grouping], verified]
      .filter(Boolean).join(" · "),
      30, 71, 17, "#536774", 400, 1140);
    ctx.strokeStyle = "#e5ebee";
    ctx.beginPath();
    ctx.moveTo(30, 93);
    ctx.lineTo(width - 30, 93);
    ctx.stroke();
    ctx.save();
    ctx.translate(inbound ? width - 188 : 188, top);
    ctx.scale(inbound ? -1.02 : 1.02, 1);
    ctx.fillStyle = colors[0];
    ctx.fillRect(0, origin, 13, sourceHeight);
    for (const node of nodes) {
      ctx.fillStyle = node.color;
      ctx.globalAlpha = .72;
      ctx.fill(new Path2D(node.path));
      ctx.globalAlpha = 1;
      ctx.fillRect(629, node.to, 11, node.thickness);
    }
    ctx.restore();

    const midpoint = top + origin + sourceHeight / 2;
    const reportX = inbound ? 1100 : 30;
    label("报告方", reportX, midpoint - 29);
    label("中国", reportX, midpoint - 3, 25, "#153a40", 650);
    label(flowAmount(data.basis_value_usd, decimals), reportX, midpoint + 26, 17, colors[0], 650, 148);
    label(flowBasis(data, names.trade), reportX, midpoint + 49, 15);
    for (const {band, color, center} of nodes) {
      const y = top + center;
      ctx.fillStyle = color;
      const markerX = inbound ? 30 : 852;
      ctx.fillRect(markerX, y - 17, 3, 34);
      label(band.name, markerX + 13, y - 9, 17, "#203841", 650, 360);
      label(flowFacts(band, data, decimals), markerX + 13, y + 10, 15);
    }
    label(note, 30, top + height + 17, 15, "#536774", 400, 1195);
    label("UN Comtrade · 中国申报（156）", 30, top + height + 42, 15);
    const period = mix.period_from === mix.period_to ? mix.period : `${mix.period_from}-${mix.period_to}`;
    return savePng(canvas, `tradeview-china-${inbound ? "imports" : "exports"}-${period}-${mix.cmd_code || "all"}-${mix.destination_grouping}.png`);
  }

  async function savePng(canvas, filename) {
    const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
    if (!blob) throw new Error("图片生成失败。");
    const link = document.createElement("a");
    const objectUrl = URL.createObjectURL(blob);
    link.href = objectUrl;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(objectUrl), 30000);
  }

  function line(container, rows, measure, trade) {
    container.replaceChildren();
    const points = rows.map(row => row[measure]);
    if (!points.some(Number.isFinite)) return;
    const max = Math.max(...points.filter(Number.isFinite), measure === "share_pct" ? 1 : 0.01);
    const chart = shape(container, "svg", {viewBox:"0 0 600 198", class:"ce-line", role:"img",
      "aria-label": "月度" + trade + (measure === "share_pct" ? "占比折线图" : "额折线图")});
    const plotY = value => 163 - 138 * value / max;
    [0, max / 2, max].forEach(value => {
      const y = plotY(value);
      shape(chart, "line", {x1:80,x2:596,y1:y,y2:y,stroke:"#e3e9ee"});
      shape(chart, "text", {x:72,y:y+4,"text-anchor":"end",class:"ce-tick"}, measure === "share_pct" ? percent(value) : short.format(value));
    });
    let connected = false;
    let path = "";
    rows.forEach((row, i) => {
      const x = rows.length === 1 ? 338 : 80 + 516 * i / (rows.length - 1);
      const value = points[i];
      if (i === 0 || i === Math.floor((rows.length - 1) / 2) || i === rows.length - 1) {
        const anchor = i === 0 ? "start" : i === rows.length - 1 ? "end" : "middle";
        shape(chart, "text", {x,y:187,"text-anchor":anchor,class:"ce-tick"}, month(row.period));
      }
      if (!Number.isFinite(value)) { connected = false; return; }
      const y = plotY(value);
      path += `${connected ? "L" : "M"}${x} ${y} `;
      connected = true;
      const dot = shape(chart, "circle", {cx:x,cy:y,r:3.1,fill:colors[0]});
      shape(dot, "title", {}, month(row.period) + " · " + (measure === "share_pct" ? percent(value) : fmt(value) + " 美元"));
    });
    shape(chart, "path", {d:path,stroke:colors[0],"stroke-width":2.4,fill:"none"});
  }

  function firstMonth(end, count) {
    const n = Number(end.slice(0,4)) * 12 + Number(end.slice(4)) - count;
    return String(Math.floor(n / 12)).padStart(4, "0") + String(n % 12 + 1).padStart(2, "0");
  }
  function fromUrl(params) {
    const read = (key, regex) => regex.test(params.get(key) || "") ? params.get(key) : "";
    const depth = read("ce_level", /^[246]$/) || "2";
    const parent = read("ce_parent", /^(?:\d{2}){1,2}$/);
    return {
      mode: params.get("ce_group") === "destination" ? "destination" : "product",
      period: read("ce_month", monthCode), edition: read("ce_edition", edition),
      depth, parent: Number(depth) === parent.length + 2 ? parent : "",
      code: read("ce_code", product),
      drill: read("ce_drill", /^(?:\d{2}){1,2}$/),
      pick: read("ce_pick", /^(?:\d{1,4}|\d{6}|eu|asean|africa|americas|asia|europe|oceania|unclassified)$/),
      geography: read("ce_geography", /^(?:country|bloc|eu|asean|continent)$/) || "country",
      direction: read("ce_direction", /^[XMB]$/) || "X",
      months: read("ce_months", /^(?:1|3|6|12)$/) || "1",
      tail: read("ce_tail", /^(?:0|5)$/) || "0",
      precision: read("ce_precision", /^[02]$/) || "0",
      page: Math.max(1, Math.min(100000, Number(read("ce_page", /^\d{1,6}$/)) || 1)),
    };
  }

  function create({request, cancel, open, fileButton}) {
    let query, mix, mixUrl, revision = 0, trendRevision = 0;
    let series, currentSelection;
    const balance = window.TradeViewChinaBalance.create({get, el, button, shape, fmt, flowAmount, fileButton, savePng,
      periodLabel, groupingLabels});
    const partner = window.TradeViewChinaPartner.create({get, el, button, shape, fmt, month, flowAmount, fileButton,
      request, cancel, url, setPrefix: drill => go({...query, drill}), close: () => {
        go({...query, pick:"", drill:""});
        get("ce-chart-zone").scrollIntoView({block:"start"});
      }});
    const matrix = window.TradeViewDiscovery.createMatrix({request, cancel, onCell: (code, key, result) => {
      get("ce-matrix-panel").open = false;
      const pick = String(key);
      Promise.resolve(go({...query, direction:"B", code, pick, drill:"",
        period:result.window.current_to, edition:result.classification_code})).then(() => {
        const panel = get("ce-partner-detail");
        if (!panel.hidden && query.pick === pick && query.code === code) panel.scrollIntoView({block:"start"});
      });
    }});
    const structure = window.TradeViewChinaStructure.createTrend({request, cancel, fileButton, url});
    const periodCharts = window.TradeViewChinaPeriods.create({get, el, shape, fmt, month, url, request, cancel, fileButton});
    const comparing = () => query.direction === "B";
    const downloadable = () => Boolean(comparing() ? mix?.plot.length : mix?.flow?.bands.length);

    function go(q) {
      return open({trade_view:"china", ce_group:q.mode, ce_month:q.period, ce_edition:q.edition,
        ce_level:q.depth, ce_parent:q.parent, ce_code:q.code, ce_pick:q.pick,
        ce_drill:q.direction === "B" && q.pick ? q.drill : "", ce_page:q.page > 1 ? q.page : "",
        ce_geography:q.geography === "country" ? "" : q.geography,
        ce_direction:q.direction === "X" ? "" : q.direction, ce_months:q.months === "1" ? "" : q.months,
        ce_tail:q.tail === "0" ? "" : q.tail,
        ce_precision:q.precision === "0" ? "" : q.precision});
    }
    function stable() {
      return {...query, period:mix?.period || query.period, edition:mix?.classification_code || query.edition};
    }
    function controls(q) {
      get("ce-period").value = month(q.period);
      get("ce-edition").value = q.edition;
      get("ce-level").value = q.depth;
      get("ce-code").value = q.code;
      get("ce-destination-grouping").value = q.geography;
      get("ce-flow-tail").value = q.tail;
      get("ce-direction").value = q.direction;
      get("ce-month-count").value = q.months;
      get("ce-destinations").textContent = "按" + (flowNames[q.direction]?.partner || "伙伴") + "看";
      get("ce-amount-precision").value = q.precision;
      const comparison = q.direction === "B";
      get("ce-modes").hidden = comparison;
      const products = !comparison && q.mode === "product";
      get("ce-level-label").hidden = !products;
      get("ce-code-label").hidden = products;
      for (const [id, active] of [["ce-products", products], ["ce-destinations", !products]]) {
        get(id).classList.toggle("primary", active);
        get(id).classList.toggle("secondary", !active);
        get(id).setAttribute("aria-pressed", active);
      }
    }
    function select(key) {
      return Promise.resolve(go({...stable(), pick:String(key)})).then(() => {
        const target = mix?.members_by_group?.[String(key)] ? get("ce-destination-members") : get("ce-detail");
        if (!target.hidden) target.scrollIntoView?.({block:"start"});
      });
    }
    function rowFor(key) {
      return mix.items.find(row => String(row.key) === key)
        || (mix.flow?.bands || mix.chart || []).find(row => String(row.key) === key)
        || Object.values(mix.members_by_group || {}).flat().find(row => String(row.key) === key)
        || {key, name:key};
    }
    function drawMembers() {
      const panel = get("ce-destination-members");
      const members = mix?.members_by_group?.[query.pick];
      panel.hidden = !members;
      if (!members) return;
      get("ce-member-title").textContent = rowFor(query.pick).name + " · 组成地区";
      const observed = members.filter(item => item.observed_value_usd != null).length;
      const membership = mix.months > 1 ? "仅累计归入本组时的已列金额。来源链接指向最近一条记录。" : "";
      get("ce-member-note").textContent = `${observed} / ${members.length} 个本期已列成员有金额。${membership}点名称可看该国家或地区的月度走势。`;
      const body = get("ce-member-rows");
      body.replaceChildren();
      for (const item of members) {
        const destination = el("td");
        destination.append(button(`${item.name} (${item.key})`, () => select(item.key)));
        const source = el("td");
        if (item.file_id) source.append(fileButton(item.file_id, "来源 Parquet", `文件 #${item.file_id}`));
        const row = el("tr");
        row.append(destination, el("td", fmt(item.observed_value_usd)), source);
        body.append(row);
      }
    }
    function drawBalance() {
      const {world, months, plot} = mix;
      const summary = [periodLabel(mix), mix.classification_code, mix.cmd_code ? "HS " + mix.cmd_code : "全部商品",
        "中国申报 · 美元", `进口核验 ${world.imports.months_verified}/${months} 月`,
        `出口核验 ${world.exports.months_verified}/${months} 月`];
      get("ce-summary").textContent = summary.filter(Boolean).join(" · ");
      const monthsCovered = world.imports.by_month.length;
      get("ce-month-coverage").hidden = !monthsCovered;
      get("ce-month-coverage-rows").replaceChildren(...world.imports.by_month.map((row, index) => {
        const line = el("li", month(row.period));
        for (const [trade, fact] of [["进口", row], ["出口", world.exports.by_month[index]]]) {
          line.append(el("span", ` · ${trade}${fact.status === "verified" ? "已核验" : "　" + fact.reason}`));
          if (fact.file_id) line.append(fileButton(fact.file_id, trade + "来源", "全球合计来源 Parquet"));
        }
        return line;
      }));
      get("ce-results").classList.add("ce-results-flow");
      get("ce-chart-title").textContent = "双向桑基图";
      get("ce-sankey-options").hidden = false;
      get("ce-jump-table").hidden = false;
      get("ce-jump-table").textContent = "跳到伙伴差额";
      get("ce-download-png").disabled = !downloadable();
      get("ce-breadcrumb").replaceChildren();
      get("ce-destination-members").hidden = true;
      const tail = plot.find(row => row.key === "other");
      const note = ["两侧线宽使用同一金额比例尺。差额为出口额减进口额。"];
      if (world.balance_usd == null) note.push("所选区间的两侧全球合计仍待核验。");
      if (tail) note.push(`末尾 ${tail.member_count} 个伙伴合并，逐项明细见下方。`);
      else if (query.tail === "5") note.push("符合两侧 5% 合并条件的小额伙伴不足两项。");
      get("ce-chart-note").textContent = note.join(" ");
      const key = mix.items.find(row => String(row.key) === query.pick)?.key;
      balance.draw(mix, Number(query.precision), key, pickPartner);
    }

    function pickPartner(key) {
      const pick = key == null ? "" : String(key);
      const pending = pick === query.pick ? null : go({...stable(), pick, drill:""});
      if (!pick) return;
      // The controller shows the loading panel once its shared comparison is available.
      const panel = get("ce-partner-detail");
      if (!panel.hidden) panel.scrollIntoView({block:"start"});
      else Promise.resolve(pending).then(() => {
        if (query.pick === pick && !panel.hidden) panel.scrollIntoView({block:"start"});
      });
    }
    function loadPartner(force) {
      if (!comparing() || !query.pick || !mix?.period || !mix.classification_code) return partner.hide();
      return partner.load({period:mix.period, classification_code:mix.classification_code, months:mix.months,
        cmd_code:mix.cmd_code, destination_grouping:mix.destination_grouping, partner:query.pick,
        product_prefix:query.drill}, rowFor(query.pick).name, Number(query.precision), force);
    }

    function drawResults() {
      get("ce-results").hidden = false;
      get("ce-balance").hidden = !comparing();
      get("ce-ranked").hidden = comparing();
      get("ce-jump-matrix").hidden = !comparing();
      if (comparing()) return drawBalance();
      const byProduct = mix.group_by === "product";
      const coverage = mix.coverage;
      const full = coverage.status === "verified";
      const names = flowNames[mix.flow_code];
      const trade = names.trade;
      get("ce-results").hidden = false;
      const title = byProduct ? trade + "商品占比" : names.sankey;
      get("ce-results").classList.toggle("ce-results-flow", !byProduct);
      get("ce-chart-title").textContent = title;
      get("ce-sankey-options").hidden = byProduct;
      get("ce-download-png").disabled = byProduct || !mix.flow?.bands.length;
      get("ce-jump-table").hidden = byProduct || (mix.flow?.bands.length ?? 0) <= 16;
      get("ce-jump-table").textContent = "跳到排名表";
      get("ce-table-title").textContent = byProduct ? "商品排名" : names.partner + "排名";
      const summary = [periodLabel(mix), mix.classification_code, "中国申报 · 美元"];
      if (mix.months > 1) {
        summary.push(`核验 ${coverage.months_verified}/${coverage.months_requested} 月`);
        if (coverage.months_world_verified !== coverage.months_verified) {
          summary.push(`全球合计已核验 ${coverage.months_world_verified} 月`);
        }
      }
      if (mix.national_value_usd != null) summary.push("全国" + trade + " " + fmt(mix.national_value_usd) + " 美元");
      if (mix.scope_code !== "TOTAL") summary.push([mix.scope_code, mix.scope_name].filter(Boolean).join(" · "));
      if (!full) {
        if (coverage.catalog_rows != null) summary.push(`台账 ${fmt(coverage.ledger_rows)} / ${fmt(coverage.catalog_rows)} 行`);
        summary.push(coverage.reason || "所选月份未核验");
      }
      get("ce-summary").textContent = summary.filter(Boolean).join(" · ");
      get("ce-month-coverage").hidden = mix.months <= 1 || !coverage.by_month.length;
      get("ce-month-coverage-rows").replaceChildren(...coverage.by_month.map(item => {
        let detail = item.reason;
        if (item.status === "verified") {
          detail = item.has_world_total ? "已核验" : "台账已核验，缺全球合计";
          if (!item.totals_consistent) detail += " · 分项金额待核对";
        }
        return el("li", month(item.period) + " · " + detail);
      }));
      const crumbs = get("ce-breadcrumb");
      crumbs.replaceChildren();
      if (query.parent && byProduct) {
        crumbs.append(button("全部商品", () => go({...stable(), depth:"2", parent:"", pick:"", page:1})));
        if (query.parent.length === 4) {
          const chapter = query.parent.slice(0,2);
          crumbs.append(button(chapter, () => go({...stable(), depth:"4", parent:chapter, pick:"", page:1})));
        }
        crumbs.append(el("span", query.parent));
      }
      const scopeShares = !byProduct && mix.scope_code !== "TOTAL";
      const headings = [...(byProduct ? ["HS 编码","商品"] : [names.partner]),
        full ? `${trade}额（美元）` : "已观测金额（美元）",
        ...(mix.months > 1 ? ["有金额月份"] : []),
        scopeShares ? "占该商品" + trade : "占全国" + trade, ...(byProduct ? ["操作"] : [])];
      get("ce-headings").replaceChildren(...headings.map(label => {
        const th = el("th", label);
        th.scope = "col";
        return th;
      }));
      const body = get("ce-rows");
      body.replaceChildren();
      for (const item of mix.items) {
        const tr = el("tr");
        const name = el("td", null, byProduct ? "ce-product-name" : null);
        name.append(button(!byProduct && typeof item.key === "number" ? `${item.name} (${item.key})` : item.name,
          () => select(item.key)));
        if (byProduct) tr.append(el("td", item.key, "mono"));
        tr.append(name, el("td", fmt(item.observed_value_usd)));
        if (mix.months > 1) tr.append(el("td", `${item.observed_months}/${mix.months}`));
        tr.append(el("td", percent(scopeShares ? item.scope_share_pct : item.share_pct)));
        if (byProduct) {
          const controls = el("td");
          if (item.key.length < 6) controls.append(button("展开下级", () => go({...stable(), depth:String(item.key.length + 2),
            parent:item.key, pick:item.key, page:1})));
          tr.append(controls);
        }
        if (String(item.key) === query.pick) tr.className = "ce-selected";
        body.append(tr);
      }
      if (!mix.items.length) {
        const row = el("tr");
        const td = el("td", `当前范围暂无可读的${trade}记录。`, "empty-state");
        td.colSpan = headings.length;
        row.append(td);
        body.append(row);
      }
      const pages = Math.max(1, Math.ceil(mix.total / mix.page_size));
      get("ce-pages").textContent = `${fmt(mix.total)} 项 · 第 ${query.page} / ${pages} 页`;
      get("ce-prev").disabled = query.page <= 1;
      get("ce-next").disabled = query.page >= pages;
      const graph = get("ce-chart");
      const note = get("ce-chart-note");
      const denominator = mix.scope_code === "TOTAL" ? `所选月份中国申报的全球${trade}总额`
        : `所选月份 HS ${mix.scope_code} 申报的全球${trade}额`;
      if (!byProduct && mix.flow?.bands.length) {
        flow(graph, mix.flow, select, query.pick, Number(query.precision), mix.flow_code);
        const facts = [mix.flow.mode === "world" ? `线宽表示${trade}额。比例以${denominator}为分母。` : flowNotes[mix.flow.reason]];
        if (mix.months > 1 && mix.flow.reason === "coverage_unverified") {
          facts[0] = "有月份尚未采齐或核验。线宽按已观测金额绘制。";
        }
        const grouped = {bloc:"欧盟、东盟", eu:"欧盟", asean:"东盟"}[query.geography];
        if (grouped) facts.push(`${grouped}按各月成员归属合并。`);
        if (query.geography === "continent") facts.push("按联合国 M49 大洲口径归类。");
        const tail = mix.flow.bands.find(band => band.key === "other");
        if (tail) {
          facts.push(`末尾 ${tail.member_count} 项累计占${mix.flow.mode === "world" ? "全球合计" : "已观测小计"}的 ${percent(100 * tail.value_usd / mix.flow.basis_value_usd)}，明细见排名表。`);
        } else if (query.tail === "5") {
          facts.push("符合 5% 合并条件的小额项不足两项，已逐项展示。");
        }
        if (mix.excluded_overlaps?.length) {
          const names = [...new Set(mix.excluded_overlaps.map(entry => `${entry.item.name} (${entry.item.key})`))];
          facts.push(`已剔除重叠关税区记录，包括 ${names.slice(0, 3).join("、")}。`);
        }
        if (query.precision === "0") facts.push("金额以整数亿美元显示。");
        note.textContent = facts.join(" ");
      } else if (byProduct && mix.chart?.length) {
        pie(graph, mix.chart, mix.scope_value_usd, select, query.pick, trade);
        note.textContent = `图中比例以${denominator}为分母。`;
      } else {
        const message = !byProduct ? `当前范围暂无金额大于零的${names.partner}记录。`
          : full ? "该范围缺少可核对的正值合计与分项。" : "所选月份核验通过后显示商品占比。";
        graph.replaceChildren(el("p", message, "help"));
        note.textContent = "";
      }
      drawMembers();
    }
    function drawTrend() {
      const rows = series.items;
      const measure = get("ce-trend-measure").value;
      const usable = rows.filter(row => Number.isFinite(row[measure])).length;
      get("ce-trend-status").textContent = `${usable} / ${rows.length} 个月有${measure === "share_pct" ? "有效占比" : "核验金额"}` +
        (usable < rows.length ? " · 缺报或未核验月份留空" : "");
      line(get("ce-trend-chart"), rows, measure, flowNames[series.flow_code].trade);
      const body = get("ce-trend-rows");
      body.replaceChildren();
      for (const row of rows) {
        const source = el("td");
        if (row.file_id) source.append(fileButton(row.file_id, "来源 Parquet", `文件 #${row.file_id}`));
        else source.textContent = row.coverage.reason || "未观察到该范围金额";
        const tr = el("tr");
        tr.append(el("td", month(row.period)),el("td",fmt(row.value_usd)),el("td",fmt(row.observed_value_usd)),
          el("td",percent(row.share_pct)),source);
        body.append(tr);
      }
    }
    async function trend(force = false) {
      cancel("ce-trend");
      const token = ++trendRevision;
      get("ce-detail").hidden = true;
      if (!mix || comparing() || !query.pick || !mix.period || !mix.classification_code) {
        periodCharts.setContext(null);
        return;
      }
      const byProduct = query.mode === "product";
      if (byProduct ? !product.test(query.pick) : !/^\d{1,4}$/.test(query.pick) || Number(query.pick) <= 0) {
        periodCharts.setContext(null);
        return;
      }
      currentSelection = {product:byProduct ? query.pick : query.code || "", partner:byProduct ? "" : query.pick};
      const row = rowFor(query.pick);
      get("ce-detail").hidden = false;
      const {trade, partner} = flowNames[mix.flow_code];
      get("ce-trend-title").textContent = `${row.name === query.pick ? row.name : query.pick + " · " + row.name} · 月度${trade}趋势`;
      get("ce-trend-scope").textContent = byProduct ? `占比以中国申报的全球${trade}总额为分母`
        : `中国申报 · ${partner}占比以${currentSelection.product || "全部商品"}的全球${trade}额为分母`;
      get("ce-go-destinations").textContent = `看该商品${trade}${mix.flow_code === "M" ? "来源" : "去向"}`;
      get("ce-trend-measure").options[0].textContent = trade + "额";
      get("ce-trend-measure").options[1].textContent = trade + "占比";
      get("ce-product-actions").hidden = !byProduct;
      get("ce-trend-status").textContent = "正在读取已采月份…";
      get("ce-trend-chart").replaceChildren();
      get("ce-trend-rows").replaceChildren();
      series = null;
      const window = Number(get("ce-trend-months").value) || 12;
      periodCharts.setContext({period:mix.period, classification_code:mix.classification_code,
        cmd_code:currentSelection.product, partner_code:currentSelection.partner, flow_code:mix.flow_code}, window, force);
      try {
        const result = await request(url("/comtrade/china-exports/trend", {
          classification_code: mix.classification_code, period_from: firstMonth(mix.period, window), period_to: mix.period,
          cmd_code: currentSelection.product, partner_code: currentSelection.partner, flow_code:mix.flow_code,
        }), {scope:"ce-trend"});
        if (token !== trendRevision) return;
        series = result;
        drawTrend();
      } catch (error) {
        if (token === trendRevision && error.name !== "AbortError") get("ce-trend-status").textContent = error.message;
      }
    }
    async function load(params, force) {
      query = fromUrl(params);
      controls(query);
      get("ce-error").hidden = true;
      get("ce-download-status").textContent = "";
      const token = ++revision;
      ++trendRevision;
      cancel("ce-trend");
      const products = !comparing() && query.mode === "product";
      const shared = {period:query.period, classification_code:query.edition, months:query.months,
        cmd_code:products ? "" : query.code, destination_grouping:products ? "" : query.geography,
        tail_pct:products ? "" : query.tail};
      const address = comparing() ? url("/comtrade/china-exports/balance", shared)
        : url("/comtrade/china-exports/mix", {...shared, group_by:query.mode, page:query.page,
          flow_code:query.direction, hs_level:products ? query.depth : "", parent_code:products ? query.parent : ""});
      if (force || mixUrl !== address || !mix) {
        matrix.setContext(null);
        structure.setContext(null);
        periodCharts.setContext(null);
        get("ce-structure-jump").hidden = true;
        partner.hide();
        mix = null;
        get("ce-results").hidden = get("ce-detail").hidden = true;
        get("ce-summary").textContent = "读取本地已采数据…";
        try {
          const result = await request(address, {scope:"ce-mix"});
          if (token !== revision) return;
          mix = result;
          mixUrl = address;
        } catch (error) {
          if (token !== revision || error.name === "AbortError") return;
          get("ce-summary").textContent = "贸易数据暂不可用";
          get("ce-error").textContent = error.message;
          get("ce-error").hidden = false;
          return;
        }
      }
      drawResults();
      matrix.setContext(comparing() && mix.period && mix.classification_code ?
        {period:mix.period, classification_code:mix.classification_code, months:mix.months,
          cmd_code:mix.cmd_code, destination_grouping:mix.destination_grouping} : null, force);
      const hasStructure = Boolean(mix.period && mix.classification_code);
      get("ce-structure-jump").hidden = !hasStructure;
      structure.setContext(hasStructure ? {period:mix.period, classification_code:mix.classification_code,
        scope_code:products ? query.parent : mix.cmd_code, hs_level:products ? mix.hs_level : null} : null,
        query.direction === "M" ? "M" : "X", force);
      loadPartner(force);
      return trend(force);
    }
    function leave() {
      matrix.setContext(null);
      structure.setContext(null);
      periodCharts.setContext(null);
      partner.hide();
      ++revision;
      ++trendRevision;
      cancel("ce-mix");
      cancel("ce-trend");
    }

    get("ce-products").addEventListener("click", () => {
      if (query.mode !== "product") return go({...stable(), mode:"product", code:"", pick:"", page:1});
    });
    get("ce-destinations").addEventListener("click", () => {
      if (query.mode !== "destination") return go({...stable(), mode:"destination", parent:"", pick:"", page:1});
    });
    get("ce-filters").addEventListener("submit", event => {
      event.preventDefault();
      const depth = get("ce-level").value;
      return go({...query, period:get("ce-period").value.replace("-", ""), edition:get("ce-edition").value, depth,
        parent:depth === query.depth ? query.parent : "", code:get("ce-code").value.trim(), page:1, pick:""});
    });
    get("ce-structure-jump").addEventListener("click", () => {
      const panel = get("ce-structure-panel");
      panel.open = true;
      panel.scrollIntoView({block:"start"});
    });
    get("ce-latest").addEventListener("click", () => {
      if (!query.period && query.page === 1) return load(new URLSearchParams(location.search), true);
      return go({...query, period:"", page:1, pick:""});
    });
    for (const [id, delta] of [["ce-prev", -1], ["ce-next", 1]]) {
      get(id).addEventListener("click", async () => {
        await go({...query, page:query.page + delta});
        get("ce-ranked").focus();
      });
    }
    get("ce-trend-months").addEventListener("change", () => trend());
    get("ce-trend-measure").addEventListener("change", () => { if (series) drawTrend(); });
    get("ce-destination-grouping").addEventListener("change", event => go({...query, geography:event.target.value,
      page:1, pick:""}));
    get("ce-flow-tail").addEventListener("change", event => go({...query, tail:event.target.value}));
    get("ce-direction").addEventListener("change", event => go({...query, direction:event.target.value, page:1, pick:""}));
    get("ce-month-count").addEventListener("change", event => go({...query, months:event.target.value, page:1}));
    get("ce-jump-matrix").addEventListener("click", () => {
      const panel = get("ce-matrix-panel");
      panel.open = true;
      panel.scrollIntoView({block:"start"});
    });
    get("ce-jump-table").addEventListener("click", () => get(comparing() ? "ce-balance" : "ce-ranked").focus());
    get("ce-amount-precision").addEventListener("change", event => go({...query, precision:event.target.value}));
    get("ce-download-png").addEventListener("click", async () => {
      if (!downloadable()) return;
      const toggle = get("ce-download-png");
      const status = get("ce-download-status");
      toggle.disabled = true;
      status.textContent = "正在生成 PNG…";
      try {
        const note = get("ce-chart-note").textContent;
        if (comparing()) await balance.download(mix, Number(query.precision), note);
        else await saveFlowPng(mix, Number(query.precision), note);
        status.textContent = "PNG 已生成";
      } catch (error) {
        status.textContent = error.message || "PNG 导出失败";
      } finally {
        toggle.disabled = !downloadable();
      }
    });
    get("ce-go-destinations").addEventListener("click", () => go({...stable(), mode:"destination", parent:"",
      code:currentSelection.product, pick:"", page:1}));
    get("ce-go-markets").addEventListener("click", () => open({trade_view:"analysis", hs_code:currentSelection.product,
      hs_version:mix.classification_code}));
    return {load, leave};
  }
  window.TradeViewChinaExports = {create};
})();
