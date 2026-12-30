/* Dependency-free browser contract test for the bundled local daily chart. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.attrs = {};
    this.handlers = {};
    this.value = "";
    this._text = "";
    this.hidden = false;
    this.clientWidth = 600;
  }
  setAttribute(key, value) { this.attrs[key] = String(value); }
  removeAttribute(key) { delete this.attrs[key]; }
  getAttribute(key) { return this.attrs[key]; }
  addEventListener(event, fn) { (this.handlers[event] ||= []).push(fn); }
  fire(event, props = {}) {
    for (const fn of this.handlers[event] || []) fn({preventDefault() {}, ...props});
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; this._text = ""; }
  set textContent(value) { this._text = value; this.children = []; }
  get textContent() { return this._text + this.children.map(el => el.textContent).join(""); }
  scrollIntoView() {}
  focus() { this.fire("focus"); }
  getBoundingClientRect() { return {left: 0}; }
  all() { return [this, ...this.children.flatMap(el => el.all())]; }
  byClass(name) { return this.all().find(el => el.className === name || el.attrs.class === name); }
}

const document = {createElement: tag => new Element(tag), createElementNS: (_, tag) => new Element(tag)};
const context = {window: {addEventListener() {}}, document, URLSearchParams, Intl, setTimeout, clearTimeout};
const code = fs.readFileSync(path.join(__dirname, "../src/trade_view/server/web/stock-chart.js"), "utf8");
vm.runInNewContext(code, context);
const wait = (ms = 0) => new Promise(resolve => setTimeout(resolve, ms));
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return {resolve, promise}; };
const first = {ts_code: "000001.SZ", name: "平安银行"};
const other = {ts_code: "600000.SH", name: "浦发银行"};
const bars = [
  {trade_date: "20261125", open: 9, high: 11, low: 8, close: 10, volume: 200},
  {trade_date: "20261126", open: 11, high: 12, low: 9, close: 10, volume: null},
  {trade_date: "20261127", open: 10, high: 10, low: 10, close: 10, volume: 0},
];
function data(stock, extra = {}) {
  return {...stock, source: "canonical", available_sources: ["canonical", "legacy"], adjustment: "none", volume_unit: "shares", items: bars, ...extra};
}

async function test() {
  const root = new Element("section");
  root.id = "chart";
  let fresh = true;
  let found = false, error = null, slow = null, staleSearch = null;
  const calls = [];
  const request = async url => {
    const {pathname, searchParams} = new URL(url, "http://fixture");
    calls.push({pathname, params: Object.fromEntries(searchParams)});
    if (error) throw new Error(error);
    if (pathname === "/stocks/realtime") {
      return {items:fresh ? [{...first, ...bars[0]}] : [],total:fresh ? 1 : 0,volume_unit:"shares",
        realtime:{fresh, snapshot_at:"2026-11-30T09:30:15+08:00", message:"休市"}};
    }
    if (pathname === "/stocks/quotes") {
      const requestedDay = searchParams.get("trade_date");
      const tradeDate = requestedDay || (found ? "20261127" : null);
      const q = searchParams.get("q");
      const items = found && requestedDay !== "20261124" && (!q || q === "平安") ?
        [{...first, ...bars[2], pct_chg: 2.5}, {...other, ...bars[0], pct_chg: null}].slice(0, q ? 1 : 2) : [];
      return {items, total: items.length ? (q ? 1 : 45) : 0, trade_date: tradeDate, dates: found ? ["20261127", "20261124"] : [], volume_unit: "shares"};
    }
    if (pathname === "/stocks/symbols") {
      if (searchParams.get("q") === "old") return staleSearch.promise;
      if (searchParams.get("q") === "浦发") return {items: [other]};
      return {items: found ? [first] : []};
    }
    assert.equal(pathname, "/stocks/candles");
    if (searchParams.get("limit") === "120" && slow) return slow.promise;
    const stock = searchParams.get("ts_code") === first.ts_code ? first : other;
    if (searchParams.get("source") === "legacy") {
      return data(stock, {source: "legacy", adjustment: "unknown", volume_unit: "mixed", items: [bars[0]]});
    }
    return data(stock);
  };
  const chart = context.window.TradeViewStockChart.mount(root, request);
  await wait();
  assert.match(root.textContent, /采集库暂无日行情/);
  assert.equal(calls.length, 1, "empty first visit makes only a quote-table query");

  found = true;
  await chart.refresh();
  assert.equal(calls.at(-1).pathname, "/stocks/quotes");
  assert.match(root.byClass("stock-quote-status").textContent, /2026-11-27.*45/);
  assert.match(root.byClass("table-scroll stock-quote-scroll").textContent, /0/);
  chart.setRealtime({enabled:true, fresh:true, interval_seconds:5});
  await wait();
  assert.equal(calls.at(-1).pathname, "/stocks/realtime");
  assert.match(root.byClass("stock-quote-status").textContent, /09:30:15.*未收盘/);
  fresh = false;
  await chart.refresh();
  assert.equal(calls.at(-1).pathname, "/stocks/quotes");
  assert.match(root.byClass("stock-quote-status").textContent, /最近入库/);
  const quoteNav = root.byClass("stock-quote-nav");
  quoteNav.children[2].fire("click");
  await wait();
  assert.equal(calls.at(-1).params.offset, "30");
  const filters = root.byClass("stock-quote-filters");
  const day = filters.children[0], keyword = filters.children[2];
  day.value = "20261124"; day.fire("change");
  await wait(5);
  assert.equal(calls.at(-1).params.trade_date, "20261124");
  assert.match(root.byClass("stock-quote-status").textContent, /这一天没有已入库/);
  day.value = ""; day.fire("change");
  await wait(5);
  keyword.value = "平安"; keyword.fire("keydown", {key: "Enter"});
  await wait(5);
  assert.equal(calls.at(-1).params.offset, "0");
  assert.equal(calls.at(-1).params.q, "平安");
  assert.match(root.byClass("stock-quote-status").textContent, /匹配 1/);
  assert.ok(calls.every(c => ["/stocks/quotes", "/stocks/realtime"].includes(c.pathname)), "no history or candle fetch before choosing a stock");
  const firstRow = root.byClass("table-scroll stock-quote-scroll").all().find(el => el.tag === "tbody").children[0];
  firstRow.fire("click");
  await wait();
  assert.equal(calls.at(-1).params.ts_code, "000001.SZ");
  assert.equal(calls.at(-1).params.limit, "60");
  const plot = root.byClass("stock-chart-plot");
  assert.equal(plot.hidden, false);
  assert.equal(plot.attrs["aria-valuenow"], "3");
  assert.match(plot.attrs["aria-valuetext"], /成交量0 股/);
  assert.equal(root.byClass("stock-chart-marks").children.length, 3);
  assert.equal(root.byClass("stock-chart-up").children.length, 3, "wick, body and volume");
  assert.equal(root.byClass("stock-chart-down").children.length, 2, "missing volume is omitted");
  plot.fire("keydown", {key: "ArrowLeft"});
  assert.match(plot.attrs["aria-valuetext"], /交易日2026-11-26/);
  assert.match(plot.attrs["aria-valuetext"], /成交量—/);
  plot.fire("pointerdown", {clientX: 0, pointerType: "touch"});
  assert.equal(plot.attrs["aria-valuenow"], "1");

  const rangeButtons = root.byClass("stock-chart-ranges").children;
  slow = deferred();
  rangeButtons[2].fire("click");
  assert.equal(plot.hidden, true, "hide previous bars while the range is loading");
  rangeButtons[3].fire("click");
  await wait();
  assert.equal(calls.at(-1).params.limit, "250");
  slow.resolve(data(other, {items: []}));
  await wait();
  assert.equal(plot.hidden, false, "late duplicate responses cannot clear the current chart");

  const input = root.byClass("stock-chart-picker").children[0];
  staleSearch = deferred();
  input.value = "old"; input.fire("focus");
  await wait(5);
  input.value = "浦发"; input.fire("compositionend");
  await wait(5);
  assert.match(root.byClass("stock-chart-options").textContent, /浦发/);
  staleSearch.resolve({items: [first]});
  await wait();
  assert.doesNotMatch(root.byClass("stock-chart-options").textContent, /平安/);
  input.fire("keydown", {key: "ArrowDown"});
  assert.ok(input.attrs["aria-activedescendant"]);
  input.fire("keydown", {key: "Enter"});
  await wait();
  assert.equal(calls.at(-1).params.ts_code, other.ts_code);
  assert.equal(input.attrs["aria-expanded"], "false");

  const source = root.byClass("stock-chart-source");
  assert.equal(source.hidden, false);
  source.value = "legacy"; source.fire("change");
  await wait();
  assert.equal(calls.at(-1).params.source, "legacy");
  assert.match(root.byClass("stock-chart-axis").textContent, /成交量单位混合/);
  assert.equal(root.byClass("stock-chart-marks").children[0].children.length, 2, "mixed units must not share a volume scale");
  assert.ok(root.byClass("stock-chart-up").children.every(mark => Object.values(mark.attrs).every(attr => !['NaN', 'Infinity'].includes(attr))));
  error = "HTTP 401：请检查 API key";
  await chart.refresh();
  assert.match(root.byClass("stock-chart-status").textContent, /401/);
  assert.equal(plot.hidden, true, "failed reads cannot leave unrelated bars on display");
  error = null;
  await chart.refresh();
  assert.equal(plot.hidden, false);
  root.byClass("stock-chart-back").fire("click");
  await wait();
  assert.equal(calls.at(-1).pathname, "/stocks/quotes");
  assert.equal(calls.at(-1).params.q, "平安", "return preserves the selected table scope");
  assert.equal(root.byClass("stock-chart-detail").hidden, true);
  console.log("Stock table/chart passed: quotes first, actual day, filter, pagination, row to stored stock picker, OHLCV, pointer/keyboard, units, source, races, failure and retry.");
}
test().catch(err => { console.error(err); process.exitCode = 1; });
