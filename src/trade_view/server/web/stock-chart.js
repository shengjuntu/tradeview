(() => {
  "use strict";

  const SVG = "http://www.w3.org/2000/svg";
  const sourceLabels = {canonical: "采集库", legacy: "历史文件"};
  const adjustments = {
    none: "不复权", unadjusted: "不复权", qfq: "前复权", hfq: "后复权",
    mixed: "复权方式混合", unknown: "复权方式未知",
  };
  const volumeUnits = {shares: "股", share: "股", lots: "手", lot: "手", hands: "手"};
  const formatNumber = new Intl.NumberFormat("zh-CN", {maximumFractionDigits: 4});
  const formatPrice = new Intl.NumberFormat("zh-CN", {minimumFractionDigits: 2, maximumFractionDigits: 4});

  function displayNumber(value, price = false) {
    return Number.isFinite(value) ? (price ? formatPrice : formatNumber).format(value) : "—";
  }
  function displayDate(value) {
    return String(value).replace(/^(\d{4})(\d{2})(\d{2})$/, "$1-$2-$3");
  }
  function unitLabel(unit) {
    if (unit === "mixed") return "单位混合";
    return !unit || unit === "unknown" ? "单位未知" : volumeUnits[unit] || unit;
  }
  function stockName(stock) {
    const name = stock.name;
    return name && name !== stock.ts_code && name !== stock.ts_code.split(".")[0] ? name : "";
  }
  function compactVolume(value) {
    if (value >= 1e8) return displayNumber(Number((value / 1e8).toFixed(1))) + "亿";
    if (value >= 1e4) return displayNumber(Number((value / 1e4).toFixed(1))) + "万";
    return displayNumber(value);
  }
  function svg(tag, attrs, label) {
    const element = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attrs)) element.setAttribute(key, value);
    if (label !== undefined) element.textContent = label;
    return element;
  }
  function element(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined) el.textContent = text;
    return el;
  }
  function button(label, className) {
    const el = element("button", className, label);
    el.type = "button";
    return el;
  }

  function buildQuoteTable(request, openChart) {
    const panel = element("div", "stock-quotes");
    const head = element("div", "stock-chart-head");
    const title = element("h2", "", "每日行情");
    const history = button("按股票查 K 线", "button secondary small");
    head.append(title, history);
    const filters = element("div", "stock-quote-filters");
    const dates = element("select");
    dates.setAttribute("aria-label", "行情交易日");
    const chooseDate = element("input");
    chooseDate.type = "date";
    chooseDate.hidden = true;
    chooseDate.setAttribute("aria-label", "选择其他交易日");
    const text = element("input");
    text.type = "search";
    text.placeholder = "筛选股票代码或名称";
    text.setAttribute("aria-label", "筛选行情列表");
    filters.append(dates, chooseDate, text);
    const status = element("p", "stock-quote-status");
    status.setAttribute("role", "status");
    const warning = element("div", "stock-chart-note");
    const retry = button("重新读取", "button secondary small");
    const scroll = element("div", "table-scroll stock-quote-scroll");
    const table = element("table");
    table.setAttribute("aria-label", "已入库股票日行情");
    const thead = element("thead"), tr = element("tr"), body = element("tbody");
    const headers = ["股票", "开盘", "最高", "最低", "收盘", "涨跌幅", "成交量（股）", "成交额（元）"];
    for (const label of headers) {
      const th = element("th", "", label);
      th.scope = "col";
      tr.append(th);
    }
    thead.append(tr);
    table.append(thead, body);
    scroll.append(table);
    const nav = element("div", "stock-quote-nav");
    const prev = button("上一页", "button secondary small"), next = button("下一页", "button secondary small");
    const pageText = element("span");
    nav.append(prev, pageText, next);
    panel.append(head, filters, status, warning, retry, scroll, nav);
    const limit = 30;
    let day = "", offset = 0, seq = 0, timer, visible = false, choices = [];

    let realtime = false, interval = 5000, opted = false, paused = false;
    function setRealtime(rt) {
      const enabled = !!rt.enabled;
      interval = (rt.interval_seconds || 5) * 1000;
      const changed = enabled !== realtime;
      realtime = enabled;
      if (!opted && rt.fresh && realtime && day === "" && !offset && !text.value.trim()) {
        day = "rt"; offset = 0; renderDates(); load();
      } else if (changed) {
        if (!realtime && day === "rt") { day = ""; load(); }
        renderDates();
      }
    }
    function renderDates() {
      const option = (value, label) => {
        const el = element("option", "", label);
        el.value = value;
        return el;
      };
      const recent = [...new Set([...(day && day !== "rt" ? [day] : []), ...choices])].sort().reverse();
      dates.replaceChildren(...(realtime ? [option("rt","盘中快照 · RT")] : []), option("", "最近入库交易日"), ...recent.map(d => option(d, displayDate(d))), option("custom", "选择其他日期…"));
      dates.value = day;
      chooseDate.hidden = true;
    }
    function reset(message) {
      status.textContent = message;
      retry.hidden = warning.hidden = scroll.hidden = nav.hidden = true;
      body.replaceChildren();
    }
    async function load() {
      clearTimeout(timer);
      if (!visible || paused) return;
      const live = day === "rt";
      const requestId = ++seq;
      if (!live || !body.children.length) reset(live ? "正在读取盘中快照…" : "正在读取本地行情…");
      try {
        const params = new URLSearchParams({q: text.value.trim(), offset: String(offset), limit: String(limit)});
        if (day && !live) params.set("trade_date", day);
        const data = await request((live ? "/stocks/realtime?" : "/stocks/quotes?") + params, {scope: "stock-quotes"});
        if (requestId !== seq) return;
        retry.hidden = true;
        title.textContent = live ? "盘中行情" : "每日行情";
        tr.children[4].textContent = live ? "最新价" : "收盘";
        table.setAttribute("aria-label", live ? "盘中实时快照" : "已入库股票日行情");
        if (!live) choices = data.dates || [];
        if (live && !data.realtime?.fresh) {
          if (!opted) {
            day = ""; offset = 0; renderDates();
            return load();
          }
          const message = data.realtime?.message || "等待获取行情";
          reset(message + "。可切换到最近入库交易日查看收盘数据。");
          return;
        }
        warning.textContent = (data.warnings || []).join(" ");
        warning.hidden = !warning.textContent;
        if (!live) renderDates();
        const total = Number(data.total) || 0;
        if (offset && offset >= total) {
          offset = total ? Math.floor((total - 1) / limit) * limit : 0;
          return load();
        }
        const prefix = live ? "服务器采样 " + data.realtime.snapshot_at.slice(11,19) +
          "（北京时间） · 未收盘 · " : data.trade_date ? (day ? "" : "最近入库 ") + displayDate(data.trade_date) + " · " : "";
        if (!total) {
          reset("");
          status.textContent = prefix + (text.value.trim() ? "没有匹配的股票。" : (day ? "这一天没有已入库的行情。" : "采集库暂无日行情。完成同步后，股票会显示在这里。"));
          return;
        }
        status.textContent = prefix + (text.value.trim() ? "匹配 " : live ? "快照 " : "已入库 ") + displayNumber(total) + " 只股票";
        tr.children[6].textContent = "成交量（" + unitLabel(data.volume_unit) + "）";
        const rows = [];
        for (const quote of data.items) {
          const row = element("tr");
          const identity = element("td");
          const name = stockName(quote);
          const link = button(name || quote.ts_code, "stock-quote-symbol");
          link.setAttribute("aria-label", "查看 " + (name ? name + " " : "") + quote.ts_code + " 的 K 线");
          identity.append(link);
          if (name) identity.append(element("small", "", quote.ts_code));
          row.append(identity);
          for (const field of ["open", "high", "low", "close"]) row.append(element("td", "", displayNumber(quote[field], true)));
          const pct = quote.pct_chg;
          const change = Number.isFinite(pct) ? displayNumber(pct) + "%" : "—";
          row.append(element("td", pct > 0 ? "stock-quote-rise" : pct < 0 ? "stock-quote-fall" : "", change));
          row.append(element("td", "", displayNumber(quote.volume)), element("td", "", displayNumber(quote.amount)));
          row.addEventListener("click", () => openChart(quote));
          if (live && quote.trade_time) row.title = "源交易时间 " + quote.trade_time;
          rows.push(row);
        }
        body.replaceChildren(...rows);
        scroll.hidden = false;
        const pages = Math.ceil(total / limit);
        nav.hidden = pages <= 1;
        prev.disabled = offset === 0;
        next.disabled = offset + limit >= total;
        pageText.textContent = "第 " + (Math.floor(offset / limit) + 1) + " / " + pages + " 页";
      } catch (err) {
        if (requestId !== seq) return;
        if (live) reset("");
        status.textContent = "行情列表读取失败。" + (err.message || "请稍后重试。");
        retry.hidden = false;
      } finally {
        if (requestId === seq && visible && !paused && live) timer = setTimeout(load, interval);
      }
    }
    function filter(delay) {
      offset = 0;
      seq++;
      clearTimeout(timer);
      reset("正在读取本地行情…");
      timer = setTimeout(load, delay);
    }
    text.addEventListener("input", e => { if (!e.isComposing) filter(180); });
    text.addEventListener("compositionend", () => filter(0));
    text.addEventListener("keydown", e => { if (e.key === "Enter" && !e.isComposing) filter(0); });
    dates.addEventListener("change", () => {
      opted = true;
      if (dates.value === "custom") { ++seq; clearTimeout(timer); }
      chooseDate.hidden = dates.value !== "custom";
      if (!chooseDate.hidden) {
        chooseDate.value = day && day !== "rt" ? displayDate(day) : "";
        chooseDate.focus();
        return;
      }
      day = dates.value; filter(0);
    });
    chooseDate.addEventListener("change", () => {
      if (!chooseDate.value) return;
      day = chooseDate.value.replace(/-/g, "");
      filter(0);
    });
    prev.addEventListener("click", () => { offset = Math.max(offset - limit, 0); load(); });
    next.addEventListener("click", () => { offset += limit; load(); });
    retry.addEventListener("click", load);
    history.addEventListener("click", () => openChart(null));
    renderDates();
    function show() { visible = true; panel.hidden = false; return load(); }
    function hide() { visible = false; panel.hidden = true; seq++; clearTimeout(timer); }
    function pause() { paused = true; seq++; clearTimeout(timer); }
    function resume() { paused = false; }
    return {panel, show, hide, load, history, setRealtime, pause, resume};
  }

  function mount(container, request) {
    const head = element("div", "stock-chart-head");
    const heading = element("h2", "", "个股日 K 线");
    const picker = element("div", "stock-chart-picker");
    const input = element("input");
    input.type = "search";
    input.placeholder = "输入股票代码或名称";
    input.autocomplete = "off";
    input.setAttribute("aria-label", "搜索已入库股票");
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    const popup = element("div", "stock-chart-popup");
    const searchStatus = element("div", "stock-chart-search-status");
    searchStatus.setAttribute("role", "status");
    const matches = element("div", "stock-chart-options");
    matches.id = container.id + "-symbols";
    matches.setAttribute("role", "listbox");
    matches.setAttribute("aria-label", "匹配的股票");
    input.setAttribute("aria-controls", matches.id);
    popup.hidden = true;
    popup.append(searchStatus, matches);
    picker.append(input, popup);
    const back = button("← 返回行情列表", "stock-chart-back");
    const chartTitle = element("div", "stock-chart-titles");
    chartTitle.append(back, heading);
    head.append(chartTitle, picker);

    const toolbar = element("div", "stock-chart-toolbar");
    const identity = element("div", "stock-chart-identity");
    const symbolName = element("strong");
    const metadata = element("span");
    identity.append(symbolName, metadata);
    const filters = element("div", "stock-chart-filters");
    const sourceSelect = element("select", "stock-chart-source");
    sourceSelect.setAttribute("aria-label", "日线数据来源");
    sourceSelect.hidden = true;
    const ranges = element("div", "stock-chart-ranges");
    ranges.setAttribute("role", "group");
    ranges.setAttribute("aria-label", "显示的最近日线根数");
    let limit = 60;
    for (const count of [20, 60, 120, 250]) {
      const control = button(count + " 日", "stock-chart-range");
      control.setAttribute("aria-label", "最近 " + count + " 根日线");
      control.setAttribute("aria-pressed", String(count === limit));
      control.addEventListener("click", () => {
        if (limit === count) return;
        limit = count;
        for (const item of ranges.children) item.setAttribute("aria-pressed", String(item === control));
        if (selected) loadBars();
      });
      ranges.append(control);
    }
    filters.append(sourceSelect, ranges);
    toolbar.append(identity, filters);

    const status = element("div", "stock-chart-status");
    status.setAttribute("role", "status");
    const retry = button("重新读取", "button secondary small");
    const feedback = element("div", "stock-chart-feedback");
    feedback.append(status, retry);
    const plot = element("div", "stock-chart-plot");
    plot.tabIndex = 0;
    plot.setAttribute("role", "slider");
    plot.setAttribute("aria-label", "逐日查看行情，左右方向键切换，Home 和 End 跳到首尾");
    const metrics = element("dl", "stock-chart-metrics");
    const values = {};
    const fields = {trade_date: "交易日", open: "开", high: "高", low: "低", close: "收", volume: "成交量"};
    for (const [field, label] of Object.entries(fields)) {
      const pair = element("div");
      values[field] = element("dd");
      pair.append(element("dt", "", label), values[field]);
      metrics.append(pair);
    }
    const foot = element("div", "stock-chart-foot");
    const span = element("span");
    const legend = element("span", "stock-chart-legend");
    legend.append(element("span", "stock-chart-up-key", "阳线"), element("span", "stock-chart-down-key", "阴线"), element("span", "stock-chart-flat-key", "开收相同"));
    foot.append(span, legend);
    const note = element("div", "stock-chart-note");
    const chartPanel = element("div", "stock-chart-detail");
    chartPanel.append(head, toolbar, feedback, metrics, plot, foot, note);
    chartPanel.hidden = true;
    const quotes = buildQuoteTable(request, openChart);
    container.replaceChildren(quotes.panel, chartPanel);

    let selected = null;
    let source = "auto";
    let sourceStock = null;
    let series = null;
    let selection = 0;
    let generation = 0;
    let searchGeneration = 0;
    let lookupTimer;
    let options = [];
    let active = -1;
    let cursor = null;
    let geometry = null;
    let lastWidth = 0;

    function closeSearch() {
      clearTimeout(lookupTimer);
      searchGeneration++;
      active = -1;
      popup.hidden = true;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
    }
    function choose(stock) {
      input.value = "";
      closeSearch();
      selected = stock;
      source = "auto";
      loadBars();
    }
    function activateOption(index) {
      if (!options.length) return;
      active = Math.max(0, Math.min(options.length - 1, index));
      Array.from(matches.children).forEach((row, i) => row.setAttribute("aria-selected", String(i === active)));
      const row = matches.children[active];
      input.setAttribute("aria-activedescendant", row.id);
      row.scrollIntoView({block: "nearest"});
    }
    function search(delay) {
      clearTimeout(lookupTimer);
      const seq = ++searchGeneration;
      active = -1;
      options = [];
      matches.replaceChildren();
      input.removeAttribute("aria-activedescendant");
      input.setAttribute("aria-expanded", "true");
      popup.hidden = false;
      searchStatus.textContent = "正在查找…";
      lookupTimer = setTimeout(async () => {
        try {
          const query = new URLSearchParams({q: input.value.trim(), limit: "20"});
          const result = await request("/stocks/symbols?" + query, {scope: "stock-chart-search"});
          if (seq !== searchGeneration) return;
          options = result.items || [];
          const messages = [...(result.warnings || [])];
          if (!options.length) messages.unshift("没有找到匹配的本地股票。");
          searchStatus.textContent = messages.join(" ");
          options.forEach((item, index) => {
            const row = element("div", "stock-chart-option");
            row.id = matches.id + "-" + index;
            row.setAttribute("role", "option");
            row.setAttribute("aria-selected", "false");
            const name = stockName(item);
            row.append(element("span", "", name || item.ts_code));
            if (name) row.append(element("small", "", item.ts_code));
            row.addEventListener("mousedown", e => e.preventDefault());
            row.addEventListener("click", () => choose(item));
            matches.append(row);
          });
        } catch (err) {
          if (seq === searchGeneration) searchStatus.textContent = err.message || "股票列表读取失败。";
        }
      }, delay);
    }
    input.addEventListener("focus", () => search(0));
    input.addEventListener("click", () => { if (popup.hidden) search(0); });
    input.addEventListener("input", e => { if (!e.isComposing) search(180); });
    input.addEventListener("compositionend", () => search(0));
    input.addEventListener("blur", closeSearch);
    input.addEventListener("keydown", e => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Escape") { closeSearch(); return; }
      if (e.key === "Enter" && options.length && !popup.hidden) {
        e.preventDefault();
        choose(options[Math.max(0, active)]);
      } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (popup.hidden) search(0);
        else activateOption(active + (e.key === "ArrowDown" ? 1 : -1));
      }
    });
    sourceSelect.addEventListener("change", () => { source = sourceSelect.value; loadBars(); });

    function startReading(message) {
      series = null;
      cursor = null;
      geometry = null;
      plot.replaceChildren();
      for (const el of [plot, metrics, foot, note, retry]) el.hidden = true;
      sourceSelect.hidden = !selected || sourceStock !== selected.ts_code || sourceSelect.children.length < 2;
      status.textContent = message;
      feedback.hidden = false;
      symbolName.textContent = selected ? (stockName(selected) || selected.ts_code) : "";
      metadata.textContent = selected && stockName(selected) ? selected.ts_code : "";
      toolbar.hidden = !selected;
    }
    function fail(err) {
      status.textContent = "行情读取失败。" + (err.message || "请稍后重试。");
      retry.hidden = false;
    }
    function updateSources(data) {
      sourceStock = selected.ts_code;
      const choices = data.available_sources || [];
      sourceSelect.replaceChildren(...choices.map(value => {
        const option = element("option", "", sourceLabels[value] || value);
        option.value = value;
        return option;
      }));
      sourceSelect.value = data.source || source;
      sourceSelect.hidden = choices.length < 2;
    }
    async function fetchBars(seq) {
      startReading("正在读取本地日线…");
      const params = new URLSearchParams({ts_code: selected.ts_code, limit: String(limit), source});
      const data = await request("/stocks/candles?" + params, {scope: "stock-chart-candles"});
      if (seq !== generation) return;
      series = data;
      updateSources(data);
      symbolName.textContent = stockName({name: data.name, ts_code: selected.ts_code}) || stockName(selected) || selected.ts_code;
      metadata.textContent = [
        symbolName.textContent === selected.ts_code ? "" : selected.ts_code,
        sourceLabels[data.source] || "", adjustments[data.adjustment] || data.adjustment || "复权方式未知",
      ].filter(Boolean).join(" · ");
      const warnings = Array.isArray(data.warnings) ? data.warnings.slice() : [];
      if (data.invalid_rows && !warnings.length) warnings.push("有 " + data.invalid_rows + " 条无效日线未绘制。");
      note.textContent = warnings.join(" ");
      note.hidden = !note.textContent;
      if (!data.items || !data.items.length) {
        status.textContent = "这个数据源暂时没有该股可绘制的日线。";
        return;
      }
      feedback.hidden = true;
      for (const el of [plot, metrics, foot]) el.hidden = false;
      selection = data.items.length - 1;
      span.textContent = displayDate(data.items[0].trade_date) + " 至 " + displayDate(data.items[selection].trade_date) + " · " + data.items.length + " 根日线";
      draw();
    }
    async function loadBars() {
      const seq = ++generation;
      try { await fetchBars(seq); }
      catch (err) { if (seq === generation) fail(err); }
    }
    function openChart(stock) {
      quotes.hide();
      chartPanel.hidden = false;
      selected = stock;
      source = "auto";
      if (stock) {
        loadBars();
        back.focus({preventScroll: true});
      } else {
        generation++;
        startReading("请选择要查看日 K 线的本地股票。");
        input.focus();
      }
    }
    back.addEventListener("click", () => {
      closeSearch();
      generation++;
      chartPanel.hidden = true;
      quotes.show();
      quotes.history.focus({preventScroll: true});
    });
    function refresh() {
      quotes.resume();
      if (chartPanel.hidden) return quotes.load();
      if (selected) return loadBars();
      if (!popup.hidden) search(0);
    }
    retry.addEventListener("click", refresh);

    function inspectBar(index) {
      if (!series || !series.items?.length) return;
      selection = Math.min(series.items.length - 1, Math.max(0, index));
      const bar = series.items[selection];
      const units = unitLabel(bar.volume_unit || series.volume_unit);
      values.trade_date.textContent = displayDate(bar.trade_date);
      for (const key of ["open", "high", "low", "close"]) values[key].textContent = displayNumber(bar[key], true);
      values.volume.textContent = Number.isFinite(bar.volume) ? displayNumber(bar.volume) + " " + units : "—";
      plot.setAttribute("aria-valuenow", selection + 1);
      plot.setAttribute("aria-valuetext", Object.keys(fields).map(k => fields[k] + values[k].textContent).join("，"));
      if (cursor && geometry) {
        const x = geometry.left + (selection + 0.5) * geometry.step;
        cursor.setAttribute("x1", x);
        cursor.setAttribute("x2", x);
      }
    }

    function draw() {
      const bars = series?.items;
      if (!bars?.length) return;
      const width = plot.clientWidth;
      if (!width) return;
      lastWidth = width;
      const left = 7, right = width < 450 ? 58 : 78;
      const plotWidth = Math.max(1, width - left - right);
      const step = plotWidth / bars.length;
      geometry = {left, step};
      const top = 12, bottom = 176, volTop = 204, volBottom = 244, height = 270;
      const low = Math.min(...bars.map(row => row.low));
      const high = Math.max(...bars.map(row => row.high));
      const pad = high === low ? Math.max(Math.abs(low) / 100, 0.01) : (high - low) * 0.055;
      const floor = low - pad, ceiling = high + pad;
      const priceY = price => top + (ceiling - price) / (ceiling - floor) * (bottom - top);
      const rightEdge = left + plotWidth;
      const volumeComparable = series.volume_unit !== "mixed";
      const volumes = volumeComparable ? bars.map(b => b.volume).filter(v => Number.isFinite(v) && v >= 0) : [];
      const volMax = volumes.length ? Math.max(...volumes) : null;
      const canvas = svg("svg", {viewBox: "0 0 " + width + " " + height, width: "100%", height, "aria-hidden": "true"});
      const grid = svg("g", {class: "stock-chart-axis"});
      canvas.append(grid);
      for (let i = 0; i < 4; i++) {
        const price = ceiling - (ceiling - floor) * i / 3;
        const y = priceY(price);
        grid.append(svg("line", {x1: left, x2: rightEdge, y1: y, y2: y}));
        grid.append(svg("text", {x: rightEdge + 6, y: y + 4}, displayNumber(price, true)));
      }
      const volTitle = volMax === null ? (volumeComparable ? "成交量暂无数据" : "成交量单位混合") : "成交量（" + unitLabel(series.volume_unit) + "）";
      grid.append(svg("text", {x: left, y: volTop - 6}, volTitle));
      grid.append(svg("line", {x1: left, x2: rightEdge, y1: volBottom, y2: volBottom}));
      if (volMax !== null) grid.append(svg("text", {x: rightEdge + 6, y: volTop + 9}, compactVolume(volMax)));
      const candles = svg("g", {class: "stock-chart-marks"});
      const bodyWidth = Math.min(17, step * 0.72);
      bars.forEach((row, index) => {
        const x = left + step * (index + 0.5);
        const openY = priceY(row.open), closeY = priceY(row.close);
        const change = row.close === row.open ? "flat" : (row.close > row.open ? "up" : "down");
        const marks = svg("g", {class: "stock-chart-" + change});
        marks.append(svg("line", {x1: x, x2: x, y1: priceY(row.high), y2: priceY(row.low), "stroke-width": Math.min(1, bodyWidth)}));
        marks.append(svg("rect", {x: x - bodyWidth / 2, y: Math.min(openY, closeY), width: bodyWidth, height: Math.max(1, Math.abs(closeY - openY))}));
        if (volMax > 0 && Number.isFinite(row.volume) && row.volume > 0) {
          const h = (volBottom - volTop) * row.volume / volMax;
          marks.append(svg("rect", {class: "stock-chart-volume", x: x - bodyWidth / 2, y: volBottom - h, width: bodyWidth, height: h}));
        }
        candles.append(marks);
      });
      canvas.append(candles);
      const ticks = [0];
      if (width >= 540 && bars.length > 2) ticks.push(Math.floor((bars.length - 1) / 2));
      if (bars.length > 1) ticks.push(bars.length - 1);
      ticks.forEach((idx, i) => {
        const x = i === 0 ? left : (i === ticks.length - 1 ? rightEdge : left + (idx + 0.5) * step);
        const anchor = i === 0 ? "start" : (i === ticks.length - 1 ? "end" : "middle");
        grid.append(svg("text", {x, y: height - 5, "text-anchor": anchor}, displayDate(bars[idx].trade_date)));
      });
      cursor = svg("line", {class: "stock-chart-crosshair", y1: top, y2: volBottom});
      canvas.append(cursor);
      plot.replaceChildren(canvas);
      plot.setAttribute("aria-valuemin", 1);
      plot.setAttribute("aria-valuemax", bars.length);
      inspectBar(selection);
    }
    function pointer(e) {
      if (!geometry || !series) return;
      const relativeX = e.clientX - plot.getBoundingClientRect().left;
      inspectBar(Math.floor((relativeX - geometry.left) / geometry.step));
    }
    plot.addEventListener("pointerdown", pointer);
    plot.addEventListener("pointermove", e => { if (e.pointerType === "mouse" || e.buttons) pointer(e); });
    plot.addEventListener("keydown", e => {
      if (!series?.items?.length) return;
      const moves = {ArrowLeft: selection - 1, ArrowRight: selection + 1, Home: 0, End: series.items.length - 1};
      if (Object.prototype.hasOwnProperty.call(moves, e.key)) { e.preventDefault(); inspectBar(moves[e.key]); }
    });
    function onResize() { if (plot.clientWidth && plot.clientWidth !== lastWidth) draw(); }
    if (typeof ResizeObserver !== "undefined") new ResizeObserver(onResize).observe(plot);
    else window.addEventListener("resize", onResize);
    quotes.show();
    return {refresh, setRealtime:quotes.setRealtime, pause:quotes.pause};
  }

  window.TradeViewStockChart = {mount};
})();
