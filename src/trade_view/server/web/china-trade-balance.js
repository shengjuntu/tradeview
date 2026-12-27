(() => {
  "use strict";

  const sides = [
    {key:"imports", trade:"进口", color:"#376e9c"},
    {key:"exports", trade:"出口", color:"#187b70"},
  ];
  const neutral = "#aebdc6";
  const special = key => key === "other" || key === "unallocated";

  function layout(data) {
    const maxTotal = Math.max(...sides.map(side => data.world[side.key].chart_value_usd));
    const scale = maxTotal > 0 ? 178 / maxTotal : 0;
    let height = 0;
    const rows = data.plot.map(row => {
      const slot = Math.max(52, 12 + scale * Math.max(row.imports_usd || 0, row.exports_usd || 0));
      const center = height + slot / 2;
      height += slot;
      return {row, center};
    });
    height = Math.max(142, height);
    const center = Math.min(height / 2, 210);
    const columns = sides.map(side => {
      const totalHeight = data.world[side.key].chart_value_usd * scale;
      let offset = center - totalHeight / 2;
      return {...side, nodes:rows.flatMap(({row, center:at}) => {
        const value = row[side.key + "_usd"];
        if (!(value > 0)) return [];
        const thickness = value * scale;
        const start = at - thickness / 2;
        const end = offset;
        offset += thickness;
        const path = `M10 ${start} C142 ${start} 177 ${end} 310 ${end} V${end+thickness} C177 ${end+thickness} 142 ${start+thickness} 10 ${start+thickness} Z`;
        return [{row, at, value, start, end, thickness, path, color:special(row.key) ? neutral : side.color}];
      })};
    });
    return {height, center, columns};
  }

  function create({get, el, button, shape, fmt, flowAmount, fileButton, savePng, periodLabel, groupingLabels}) {
    const amount = (value, decimals) => Number.isFinite(value) ? flowAmount(value, decimals) : "—";
    const balanceLabel = (row, decimals) => {
      const value = row.balance_usd;
      if (value == null) return "待核验";
      if (value === 0) return "平衡 · 0 亿美元";
      return (value > 0 ? "顺差 " : "逆差 ") + amount(Math.abs(value), decimals);
    };

    function selectionLine(row, decimals, pick) {
      const line = el("div", null, "ce-balance-selection");
      line.setAttribute("role", "status");
      const show = item => {
        line.replaceChildren();
        if (!item) {
          line.append(el("span", "点任一侧伙伴，查看两端金额与差额。"));
          return;
        }
        line.append(el("strong", item.name));
        for (const {key, trade} of sides) {
          const row = item[key];
          const value = row?.value_usd ?? row?.observed_value_usd;
          const label = trade + " " + amount(value, decimals) + (value != null && row.value_usd == null ? "（已观测）" : "");
          line.append(el("span", label));
          if (row?.file_id) line.append(fileButton(row.file_id, trade + "来源", "最近一条来源 Parquet"));
        }
        line.append(el("strong", balanceLabel(item, decimals), `ce-balance-${item.balance_status}`));
        if (item.balance_reason === "member_mismatch") line.append(el("span", "两侧已报成员范围不同"));
        line.append(button("清除选择", () => pick(null)));
      };
      show(row);
      return {line, show};
    }

    function drawTable(items, decimals, onPick) {
      const body = get("ce-balance-rows");
      const ranked = [...items].sort((a, b) =>
        Number(a.balance_usd == null) - Number(b.balance_usd == null) ||
        Math.abs(b.balance_usd ?? 0) - Math.abs(a.balance_usd ?? 0));
      const max = Math.max(0, ...ranked.map(row => Math.abs(row.balance_usd ?? 0)));
      const nodes = ranked.map(item => {
        const tr = el("tr");
        const label = el("th");
        label.scope = "row";
        label.append(button(item.name, () => onPick(item.key)));
        tr.append(label);
        for (const {key} of sides) {
          const verified = item[key]?.value_usd;
          const observed = item[key]?.observed_value_usd;
          const cell = el("td", fmt(verified ?? observed));
          if (verified == null && observed != null) cell.append(el("small", "已观测"));
          tr.append(cell);
        }
        const cell = el("td", null, `ce-balance-${item.balance_status}`);
        const axis = el("div", null, "ce-balance-axis");
        axis.setAttribute("aria-hidden", "true");
        if (item.balance_usd && max) {
          const bar = el("span", null, item.balance_usd < 0 ? "is-deficit" : "is-surplus");
          bar.style.width = (50 * Math.abs(item.balance_usd) / max) + "%";
          axis.append(bar);
        }
        if (item.balance_usd != null) cell.title = fmt(item.balance_usd) + " 美元";
        cell.append(el("strong", balanceLabel(item, decimals)), axis);
        tr.append(cell);
        return tr;
      });
      body.replaceChildren(...nodes);
      get("ce-balance-empty").hidden = items.length > 0;
      return new Map(ranked.map((row, i) => [row.key, nodes[i]]));
    }

    function summaryAmount(side) {
      if (side.mode === "world") return [side.value_usd, "全球合计"];
      if (side.mode === "observed") return [side.chart_value_usd, "已列伙伴小计"];
      if (side.observed_value_usd != null) return [side.observed_value_usd, "全球合计待核验"];
      return [null, "暂无金额"];
    }

    function draw(data, decimals, selected, onPick) {
      const graph = get("ce-chart");
      const byKey = new Map(data.items.map(item => [item.key, item]));
      let focused = null, hovered = null;
      const entries = [];
      const {height, center, columns} = layout(data);
      const stats = el("div", null, "ce-balance-summary");
      for (const [key, label] of [["imports","进口额"], ["balance","中国 · 贸易差额"], ["exports","出口额"]]) {
        const block = el("div", null, `ce-balance-tile ce-balance-tile-${key}`);
        block.append(el("small", label));
        if (key === "balance") {
          const value = el("strong", balanceLabel(data.world, decimals), `ce-balance-${data.world.balance_status}`);
          if (data.world.balance_usd != null) value.title = fmt(data.world.balance_usd) + " 美元";
          block.append(value);
        } else {
          const [value, basis] = summaryAmount(data.world[key]);
          block.append(el("strong", amount(value, decimals)), el("small", basis));
        }
        stats.append(block);
      }

      const selection = selectionLine(byKey.get(selected), decimals, choose);
      const tableRows = drawTable(data.items, decimals, choose);
      const figure = el("figure", null, "ce-balance-figure");
      figure.style.setProperty("--ce-balance-height", height + "px");
      const reporter = el("span", "中国", "ce-balance-reporter");
      reporter.style.top = center + "px";
      columns.forEach(({key, trade, color, nodes}, i) => {
        const labels = el("div", null, "ce-balance-labels");
        const ribbons = el("div", null, "ce-balance-ribbons");
        const svg = shape(ribbons, "svg", {viewBox:`0 0 320 ${height}`, preserveAspectRatio:"none", role:"group",
          "aria-label": i === 0 ? "进口：来源地流向中国" : "出口：中国流向目的地"});
        const curves = i === 0 ? svg : shape(svg, "g", {transform:"translate(320 0) scale(-1 1)"});
        for (const {row, at, value, thickness, start, end, path, color:fill} of nodes) {
          const dims = {fill, width:10, height:thickness};
          shape(curves, "rect", {...dims, x:0, y:start});
          shape(curves, "rect", {...dims, x:310, y:end});
          const ribbon = shape(curves, "path", {d:path, fill, class:"ce-flow-band", "data-key":row.key,
            "data-thickness":thickness});
          const item = byKey.get(row.key);
          const title = `${row.name} · ${trade} ${fmt(value)} 美元` + (item ? ` · ${balanceLabel(item, decimals)}` : "");
          shape(ribbon, "title", {}, title);
          const label = item ? button(null, () => choose(row.key), "ce-balance-label")
            : el("span", null, "ce-balance-label");
          label.style.top = at + "px";
          label.style.setProperty("--ce-flow-color", special(row.key) ? neutral : color);
          label.title = title;
          label.setAttribute("data-key", row.key);
          label.append(el("strong", row.name), el("small", amount(value, decimals)));
          labels.append(label);
          if (item) {
            ribbon.classList.add("ce-flow-link");
            ribbon.addEventListener("click", () => choose(row.key));
            label.addEventListener("focus", () => { focused = row.key; paint(); });
            label.addEventListener("blur", () => { focused = null; paint(); });
            for (const target of [ribbon, label]) {
              target.addEventListener("pointerenter", () => { hovered = row.key; paint(); });
              target.addEventListener("pointerleave", () => { hovered = null; paint(); });
            }
          }
          entries.push({key:row.key, ribbon, label});
        }
        figure.append(...(key === "imports" ? [labels, ribbons, reporter] : [ribbons, labels]));
      });

      function paint() {
        const active = focused ?? hovered ?? selected;
        for (const {key, ribbon, label} of entries) {
          ribbon.classList.toggle("ce-flow-emphasis", key === active);
          ribbon.classList.toggle("ce-flow-dim", active != null && key !== active);
          label.classList.toggle("ce-chart-selected", key === active);
        }
        for (const [key, row] of tableRows) row.classList.toggle("ce-selected", key === selected);
      }
      function choose(key) {
        selected = key;
        selection.show(byKey.get(key));
        paint();
        onPick(key);
      }

      graph.replaceChildren(stats, selection.line);
      if (data.plot.length) graph.append(figure);
      else graph.append(el("p", "当前范围尚无可绘制的进出口流向。", "help"));
      paint();
    }

    async function download(data, decimals, note) {
      const {height, center, columns} = layout(data);
      const width = 1480, top = 170, fullHeight = height + top + 58;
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
      function caption(value, x, y, size, maxWidth, color = "#203841", weight = 500, align = "left") {
        ctx.font = `${weight} ${size}px system-ui, "Microsoft YaHei", "Noto Sans CJK SC", sans-serif`;
        ctx.fillStyle = color;
        ctx.textAlign = align;
        ctx.fillText(value, x, y, maxWidth);
      }
      const scope = data.cmd_code ? "HS " + data.cmd_code : "全部商品";
      caption("中国进出口对照", 28, 34, 28, 1400);
      caption([periodLabel(data), data.classification_code, scope, groupingLabels[data.destination_grouping]]
        .filter(Boolean).join(" · "), 28, 70, 17, 1400);
      caption(balanceLabel(data.world, decimals), width / 2, 117, 23, 450, "#203841", 650, "center");
      caption("中国", width / 2, center + top, 22, 74, "#203841", 650, "center");
      columns.forEach(({key, trade, color, nodes}, i) => {
        const [total, basis] = summaryAmount(data.world[key]);
        caption(trade + " " + amount(total, decimals) + "（" + basis + "）",
          i ? width - 28 : 28, 117, 19, 440, color, 650, i ? "right" : "left");
        const edge = 266;
        ctx.save();
        ctx.translate(i ? width - edge : edge, top);
        ctx.scale(i ? -1.35 : 1.35, 1);
        for (const node of nodes) {
          ctx.fillStyle = node.color;
          ctx.globalAlpha = .73;
          ctx.fill(new Path2D(node.path));
          ctx.globalAlpha = 1;
          ctx.fillRect(0, node.start, 10, node.thickness);
          ctx.fillRect(310, node.end, 10, node.thickness);
        }
        ctx.restore();
        for (const {row, at, value} of nodes) {
          const x = i ? width - edge + 12 : edge - 12;
          const align = i ? "left" : "right";
          caption(row.name, x, top + at - 9, 16, 220, "#203841", 600, align);
          caption(amount(value, decimals), x, top + at + 10, 14, 220, "#526977", 500, align);
        }
      });
      caption(note, 28, top + height + 16, 15, width - 56);
      caption("UN Comtrade · 中国申报（156）", 28, top + height + 39, 15, width - 56);
      const period = data.period_from === data.period_to ? data.period : `${data.period_from}-${data.period_to}`;
      return savePng(canvas, `tradeview-china-balance-${period}-${data.cmd_code || "all"}-${data.destination_grouping}.png`);
    }

    return {draw, download};
  }

  window.TradeViewChinaBalance = {create};
})();
