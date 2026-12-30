/* Executes the packaged console in a small, dependency-free DOM/API contract fixture.
 * This verifies handlers and rendered evidence; it does not claim pixel rendering.
 */
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
const html = fs.readFileSync(path.join(root, 'src/trade_view/server/web/index.html'), 'utf8');
const code = fs.readFileSync(path.join(root, 'src/trade_view/server/web/console.js'), 'utf8');
const ids = new Map();
const allElements = [];
function matches(el, selector) {
  if (selector === "a.hs-trade-query") return el.tagName === "A" && el.classList.contains("hs-trade-query");
  if (selector.startsWith('#')) return el.id === selector.slice(1);
  if (selector.startsWith('.')) return el.className.split(/\s+/).includes(selector.slice(1));
  const attr = selector.match(/^\[([^=\]]+)(?:=["']?([^\]"']+)["']?)?\]$/);
  if (attr) return el.attrs[attr[1]] !== undefined && (attr[2] === undefined || el.attrs[attr[1]] === attr[2]);
  return el.tagName.toLowerCase() === selector.toLowerCase();
}
class Element {
  constructor(tag) {
    this.tagName = tag.toUpperCase(); this.children = []; this.parentElement = null;
    this.attrs = {}; this.events = {}; this.dataset = {}; this.style = {}; this._text = ''; this._value = undefined;
    this.hidden = false; this.disabled = false; this.checked = false; this.open = false; this.className = '';
    this.classList = {
      add: (...names) => { this.className = [...new Set([...this.className.split(/\s+/).filter(Boolean), ...names])].join(' '); },
      remove: (...names) => { this.className = this.className.split(/\s+/).filter(x => !names.includes(x)).join(' '); },
      toggle: (name, force) => { const has = this.className.split(/\s+/).includes(name); const set = force === undefined ? !has : force; if (set) this.classList.add(name); else this.classList.remove(name); return set; },
      contains: name => this.className.split(/\s+/).includes(name),
    };
    allElements.push(this);
  }
  get id() { return this.attrs.id || ''; }
  set id(value) { this.setAttribute('id',value); }
  setAttribute(name,value) { this.attrs[name] = String(value); if(name === 'id') ids.set(String(value),this); if(name === 'class') this.className = String(value); if(name === 'value') this._value = String(value); if(name === 'checked')this.checked=true;if(name.startsWith('data-')) this.dataset[name.slice(5).replace(/-([a-z])/g,(_,x)=>x.toUpperCase())]=String(value); }
  getAttribute(name) { return this.attrs[name]; }
  removeAttribute(name) { delete this.attrs[name]; }
  append(...children) { for (const child of children) { if(child === undefined || child === null)continue; if (child instanceof Element) { child.parentElement=this; this.children.push(child); } else { const text=new Element('#text');text._text=String(child);this.children.push(text); } } }
  appendChild(child) { this.append(child);return child; }
  replaceChildren(...children) { this.children=[];this._text='';this.append(...children); }
  get textContent() { return this._text + this.children.map(x=>x.textContent).join(''); }
  set textContent(value) { this.children=[];this._text=String(value ?? ''); }
  get value() { if(this.tagName === 'SELECT') { const options=this.options; if(this._value!==undefined && options.some(x=>x.value===this._value))return this._value;return options[0]?.value ?? ''; }return this._value ?? ''; }
  set value(value) { this._value=String(value ?? ''); }
  get options() { return this.children.flatMap(c=>c.tagName==='OPTION'?[c]:c.options||[]); }
  addEventListener(name,fn) { (this.events[name] ||= []).push(fn); }
  async fire(name, extras = {}) {
    const event={defaultPrevented:false, preventDefault(){this.defaultPrevented=true;},target:this,currentTarget:this,...extras};
    for(const fn of this.events[name]||[]) await fn(event);
    await flush();
    return event;
  }
  closest(selector) { for(let e=this;e;e=e.parentElement) if(matches(e,selector)) return e; return null; }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  querySelectorAll(selector) { const out=[];function visit(el){for(const child of el.children){if(matches(child,selector))out.push(child);visit(child);}}visit(this);return out; }
  showModal(){this.open=true;}close(){this.open=false;}focus(){}scrollIntoView(){}remove(){if(this.parentElement)this.parentElement.children=this.parentElement.children.filter(x=>x!==this);}
}
const documentRoot=new Element('document');const stack=[documentRoot];
const voidTags=new Set(['input','meta','link','br','hr','img','source','area','base','col','embed','param','track','wbr']);
for(const token of html.match(/<!--[\s\S]*?-->|<![^>]+>|<[^>]+>|[^<]+/g)||[]) {
  if(token.startsWith('<!--')||token.startsWith('<!'))continue;
  if(token.startsWith('</')){const name=token.match(/^<\/\s*([^\s>]+)/)[1].toUpperCase();for(let i=stack.length-1;i>0;i--)if(stack[i].tagName===name){stack.length=i;break;}continue;}
  if(token.startsWith('<')) {const name=token.match(/^<\s*([^\s/>]+)/)?.[1];if(!name)continue;const el=new Element(name);for(const a of token.matchAll(/([\w:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s=>]+)))?/g)){if(a.index<name.length+1)continue;el.setAttribute(a[1],a[2]??a[3]??a[4]??'');}if(el.attrs.hidden!==undefined)el.hidden=true;if(el.attrs.disabled!==undefined)el.disabled=true;stack.at(-1).append(el);if(!voidTags.has(name)&&!token.endsWith('/>'))stack.push(el);continue;}
  stack.at(-1)._text += token.replace(/&amp;/g,'&').replace(/&lt;/g,'<').replace(/&gt;/g,'>');
}
const document={getElementById:id=>ids.get(id)||null,createElement:tag=>new Element(tag),querySelectorAll:selector=>allElements.filter(x=>matches(x,selector)),addEventListener(){},hidden:false,title:''};
const windowEvents={};
const window={addEventListener(name,fn){(windowEvents[name] ||= []).push(fn);}};
const location=new URL('http://localhost:8718/console');
const historyEntries = [location.href];
let historyIndex = 0;
window.history = {
  replaceState(_state,_title,href) { location.href = String(href); historyEntries[historyIndex] = location.href; },
  pushState(_state,_title,href) {
    historyEntries.splice(historyIndex+1);
    location.href = String(href);
    historyEntries.push(location.href);
    historyIndex++;
  },
  async go(step) {
    const oldHash = location.hash;
    historyIndex += step;
    location.href = historyEntries[historyIndex];
    for(const fn of windowEvents.popstate || []) await fn();
    if(oldHash !== location.hash) for(const fn of windowEvents.hashchange || []) await fn();
    await flush();
  },
};
const hsEvents = [];
window.TradeViewHS = {
  enter(){ hsEvents.push('enter'); }, refresh(){ hsEvents.push('refresh'); }, leave(){ hsEvents.push('leave'); },
};
const storage=new Map();const sessionStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,String(v)),removeItem:k=>storage.delete(k)};
const requests=[];let incompleteCoverage=false;let manyCoverage=false;
const stockOverview = {first_date:'20261102',latest_date:'20261106',stock_count:3,latest_stock_count:2,total_rows:5,
  recent_days:[{trade_date:'20261106',stock_count:2}],window:{target_trade_date:'20261109',initial_window_days:90},
  tushare_configured:true,latest_job:null,legacy_file_count:0};
let chartRefreshes=0;
window.TradeViewStockChart={mount(){chartRefreshes++;return {refresh(){chartRefreshes++;}};}};
let stockPollFailure=false;
const runningStock={job_id:'stock1',job_type:'stock_daily_sync',status:'running',progress_current:1,progress_total:2,current_item:'20261109'};
const partialStock={...runningStock,status:'partial',result:{downloaded_days:1,failed_days:1,skipped_days:0,
  stages:[{stage:'stock_basic',status:'success'},{stage:'calendar',status:'success'},{stage:'daily',status:'partial'}],
  days:[{trade_date:'20261109',status:'failed',rows:0,error:'fixture stock provider quota'}]}};

const catalog=[{name:'daily',label:'未复权日线',date_field:'trade_date',params:['trade_date','start_date','end_date','ts_code'],primary_key:['ts_code','trade_date'],max_rows:6000,fields:[{name:'vol',unit:'手'}]},{name:'stock_basic',label:'股票资料',date_field:null,params:['list_status','exchange','ts_code'],primary_key:['ts_code'],fields:[]},{name:'limit_list_ths',label:'同花顺池',date_field:'trade_date',params:['trade_date','start_date','end_date','ts_code','limit_type','market'],primary_key:['ts_code','trade_date','limit_type','market'],fields:[]}];
const coverage={dataset:'daily',requested:{start_date:'20261102',end_date:'20261106',ts_code:'000001.SZ'},observed:{rows:2,min_date:'20261102',max_date:'20261106'},summary:{verified:1,failed:1,empty:1,pending:0,unknown:1,closed:1,repair:0,total:5},calendar_complete:true,total:5,limit:200,offset:0,warnings:['本地起止日期不能证明中间完整'],items:[
 {date:'20261102',ts_code:'000001.SZ',status:'verified',rows:1,source:'network',last_success:'2026-11-02T08:00:00Z',params:{trade_date:'20261102',ts_code:'000001.SZ'}},
 {date:'20261103',ts_code:'000001.SZ',status:'failed',reason:'request_failed',error:'fixture limit failure',rows:0,params:{trade_date:'20261103',ts_code:'000001.SZ'}},
 {date:'20261104',ts_code:'000001.SZ',status:'empty',reason:'upstream_empty',rows:0,params:{trade_date:'20261104',ts_code:'000001.SZ'}},
 {date:'20261105',ts_code:'000001.SZ',status:'unknown',reason:'legacy_unverified',rows:0,params:{trade_date:'20261105',ts_code:'000001.SZ'}},
 {date:'20261106',status:'closed',reason:'calendar_closed',rows:0,params:{trade_date:'20261106'}}]};
const plan={dataset:'daily',summary:{planned:2,skipped_verified:1,repair:1,missing:0,failed:1,unknown:1},partitions:[{params:{trade_date:'20261103',ts_code:'000001.SZ'},reason:'failed'},{params:{trade_date:'20261105',ts_code:'000001.SZ'},reason:'unknown'}],dependencies:[],warnings:['仅确认成功范围可跳过']};
const inventory={data_dir:'D:\\science\\fin\\trade_view\\stock_data',scanned_at:'2026-11-10T08:00:00Z',datasets:[{name:'daily',label:'旧日线',kind:'parquet',files:2,rows:250,min_date:'20250102',max_date:'20261106',symbols_count:2,status:'unverified',importable:true,warnings:['缺少单位元信息']}],modules:[{name:'knowledge',status:'present',files:3,bytes:1024,unreadable_files:0},{name:'observe',status:'present',files:2,bytes:512,unreadable_files:0},{name:'research',status:'present',files:1,bytes:256,unreadable_files:1}],databases:[{path:'knowledge/knowledge.duckdb',status:'observed',format:'duckdb',tables:[{name:'knowledge_document',rows:7,date_field:'pub_time',min_date:'20260101',max_date:'20261106',status_counts:{failed:2}}]},{path:'observe/observe.duckdb',status:'observed',tables:[{name:'watch_item',rows:2,date_field:null}]},{path:'research/bad.duckdb',status:'failed',error:'fixture database unreadable',tables:[]}],warnings:['盘点不代表范围完整']};
const tradeSync={supported:true,collector_mode:'embedded',enabled:false,phase:'paused',has_started:false,
  api_key_configured:true,api_key_state:'saved',api_key_reveal_supported:true,covered_reporters:1,catalog_reporters:4,
  catalog_datasets:8,completed_datasets:2,completed_records:875,latest_period:'202611',earliest_period:'202410',
  api_calls_today:9,planned_limit:480,retry_waiting:1,retry_ready:0,failed_count:0};
let storedTradeKey='fixture-comtrade-original';
let releaseReveal; // Deferred response to exercise navigation between click and response.
let deferNextReveal=false;
const jobs=[{job_id:'fixture_job',job_type:'collection_incremental',status:'success',terminal:true,progress_current:1,progress_total:1,payload:{dataset:'daily'},result:{status:'success'}}];
async function fetch(url,options={}) {const parsed=new URL(url,'http://localhost:8718');const method=options.method||'GET';let body=options.body?JSON.parse(options.body):null;requests.push({path:parsed.pathname,search:parsed.search,method,body,headers:options.headers||{}});let data;
  if(parsed.pathname.endsWith('/stocks/overview'))data=stockOverview;
  else if(parsed.pathname.endsWith('/stocks/sync')){stockOverview.latest_job={...runningStock};data={job:{job_id:'stock1',status:'queued'}};}
  else if(parsed.pathname.endsWith('/jobs/stock1/items'))data={items:[{item_key:'calendar',detail:{stage:'calendar',status:'success',skipped:1}},
      {item_key:'daily',detail:{stage:'daily',status:'running'}}]};
  else if(parsed.pathname.endsWith('/jobs/stock1')){
    if(stockPollFailure){stockPollFailure=false;throw new Error('fixture temporary connection failure');}
    data=stockOverview.latest_job;
  }
  else if(parsed.pathname.endsWith('/stocks/sync/retry')){
    stockOverview.latest_job={job_type:'stock_daily_sync',job_id:'repair1',status:'success',payload:{stage:'daily',trade_date:'20261109'},
      result:{downloaded_days:1,skipped_days:0,failed_days:0,stages:[{stage:'daily',status:'success'}],days:[]}};
    stockOverview.retry_items=stockOverview.retry_items.filter(row=>row.trade_date!==body.trade_date);stockOverview.latest_date='20261109';stockOverview.total_rows=9;data={job:stockOverview.latest_job};
  }
  else if(parsed.pathname.endsWith('/collection/catalog'))data={items:catalog};
  else if(parsed.pathname.endsWith('/collection/status'))data={datasets:[{name:'daily',label:'未复权日线',rows:2,min_date:'20261102',max_date:'20261106',status:'partial',first_recorded_attempt:'2026-01-08T10:00:00Z',last_attempt:'2026-11-10T08:00:00Z',verified_partitions:5,failed_partitions:2,empty_partitions:1,unverified_partitions:3}],tushare_configured:true,storage:{canonical:'canonical.duckdb',manifests:'manifests.sqlite',raw:'raw'}};
  else if(parsed.pathname.endsWith('/system/health'))data={status:'ok',version:'5.1.1',jobs:{worker_alive:true,database_ok:true,queue_size:0}};
  else if(parsed.pathname.endsWith('/system/config-summary'))data={data_dir:inventory.data_dir};
  else if(parsed.pathname.includes('/collection/coverage/')) {
    data=JSON.parse(JSON.stringify(coverage));
    data.dataset=decodeURIComponent(parsed.pathname.split('/').at(-1));
    if(data.dataset==='daily' && incompleteCoverage) {
      data.items=[{date:'20261102',status:'success',complete:false,source:'legacy',rows:1,reason:'legacy_observation_only',params:{trade_date:'20261102',ts_code:'000001.SZ'}}];
      data.total=1;data.summary={verified:0,failed:0,empty:0,pending:0,unknown:1,closed:0,repair:0,total:1};
    }
    if(data.dataset==='limit_list_ths') {
      data.requested.ts_code='300001.SZ';
      data.items=[{date:'20261103',ts_code:'300001.SZ',status:'failed',reason:'request_failed',error:'fixture scoped THS failure',rows:0,params:{trade_date:'20261103',ts_code:'300001.SZ',market:'GEM',limit_type:'炸板池'}}];
      data.total=1;data.summary={verified:0,failed:1,empty:0,pending:0,unknown:0,closed:0,repair:0,total:1};
    }
    if(data.dataset==='daily'&&manyCoverage) {
      data.items=Array.from({length:200},(_,index)=>({date:new Date(Date.UTC(2026,0,index+1)).toISOString().slice(0,10).replace(/-/g,''),status:'verified',complete:true,rows:1,params:{ts_code:'000001.SZ'}}));
      data.items.push({date:'20261103',status:'failed',error:'page-two-only-failure',rows:0,params:{trade_date:'20261103',ts_code:'000001.SZ'}});
      data.total=201;data.summary={verified:200,failed:1,empty:0,pending:0,unknown:0,closed:0,repair:0,total:201};
    }
    data.unfiltered_total=data.items.length;
    const statusFilter=parsed.searchParams.get('status');
    function evidenceStatus(item) { if(item.status==='success')return item.complete===true?'verified':'unknown';return ({unverified:'unknown',observed:'unknown',no_data:'empty',interrupted:'failed',missing:'pending'})[item.status]||item.status; }
    const filtered=statusFilter?data.items.filter(item=>evidenceStatus(item)===statusFilter):data.items;
    data.total=filtered.length;data.offset=Number(parsed.searchParams.get('offset')||0);data.limit=Number(parsed.searchParams.get('limit')||200);
    data.items=filtered.slice(data.offset,data.offset+data.limit);
  }
  else if(parsed.pathname.endsWith('/collection/incremental/plan'))data={...plan,dataset:body.dataset,params:body.params};
  else if(parsed.pathname.endsWith('/collection/specialized/catalog'))data={items:[{name:'income',label:'利润表',date_basis:'ann_date',incremental:true},{name:'fina_mainbz',label:'主营构成',date_basis:'period',incremental:false,reason:'report-period incremental collection is not available'}]};
  else if(parsed.pathname.endsWith('/collection/specialized/plan'))data={dataset:body.dataset,symbols:body.symbols,requested:{start_date:body.start_date,end_date:body.end_date},overlap_days:body.overlap_days,date_basis:'ann_date',items:[{symbol:'000001',start_date:body.start_date,end_date:body.end_date,reason:'overlap',status:'planned',observed:{rows:3,min_date:'20251030',max_date:'20261030'},unknown_prefix:false}],summary:{planned:1,skipped:0},warnings:[],plan_id:'specialized_fixture'};
  else if(parsed.pathname.endsWith('/collection/legacy/files')) {
    const operation=parsed.searchParams.get('operation')||'scan';const offset=Number(parsed.searchParams.get('offset')||0);
    const selectedRun=parsed.searchParams.get('run_id');
    const run=selectedRun||(offset===0?operation+'_fixture_1':operation+'_fixture_2');
    const count=offset===0?100:1;
    data={operation,run_id:run,total:101,limit:100,offset,created_at:'2026-11-10T08:00:00Z',items:Array.from({length:count},(_,index)=>({path:'daily/file_'+(offset+index)+'.parquet',dataset:'daily',status:'failed',rows:0,min_date:null,max_date:null,error:'fixture file corruption '+(offset+index),last_attempt:'2026-11-10T08:00:00Z'}))};
  }
  else if(parsed.pathname.endsWith('/collection/specialized/history')) {
    const offset=Number(parsed.searchParams.get('offset')||0);const count=offset===0?100:1;
    data={total:101,limit:100,offset,items:Array.from({length:count},(_,index)=>({dataset:'income',symbol:'000001',start_date:'20250101',end_date:'20261106',date_basis:'ann_date',status:'failed',rows:0,started_at:'2026-11-10T08:00:00Z',finished_at:'2026-11-10T08:01:00Z',error:'fixture actual collection failure '+(offset+index)}))};
  }
  else if(parsed.pathname.endsWith('/collection/legacy/inventory'))data=inventory;
  else if(parsed.pathname.endsWith('/collection/legacy/scan')||parsed.pathname.endsWith('/collection/legacy/adopt')||parsed.pathname.endsWith('/collection/specialized/sync')||parsed.pathname.endsWith('/collection/incremental/sync')||parsed.pathname.endsWith('/collection/sync')||parsed.pathname.endsWith('/collection/pipeline'))data={job:{job_id:'fixture_job'}};
  else if(parsed.pathname.endsWith('/jobs/query'))data={items:jobs};
  else if(parsed.pathname.endsWith('/jobs/fixture_job/items'))data={items:[]};
  else if(parsed.pathname.endsWith('/jobs/fixture_job'))data=jobs[0];
  else if(parsed.pathname.endsWith('/collection/manifests'))data={items:[]};
  else if(parsed.pathname.includes('/collection/data/'))data={items:[],total:0};
  else if(parsed.pathname.endsWith('/interop/news-events'))data={items:[{title:'测试新闻事件',topic:'风险',first_seen_at:'2026-11-09T01:30:00Z',reviewed_moment_date:'2026-11-08',event_url:'https://news.example/events/test',source_url:'javascript:bad()'}],truncated:true};
  else if(parsed.pathname.endsWith('/commodities/series')) {
    if(parsed.searchParams.get('q')==='offline')return {ok:false,status:503,async json(){return {detail:'PriceDB 未配置'};}};
    data={items:[
      {series_id:'ak.fut:CU.close',source:'ak.fut',name:'连续铜收盘',freq:'D',unit:'元/吨',first_date:'2025-01-01',last_date:'2026-11-10'},
      {series_id:'wb:COPPER.monthly',source:'wb',name:'铜',freq:'M',unit:'美元/吨',first_date:'2020-01-01',last_date:'2026-10-01'}],
      vintage:'latest',truncated:false,events_url:'https://news.example/commodities/copper/events'};
    if(parsed.searchParams.get('product_id')==='graphite')data={items:[],mapping_state:'unmapped',vintage:'latest',truncated:false,events_url:'https://news.example/commodities/graphite/events'};
  }
  else if(parsed.pathname.endsWith('/commodities/observations')) {
    data={items:[{date:'2026-09-01',value:0},{date:'2026-10-01',value:null}],vintage:'latest'};
  }
  else if(parsed.pathname.endsWith('/comtrade/observations')) {
    const page=Number(parsed.searchParams.get('page'));
    const body={items:[{period:'202401',reporter_code:156,reporter_desc:'China',
      partner_code:0,flow_code:'X',classification_code:'H6',cmd_code:'010121',
      primary_value:page===1?0:812,net_weight:null,quantity:null,task_id:12,file_id:34}],
      total:51,page,page_size:50,coverage:{files:2,partial_files:1,missing_files:1}};
    return {ok:true,status:200,async json(){return body;}};
  }
  else if(parsed.pathname.endsWith('/comtrade/statistics')) {
    const page=Number(parsed.searchParams.get('page'));
    const body={total:26,page,page_size:25,coverage:{reporter_count:2,expected_reporter_months:2,
      verified_reporter_months:1,missing_catalog_reporter_months:1},items:[{
      key:page===1?'202401':'202402',label:'',value_usd:null,observed_value_usd:0,status:'partial',
      observed_reporter_months:1,expected_reporter_months:2,
      evidence_sample:[{period:'202401',file_id:34,task_id:12,reporter_code:156,partner_code:0}]}]};
    return {ok:true,status:200,async json(){return body;}};
  }
  else if(parsed.pathname.endsWith('/comtrade/analysis/markets')) {
    const body={total:0,page:1,page_size:25,coverage:{comparable_markets:0,total_markets:0},window:{},items:[]};
    return {ok:true,status:200,async json(){return body;}};
  }
  else if(parsed.pathname.endsWith('/comtrade/hs-catalog')) {
    const mode=parsed.searchParams.get('mode');
    const body={items:[{classification_code:'H6',cmd_code:'010121',cmd_desc:'Pure-bred breeding horses'}],
      total:1,page:1,page_size:25,standard_versions:[{code:'H6',label:'HS 2022'}],
      coverage:mode==='observed'?{files:1}:{},source:mode};
    return {ok:true,status:200,async json(){return body;}};
  }
  else if(parsed.pathname.endsWith('/comtrade/sync/status')) data={...tradeSync};
  else if(parsed.pathname.endsWith('/comtrade/sync/start')) {
    assert.equal(method,'POST');assert.deepEqual(body,{});
    Object.assign(tradeSync,{has_started:true,enabled:true,phase:'refreshing_catalog'});data={...tradeSync};
  }
  else if(parsed.pathname.endsWith('/comtrade/sync/pause')) {
    assert.equal(method,'POST');assert.deepEqual(body,{});
    Object.assign(tradeSync,{enabled:false,phase:'paused'});data={...tradeSync};
  }
  else if(parsed.pathname.endsWith('/comtrade/settings/api-key/reveal')) {
    assert.equal(method,'POST');assert.deepEqual(body,{});
    if(deferNextReveal){deferNextReveal=false;await new Promise(resolve=>{releaseReveal=resolve;});}
    data={api_key:storedTradeKey};
  }
  else if(parsed.pathname.endsWith('/comtrade/settings/api-key')) {
    assert.equal(method,'POST');storedTradeKey=body.api_key;
    Object.assign(tradeSync,{api_key_configured:true,api_key_state:'saved'});data={api_key_configured:true};
  }
  else if(parsed.pathname.endsWith('/comtrade/tasks')) {
    data={total:1,items:[{id:12,period:'202401',reporter_code:156,reporter_desc:'China',
      flow_code:'X',partner_code:'840',cmd_code:'010121',classification_code:'H6',status:'completed',returned_records:2}]};
  }
  else throw new Error('Unexpected API '+method+' '+parsed.pathname);
  return {ok:true,status:200,async json(){return {ok:true,data};}};
}
const realSetImmediate=setImmediate;
async function flush(){for(let i=0;i<12;i++)await new Promise(realSetImmediate);}
let timerId=0;const timers=new Map();const errors=[];
const context={document,window,location,sessionStorage,fetch,URL,URLSearchParams,AbortController,DOMException,Intl,Date,Set,Map,Promise,console:{log(){},warn(){},error(e){errors.push(String(e));}},setTimeout(fn,ms){timers.set(++timerId,{fn,ms});return timerId;},clearTimeout(id){timers.delete(id);}};
vm.runInNewContext(fs.readFileSync(path.join(root,'src/trade_view/server/web/stock-workbench.js'),'utf8'),context,{filename:'stock-workbench.js'});
for (const name of ['trade-statistics.js','trade-discovery.js','regional-trade.js','trade-analysis.js']) {
  vm.runInNewContext(fs.readFileSync(path.join(root,'src/trade_view/server/web',name),'utf8'),context,{filename:name});
}
vm.runInNewContext(code,context,{filename:'console.js'});
function el(id){assert.ok(ids.has(id),'Missing UI id '+id);return ids.get(id);}
async function page(name){location.hash='#'+name;for(const fn of windowEvents.hashchange||[])await fn();await flush();}
(async()=>{
  await flush();assert.equal(el('global-error').hidden,true,'startup must not produce UI errors');
  assert.equal(el('page-collection').hidden,false,'stock quotations are the default workspace');
  assert.equal(el('stock-advanced').open,false);
  assert.equal(el('stock-latest-date').textContent,'2026-11-06');
  assert.equal(el('stock-latest-count').textContent,'2');
  assert.equal(el('stock-total-rows').textContent,'5');
  assert.ok(!requests.some(row=>row.path.includes('/stocks/sync')||row.path.includes('/collection/manifests')));
  await el('stock-sync-button').fire('click');
  assert.deepEqual(requests.find(row=>row.path.endsWith('/stocks/sync')).body,{});
  assert.equal(el('stock-sync-button').disabled,true);
  assert.match(el('stock-job-note').textContent,/1 \/ 2/);
  assert.match(el('stock-stages').textContent,/交易日历 已复用.*日线 执行中/);
  await page('jobs');
  assert.equal([...timers.values()].filter(t=>t.ms===3500).length,0,'leaving stops stock job timers');
  await page('stocks');
  assert.equal(el('stock-sync-button').disabled,true,'reopening discovers the running server job without a new POST');
  async function pollStock(){const timer=[...timers.entries()].find(([,t])=>t.ms===3500);assert.ok(timer);timers.delete(timer[0]);await timer[1].fn();await flush();}
  stockPollFailure=true;
  await pollStock();
  assert.match(el('stock-sync-error').textContent,/temporary connection failure/);
  stockOverview.latest_job=partialStock;
  stockOverview.retry_items=[{job_id:"stock1",stage:"daily",trade_date:"20261109",status:"failed",message:"fixture stock provider quota"},
    {job_id:"stock1",stage:"daily",trade_date:"20261108",status:"failed",message:"other failed date"}];
  await pollStock();
  assert.equal(el('stock-sync-error').hidden,true);
  assert.equal(el('stock-job-chip').textContent,'部分完成');
  assert.equal(el('stock-total-rows').textContent,'5','downloaded task counts never replace real stored counts');
  assert.match(el('stock-issue-list').textContent,/2026-11-09.*fixture stock provider quota/);
  await el('stock-issue-list').querySelector('button').fire('click');
  const repair=requests.find(row=>row.path.endsWith('/stocks/sync/retry'));
  assert.deepEqual(repair.body,{job_id:'stock1',stage:'daily',trade_date:'20261109'});
  assert.match(el('stock-job-chip').textContent,/日线补采/);
  assert.equal(el('stock-total-rows').textContent,'9');
  assert.match(el('stock-issue-list').textContent,/2026-11-08.*other failed date/);
  assert.doesNotMatch(el('stock-issue-list').textContent,/2026-11-09/);
  stockOverview.automation={running:true,enabled:true,publish_poll_seconds:30,last_check:'2026-11-10T15:00:30+08:00'};
  stockOverview.latest_job={job_id:'afterclose',status:'failed',payload:{automatic:true,priority_date:'20261110'},
    result:{empty_days:1,stages:[{stage:'daily',status:'failed'}]}};
  stockOverview.retry_items=[{job_id:'afterclose',stage:'daily',trade_date:'20261110'}];
  await page('collection');
  assert.equal(el('stock-job-chip').textContent,'等待当日日线');
  assert.match(el('stock-job-note').textContent,/自动重试/);
  stockOverview.automation.running=false;
  stockOverview.tushare_configured=false; await el('refresh-button').fire('click'); await flush();
  assert.equal(el('stock-sync-button').disabled,true);
  assert.match(el('stock-config-note').textContent,/TUSHARE_TOKEN/);
  assert.ok(chartRefreshes>1,'local charts remain viewable without token, refreshed after write');
  await page('ledger');
  assert.equal(el('page-ledger').hidden,false,'advanced acquisition ledger remains accessible');
  assert.equal(el('sync-mode').value,'incremental','incremental mode is the default');
  assert.equal(el('legacy-policy').value,'verified_only','adoption must default to verified metadata');
  assert.ok(el('ledger-datasets').textContent.includes('20261102'),'overview must show the actual observed start');
  assert.ok(el('ledger-datasets').textContent.includes('20261106'),'overview must show the actual observed end');
  assert.ok(el('ledger-datasets').textContent.includes('2026-01-08 10:00:00'),'earliest recorded request is distinct from earliest data date');
  assert.ok(el('ledger-datasets').textContent.includes('已确认 5 · 失败 2'),'dataset table exposes real evidence counts');
  assert.ok(el('ledger-datasets').textContent.includes('空返回 1 · 未核验 3'),'empty and unverified counts remain distinct');
  const unsupported=el('specialized-dataset').options.find(option=>option.value==='fina_mainbz');
  assert.ok(unsupported&&unsupported.disabled,'unsupported specialized incrementals cannot be selected');
  assert.ok(el('specialized-result').textContent.includes('report-period incremental collection is not available'),'disabled dataset states the actual reason');
  assert.ok(el('legacy-path').textContent.includes('science'),'inventory shows the configured existing data root');
  el('legacy-module-details').open=true;
  for(const moduleName of ['knowledge','observe','research'])assert.ok(el('legacy-module-table').textContent.includes(moduleName),'existing '+moduleName+' module remains visible');
  const knowledgeModule=el('legacy-module-table').children.find(row=>row.children[0]?.textContent==='knowledge');
  assert.ok(knowledgeModule);assert.equal(knowledgeModule.children[2].textContent,'3','module file count remains independent of database rows');
  const dbText=el('legacy-database-list').textContent;
  assert.ok(dbText.includes('knowledge/knowledge.duckdb'));assert.ok(dbText.includes('knowledge_document'));
  assert.ok(dbText.includes('20260101')&&dbText.includes('20261106'),'database table observed range is visible');
  assert.ok(dbText.includes('pub_time'),'table date basis is visible');
  const documentRow=el('legacy-database-list').querySelectorAll('tr').find(row=>row.children[0]?.textContent==='knowledge_document');
  assert.ok(documentRow);assert.equal(documentRow.children[1].textContent,'7','database own row count is displayed without adding module files');
  assert.ok(documentRow.textContent.includes('失败: 2'),'database status counts remain visible');
  assert.ok(dbText.includes('observe/observe.duckdb')&&dbText.includes('watch_item'));
  assert.ok(dbText.includes('未定义日期字段，范围未知'),'tables without a time field do not get invented coverage');
  assert.ok(el('legacy-database-errors').textContent.includes('research/bad.duckdb'));
  assert.ok(el('legacy-database-errors').textContent.includes('fixture database unreadable'),'failed database reads are separate from observed tables');
  assert.ok(el('legacy-module-details').textContent.includes('不相加'),'file/table duplication is explained before totals could be confused');

  el('coverage-dataset').value='daily';el('coverage-symbol').value='000001.SZ';
  el('coverage-start').value='2026-11-02';el('coverage-end').value='2026-11-06';
  await el('coverage-form').fire('submit');
  assert.ok(el('coverage-requested').textContent.includes('20261102'),'requested interval is shown separately');
  assert.ok(el('coverage-observed').textContent.includes('2 条已观察记录'),'observed count is not a coverage percentage');
  for(const label of ['范围已确认','采集失败','空返回','尚未确认','休市'])assert.ok(el('coverage-summary').textContent.includes(label),'missing metric '+label);
  assert.ok(el('coverage-table').textContent.includes('fixture limit failure'),'failed attempt reason is visible');
  assert.ok(el('coverage-table').textContent.includes('legacy_unverified'),'uncertain legacy history remains visible');
  assert.ok(el('coverage-warning').textContent.includes('不能证明'),'bounds are never treated as proof of complete history');
  assert.equal(el('coverage-next').disabled,true,'complete page does not invent a next page');
  el('coverage-filter').value='failed';await el('coverage-filter').fire('change');
  assert.equal(el('coverage-table').children.length,1,'failure filter must show exactly the failed row');
  assert.ok(el('coverage-table').textContent.includes('fixture limit failure'));
  assert.equal(el('coverage-calendar').children.length,1,'strip reflects server-filtered rows');
  assert.ok(el('coverage-page-label').textContent.includes('原请求范围 5 项'),'filtered count keeps the original scope count visible');
  const failedFilterRequest=requests.findLast(row=>row.path.includes('/collection/coverage/'));
  assert.equal(new URLSearchParams(failedFilterRequest.search).get('status'),'failed');
  assert.equal(new URLSearchParams(failedFilterRequest.search).get('offset'),'0');
  el('coverage-filter').value='';await el('coverage-filter').fire('change');
  incompleteCoverage=true;await el('coverage-form').fire('submit');
  assert.ok(el('coverage-table').textContent.includes('尚未确认'),'legacy request success without complete evidence stays unconfirmed');
  assert.ok(!el('coverage-table').textContent.includes('范围已确认'),'request success is not scope-completeness proof');
  incompleteCoverage=false;await el('coverage-form').fire('submit');

  // The only failure lies outside the initial 200-row page. The filter must be
  // applied by the server before pagination, not to the already loaded rows.
  manyCoverage=true;el('coverage-start').value='2026-01-01';
  await el('coverage-form').fire('submit');
  assert.equal(el('coverage-table').children.length,200);
  assert.ok(!el('coverage-table').textContent.includes('page-two-only-failure'));
  assert.equal(el('coverage-next').disabled,false);
  el('coverage-filter').value='failed';await el('coverage-filter').fire('change');
  const beyondPageRequest=requests.findLast(row=>row.path.includes('/collection/coverage/'));
  const beyondPageQuery=new URLSearchParams(beyondPageRequest.search);
  assert.equal(beyondPageQuery.get('status'),'failed','failure filter requests the complete server-side evidence set');
  assert.equal(beyondPageQuery.get('offset'),'0','changing status resets the server pagination offset');
  assert.equal(el('coverage-table').children.length,1);
  assert.ok(el('coverage-table').textContent.includes('page-two-only-failure'),'failure on page two is visible immediately after filtering');
  assert.equal(el('coverage-next').disabled,true);
  assert.ok(el('coverage-page-label').textContent.includes('原请求范围 201 项'),'filtered total and original scope total remain separate');
  assert.ok(el('coverage-summary').textContent.includes('200'),'scope summary is not recalculated from the filtered page');
  manyCoverage=false;el('coverage-filter').value='';el('coverage-start').value='2026-11-02';
  await el('coverage-filter').fire('change');

  await el('coverage-to-plan').fire('click');
  let planned=requests.findLast(row=>row.path.endsWith('/collection/incremental/plan'));
  assert.equal(planned.body.dataset,'daily');assert.equal(planned.body.params.start_date,'20261102');
  assert.equal(planned.body.params.end_date,'20261106');assert.equal(planned.body.params.ts_code,'000001.SZ');
  assert.equal(planned.body.overlap_days,5);assert.equal(planned.body.retry_empty_days,1);
  assert.equal(el('plan-card').hidden,false);assert.ok(el('plan-table').textContent.includes('20261103'));
  assert.ok(el('plan-summary').textContent.includes('跳过已确认'));
  await el('sync-form').fire('submit');
  const incremental=requests.findLast(row=>row.path.endsWith('/collection/incremental/sync'));
  assert.equal(incremental.body.params.start_date,'20261102');
  assert.equal(incremental.body.params.ts_code,'000001.SZ');
  assert.equal(requests.filter(row=>row.method==='POST'&&row.path.endsWith('/collection/sync')).length,0,'incremental default cannot invoke forced full-range sync');

  await page('ledger');el('coverage-dataset').value='limit_list_ths';
  el('coverage-symbol').value='300001.SZ';await el('coverage-form').fire('submit');
  const retry=el('coverage-table').querySelectorAll('button').find(button=>button.textContent.includes('按此范围重试'));
  assert.ok(retry,'failed coverage scope needs a real retry action');await retry.fire('click');
  planned=requests.findLast(row=>row.path.endsWith('/collection/incremental/plan'));
  assert.equal(planned.body.dataset,'limit_list_ths');
  assert.equal(planned.body.params.trade_date,'20261103');assert.equal(planned.body.params.ts_code,'300001.SZ');
  assert.equal(planned.body.params.market,'GEM');assert.equal(planned.body.params.limit_type,'炸板池','exact retry must preserve pool and market partition');
  el('sync-date').value='2026-11-04';await el('sync-date').fire('input');
  assert.equal(el('plan-card').hidden,true,'changing requested scope invalidates stale plan evidence');
  await el('sync-plan').fire('click');planned=requests.findLast(row=>row.path.endsWith('/collection/incremental/plan'));
  assert.equal(planned.body.params.trade_date,'20261104','edited form must not submit an old failure date');
  assert.equal(planned.body.params.market,undefined,'an old hidden exact partition is cleared when user edits the scope');

  await page('ledger');
  await el('legacy-show-failures').fire('click');
  assert.equal(el('legacy-file-panel').hidden,false,'complete file failures need an accessible detail panel');
  let fileRequest=requests.findLast(row=>row.path.endsWith('/collection/legacy/files'));
  let fileQuery=new URLSearchParams(fileRequest.search);
  assert.equal(fileQuery.get('status'),'failed');assert.equal(fileQuery.get('operation'),'scan');
  assert.ok(el('legacy-file-run').textContent.includes('scan_fixture_1'));
  assert.equal(el('legacy-file-table').children.length,100,'all failures are paginated, not limited to a short summary');
  assert.ok(el('legacy-file-table').textContent.includes('fixture file corruption 99'));
  assert.ok(el('legacy-file-page').textContent.includes('/ 101'),'total count comes from persisted file evidence');
  assert.equal(el('legacy-file-next').disabled,false);await el('legacy-file-next').fire('click');
  fileRequest=requests.findLast(row=>row.path.endsWith('/collection/legacy/files'));fileQuery=new URLSearchParams(fileRequest.search);
  assert.equal(fileQuery.get('offset'),'100');assert.equal(fileQuery.get('run_id'),'scan_fixture_1','later pages must pin the original batch even if a new scan appears');
  assert.ok(el('legacy-file-table').textContent.includes('fixture file corruption 100'),'failure beyond the first 100 remains reachable');
  assert.equal(el('legacy-file-next').disabled,true);
  await el('legacy-file-prev').fire('click');
  assert.equal(new URLSearchParams(requests.findLast(row=>row.path.endsWith('/collection/legacy/files')).search).get('run_id'),'scan_fixture_1');
  el('legacy-file-operation').value='adopt';el('legacy-file-dataset').value='daily';await el('legacy-file-form').fire('submit');
  fileRequest=requests.findLast(row=>row.path.endsWith('/collection/legacy/files'));fileQuery=new URLSearchParams(fileRequest.search);
  assert.equal(fileQuery.get('operation'),'adopt');assert.equal(fileQuery.get('dataset'),'daily');
  assert.equal(fileQuery.get('run_id'),null,'an explicit new query starts a fresh batch selection');
  assert.ok(el('legacy-file-run').textContent.includes('adopt_fixture_1'));
  const perDatasetFileButton=el('legacy-inventory-table').querySelectorAll('button').find(button=>button.textContent.includes('文件明细'));
  assert.ok(perDatasetFileButton,'each dataset must expose its own persisted files');await perDatasetFileButton.fire('click');
  fileQuery=new URLSearchParams(requests.findLast(row=>row.path.endsWith('/collection/legacy/files')).search);
  assert.equal(fileQuery.get('dataset'),'daily');

  assert.equal(el('specialized-history-status').value,'failed');
  el('specialized-history-dataset').value='income';await el('specialized-history-form').fire('submit');
  let historyRequest=requests.findLast(row=>row.path.endsWith('/collection/specialized/history'));
  let historyQuery=new URLSearchParams(historyRequest.search);
  assert.equal(historyQuery.get('dataset'),'income');assert.equal(historyQuery.get('status'),'failed');
  assert.equal(el('specialized-history-table').children.length,100);
  assert.ok(el('specialized-history-table').textContent.includes('fixture actual collection failure 99'));
  assert.ok(el('specialized-history-table').textContent.includes('20250101'),'actual requested history range is visible');
  assert.ok(el('specialized-history-table').textContent.includes('ann_date'),'actual history date basis is visible');
  assert.equal(el('specialized-history-next').disabled,false);await el('specialized-history-next').fire('click');
  historyQuery=new URLSearchParams(requests.findLast(row=>row.path.endsWith('/collection/specialized/history')).search);
  assert.equal(historyQuery.get('offset'),'100');assert.ok(el('specialized-history-table').textContent.includes('fixture actual collection failure 100'));
  assert.equal(el('specialized-history-next').disabled,true);
  await el('specialized-history-prev').fire('click');

  await el('legacy-scan').fire('click');
  assert.ok(requests.some(row=>row.method==='POST'&&row.path.endsWith('/collection/legacy/scan')));
  await el('legacy-adopt').fire('click');
  let adoption=requests.findLast(row=>row.path.endsWith('/collection/legacy/adopt'));
  assert.equal(adoption.body.daily_policy,'verified_only','unverified old units are never silently accepted');
  el('legacy-policy').value='v4_tushare_native';await el('legacy-adopt').fire('click');
  adoption=requests.findLast(row=>row.path.endsWith('/collection/legacy/adopt'));
  assert.equal(adoption.body.daily_policy,'v4_tushare_native','only an explicit policy selection allows the legacy assumption');

  el('specialized-symbols').value='000001,301308';el('specialized-start').value='2025-01-01';el('specialized-end').value='2026-11-06';
  await el('specialized-form').fire('submit');
  const specialized=requests.findLast(row=>row.path.endsWith('/collection/specialized/plan'));
  assert.deepEqual(Array.from(specialized.body.symbols),['000001','301308']);
  assert.ok(el('specialized-result').textContent.includes('ann_date'));
  assert.equal(el('specialized-submit').disabled,false);
  await el('specialized-submit').fire('click');
  assert.equal(requests.findLast(row=>row.path.endsWith('/collection/specialized/sync')).body.plan.plan_id,'specialized_fixture');
  el('specialized-end').value='2026-11-09';await el('specialized-end').fire('input');
  assert.equal(el('specialized-submit').disabled,true,'editing finance range invalidates its old plan');
  assert.equal(el('global-error').hidden,true,'all ledger interactions must remain free of runtime errors');

  await page('data');
  assert.ok(!requests.some(row=>row.path.endsWith('/interop/news-events')));
  el('data-start').value='2026-11-08';el('data-end').value='2026-11-09';
  el('news-events-card').open=true;await el('news-events-card').fire('toggle');
  assert.equal(el('news-events-start').value,'2026-11-08');
  assert.equal(el('news-events-end').value,'2026-11-09');
  assert.ok(!requests.some(row=>row.path.endsWith('/interop/news-events')));
  el('news-events-query').value=' 风险 ';
  await el('news-events-form').fire('submit');
  const newsRequest=requests.find(row=>row.path.endsWith('/interop/news-events'));
  assert.equal(new URLSearchParams(newsRequest.search).get('q'),'风险');
  assert.equal(el('news-events-result').hidden,false);
  assert.match(el('news-events-status').textContent,/显示 1 条事件/);
  assert.match(el('news-events-rows').textContent,/09:30/);
  assert.match(el('news-events-rows').textContent,/2026-11-08/);
  assert.deepEqual(el('news-events-rows').querySelectorAll('a').map(link=>link.href),['https://news.example/events/test']);
  assert.ok(!requests.some(row=>row.path.includes('/commodities/')),'ordinary console pages should not contact PriceDB');
  await page('commodities');
  assert.equal(el('page-commodities').hidden,false);
  assert.equal(new URLSearchParams(requests.findLast(row=>row.path.endsWith('/commodities/series')).search).get('product_id'),'copper');
  assert.equal(el('commodity-series').options.length,2);
  el('commodity-series').value='wb:COPPER.monthly';
  await el('commodity-series').fire('change');
  assert.match(el('commodity-meta').textContent,/频率 月 · 单位 美元\/吨/);
  assert.deepEqual(el('commodity-rows').children.map(row=>row.children[1].textContent),['0','缺值']);
  assert.equal(el('commodity-end').value,'2026-10-01');
  assert.equal(new URLSearchParams(requests.findLast(row=>row.path.endsWith('/commodities/observations')).search).get('series_id'),'wb:COPPER.monthly');
  assert.equal(el('commodity-events').querySelector('a').href,'https://news.example/commodities/copper/events');
  const observationRequests=requests.filter(row=>row.path.endsWith('/commodities/observations')).length;
  el('commodity-product').value='graphite';
  await el('commodity-catalog-form').fire('submit');
  assert.match(el('commodity-catalog-status').textContent,/尚未配置行情序列/);
  assert.equal(el('commodity-quotes').hidden,true);
  assert.equal(el('commodity-events').querySelector('a').href,'https://news.example/commodities/graphite/events');
  assert.equal(requests.filter(row=>row.path.endsWith('/commodities/observations')).length,observationRequests);
  el('commodity-query').value='offline';
  await el('commodity-catalog-form').fire('submit');
  assert.match(el('commodity-catalog-status').textContent,/未配置/);
  assert.equal(el('commodity-quotes').hidden,true);
  assert.equal(el('commodity-events').children.length,0);
  await page('comtrade');
  assert.equal(el('ct-ledger').hidden,false);
  assert.equal(el('ct-observations').hidden,true);
  assert.equal(el('ct-show-ledger').getAttribute('aria-pressed'),'true');
  assert.match(el('page-description').textContent,/全部报告国和地区/);
  assert.equal(el('ct-details').open,false);
  assert.ok(!requests.some(row=>row.path.endsWith('/comtrade/observations') || row.path.endsWith('/comtrade/tasks')));
  assert.match(el('ct-progress-label').textContent,/2 \/ 8/);
  assert.equal(el('ct-records').textContent,'875');
  assert.equal(el('ct-latest').textContent,'2026-11');
  assert.equal(el('ct-key-state').textContent,'已保存');
  assert.equal(el('ct-key').type,'password');assert.match(el('ct-key').placeholder,/^•+$/);
  assert.equal(el('ct-key').value,'');assert.equal(el('ct-key').readOnly,true);
  const revealCount=()=>requests.filter(row=>row.path.endsWith('/api-key/reveal')).length;
  assert.equal(revealCount(),0,'first render never requests a secret');
  await el('ct-key-form').fire('submit');
  assert.ok(!requests.some(row=>row.path.endsWith('/settings/api-key')),'Enter cannot submit the mask');
  await el('ct-key-eye').fire('click');
  assert.equal(el('ct-key').type,'text');assert.equal(el('ct-key').value,storedTradeKey);
  await el('ct-key-eye').fire('click');
  assert.equal(el('ct-key').type,'password');assert.equal(el('ct-key').value,'');
  await el('ct-key-edit').fire('click');
  el('ct-key').value='discarded-draft';await el('ct-key').fire('input');await el('ct-key-eye').fire('click');
  assert.equal(revealCount(),1,'showing an edit reveals only the local draft');
  await el('ct-key-edit').fire('click');assert.equal(el('ct-key').value,'');
  await el('ct-key-edit').fire('click');el('ct-key').value='replacement-fixture';
  await el('ct-key-form').fire('submit');assert.equal(storedTradeKey,'replacement-fixture');
  assert.equal(el('ct-key').value,'');assert.equal(el('ct-key-save').hidden,true);
  await el('ct-sync-toggle').fire('click');
  assert.equal(el('ct-sync-toggle').textContent,'暂停同步');
  assert.equal(el('ct-phase').textContent,'正在更新目录');
  await el('ct-sync-toggle').fire('click');
  assert.equal(el('ct-sync-toggle').textContent,'继续同步');
  await el('ct-sync-toggle').fire('click');
  // A slow reveal that finishes after navigating away must never repopulate the key.
  deferNextReveal=true;const lateReveal=el('ct-key-eye').fire('click');await flush();
  await el('ct-show-observations').fire('click');releaseReveal();await lateReveal;
  assert.equal(el('ct-observations').hidden,false);
  assert.equal(el('ct-key').value,'');assert.equal(el('ct-key').type,'password');
  assert.ok(![...storage.values()].some(value=>value.includes(storedTradeKey)));
  el('ct-obs-code').value='010121';
  el('ct-obs-partner').value='0';
  el('ct-obs-from').value='2024-01';
  await el('ct-observation-form').fire('submit');
  const tradeFilters=new URLSearchParams(requests.findLast(row=>row.path.endsWith('/comtrade/observations')).search);
  assert.equal(tradeFilters.get('cmd_code'),'010121');
  assert.equal(tradeFilters.get('partner_code'),'0');
  assert.equal(tradeFilters.get('period_from'),'202401');
  const tradeCells=el('ct-observation-rows').children[0].children;
  assert.match(tradeCells[2].textContent,/世界合计/);
  assert.equal(tradeCells[6].textContent,'0');
  assert.equal(tradeCells[7].textContent,'—');
  assert.equal(tradeCells[9].querySelector('button').textContent,'文件 #34');
  assert.match(el('ct-observation-coverage').textContent,/部分结果/);
  await el('ct-observation-next').fire('click');
  assert.match(el('ct-observation-page').textContent,/2\s*\/\s*2/);
  assert.equal(el('ct-observation-rows').children[0].children[6].textContent,'812');
  const statRequests=()=>requests.filter(r=>r.path.endsWith('/comtrade/statistics'));
  assert.equal(statRequests().length,0,'the raw records tab does not eagerly load statistics');
  el('ct-statistics').open=true; await el('ct-statistics').fire('toggle');
  await el('ct-stat-run').fire('click');
  assert.match(el('ct-stat-status').textContent,/版本/);
  assert.equal(statRequests().length,0,'a group without an exact edition is invalid');
  el('ct-obs-classification').value='H6';el('ct-obs-flow').value='X';
  await el('ct-stat-run').fire('click');
  let groupQuery=new URLSearchParams(statRequests().at(-1).search);
  assert.equal(groupQuery.get('flow_code'),'X');assert.equal(groupQuery.get('group_by'),'period');
  assert.equal(groupQuery.get('period_to'),'202401','one bound selects one month');
  assert.equal(groupQuery.get('hs_code'),'010121');assert.equal(groupQuery.get('partner_code'),'0');
  assert.match(el('ct-stat-coverage').textContent,/已核验 1 个，缺目录 1 个/);
  const groupCells=el('ct-stat-rows').children[0].children;
  assert.equal(groupCells[1].textContent,'—');assert.equal(groupCells[2].textContent,'0');
  assert.equal(groupCells[3].textContent,'1 / 2');assert.equal(groupCells[4].textContent,'部分有值');
  assert.match(groupCells[5].querySelector('button').title,/任务 #12/);
  await el('ct-stat-next').fire('click');assert.match(el('ct-stat-page').textContent,/2 \/ 2/);
  el('ct-obs-from').value='';await el('ct-obs-from').fire('input');
  assert.equal(el('ct-stat-results').hidden,true,'editing filters clears stale totals');
  el('ct-stat-group').value='partner';await el('ct-stat-group').fire('change');
  el('ct-obs-flow').value='RX';await el('ct-stat-run').fire('click');
  assert.match(el('ct-stat-status').textContent,/单一流向/);
  el('ct-obs-flow').value='';await el('ct-stat-run').fire('click');
  groupQuery=new URLSearchParams(statRequests().at(-1).search);
  assert.equal(groupQuery.get('flow_code'),'M','the displayed default is imports');
  assert.equal(groupQuery.get('group_by'),'partner');assert.equal(groupQuery.get('period_from'),'202401');
  assert.equal(groupQuery.get('period_to'),'202401','both missing bounds use the latest matching observation');

  await el('ct-show-ledger').fire('click');
  assert.equal(el('ct-ledger').hidden,false);
  await page('overview');assert.ok(![...timers.values()].some(timer=>timer.ms===5000));
  await page('comtrade');
  assert.equal(el('ct-phase').textContent,'正在更新目录');
  const poll=[...timers.entries()].find(([,t])=>t.ms===5000);
  Object.assign(tradeSync,{phase:'syncing',active_period:'202608',active_reporter:'China'});
  assert.ok(poll);timers.delete(poll[0]);await poll[1].fn();await flush();
  assert.match(el('ct-summary').textContent,/2026-08.*China/);
  assert.equal(requests.filter(row=>row.path.endsWith('/sync/start')).length,2,'poll or navigation must never restart the collector');
  Object.assign(tradeSync,{gdp_year:2025,current_task:{task_id:41,reporter_code:156,period:'202611',stage:'receiving',
    breakdown_mode:'plus',attempt:2,stage_elapsed_seconds:21,idle_seconds:18,received_bytes:2*1048576,
    parts_total:12,parts_done:4,parts_rows:12000},recent_events:[{task_id:41,reporter_code:156,period:'202611',
    stage:'split',message:'目录超过单次上限'}]});
  await el('ct-show-ledger').fire('click');
  assert.match(el('ct-summary').textContent,/中国.*2026-11.*接收上游数据.*第 2 次.*21 秒.*2 MiB.*18 秒无新进展.*4 \/ 12/);
  assert.match(el('ct-order').textContent,/中国 → 美国.*2025 年名义 GDP/);
  assert.match(el('ct-activity').textContent,/#41.*已拆分任务.*目录超过单次上限/);
  Object.assign(tradeSync,{phase:'queued',current_task:null,next_task:{reporter_code:842,period:'202612'}});
  await el('ct-show-ledger').fire('click');
  assert.match(el('ct-summary').textContent,/下一项.*美国.*2026-12/);
  tradeSync.supported=false;tradeSync.collector_mode='external';tradeSync.api_key_reveal_supported=false;
  await el('ct-show-ledger').fire('click');
  assert.equal(el('ct-sync-toggle').disabled,true);assert.equal(el('ct-key-eye').disabled,true);
  assert.match(el('ct-summary').textContent,/升级外置/);
  assert.match(el('ct-summary').textContent,/目录、任务和文件/);
  assert.match(el('ct-observation-source').textContent,/查询逐条贸易明细需启用内置采集器/);
  Object.assign(tradeSync,{supported:true,collector_mode:'embedded',api_key_reveal_supported:true});
  await el('ct-show-ledger').fire('click');
  el('ct-details').open=true;await el('ct-details').fire('toggle');
  await el('ct-rows').querySelector('button').fire('click');
  assert.equal(el('ct-observations').hidden,false);
  const scope=new URLSearchParams(requests.findLast(row=>row.path.endsWith('/comtrade/observations')).search);
  assert.equal(scope.get('cmd_code'),'010121');
  assert.equal(scope.get('reporter_code'),'156');
  assert.equal(scope.get('partner_code'),'840');
  assert.equal(scope.get('period_to'),'202401');
  assert.equal(scope.get('page'),'1');
  await el('ct-hs-open').fire('click');
  assert.equal(el('ct-hs-panel').hidden,false);
  const reference=new URLSearchParams(requests.findLast(row=>row.path.endsWith('/comtrade/hs-catalog')).search);
  assert.equal(reference.get('mode'),'reference');
  assert.equal(reference.get('classification_code'),'H6');
  assert.equal(reference.has('reporter_code'),false);
  assert.match(el('ct-hs-rows').textContent,/010121/);
  el('ct-hs-query').value='horse';
  await el('ct-hs-form').fire('submit');
  assert.match(requests.findLast(row=>row.path.endsWith('/comtrade/hs-catalog')).search,/q=horse/);
  el('ct-hs-mode').value='observed';
  await el('ct-hs-mode').fire('change');
  const observed=new URLSearchParams(requests.findLast(row=>row.path.endsWith('/comtrade/hs-catalog')).search);
  assert.equal(observed.get('mode'),'observed');
  assert.equal(observed.get('reporter_code'),'156');
  assert.equal(observed.get('period_to'),'202401');
  await el('ct-hs-rows').querySelector('button').fire('click');
  assert.equal(el('ct-hs-panel').hidden,true);
  const selected=new URLSearchParams(requests.findLast(row=>row.path.endsWith('/comtrade/observations')).search);
  assert.equal(selected.get('cmd_code'),'010121');
  assert.equal(selected.get('classification_code'),'H6');
  assert.equal(selected.get('partner_code'),'840');
  const builderURL=new URL(el('trade-hs-builder-link').href,location.origin);
  assert.equal(builderURL.pathname,'/console');
  assert.equal(builderURL.hash,'#hs-catalog');
  assert.equal(builderURL.searchParams.get('hs_code'),'010121');
  assert.equal(builderURL.searchParams.get('hs_version'),'H6');
  assert.equal(builderURL.searchParams.get('reporter_code'),'156');
  assert.equal(builderURL.searchParams.get('period_from'),'202401');
  assert.deepEqual(hsEvents,[],'other console pages never initialize HS');
  const beforeHS=requests.length;
  await el('trade-hs-builder-link').fire('click');
  assert.equal(location.href,builderURL.href);
  assert.equal(el('page-hs-catalog').hidden,false);
  assert.equal(el('page-comtrade').hidden,true);
  assert.equal(document.title,'HS 目录与商品归类 · TradeView');
  assert.equal(document.querySelectorAll('.nav-item').find(b=>b.dataset.page==='hs-catalog').getAttribute('aria-current'),'page');
  assert.deepEqual(hsEvents,['enter']);
  assert.ok(requests.slice(beforeHS).every(row=>row.path.endsWith('/system/health')),'HS does not fetch stock or the trade queue');
  await el('refresh-button').fire('click');
  assert.deepEqual(hsEvents,['enter','refresh']);

  const link=new Element('a');
  link.className='hs-trade-query';
  link.href='/console?hs_code=010129&hs_version=H5&reporter_code=156&partner_code=0&period_from=202401#comtrade';
  const child = new Element('span'); link.append(child);
  const modified=await el('page-hs-catalog').fire('click',{target:child,ctrlKey:true});
  assert.equal(modified.defaultPrevented,false);
  const returnedEvent=await el('page-hs-catalog').fire('click',{target:child});
  assert.equal(returnedEvent.defaultPrevented,true);
  assert.equal(el('ct-observations').hidden,false);
  assert.deepEqual(hsEvents,['enter','refresh','leave']);
  function latestTradeQuery() {
    return new URLSearchParams(requests.findLast(row=>row.path.endsWith('/comtrade/observations')).search);
  }
  const returned=latestTradeQuery();
  assert.equal(returned.get('cmd_code'),'010129');
  assert.equal(returned.get('classification_code'),'H5');
  assert.equal(returned.get('partner_code'),'0');
  assert.equal(returned.get('period_from'),'202401');
  assert.equal(returned.has('period_to'),false,'absent parameters clear prior filters');
  await window.history.go(-1);
  assert.equal(location.href,builderURL.href);
  assert.equal(el('page-hs-catalog').hidden,false);
  assert.equal(hsEvents.filter(x=>x==='enter').length,2,'popstate + hashchange render once');
  await window.history.go(-1);
  assert.equal(el('ct-observations').hidden,false);
  assert.equal(latestTradeQuery().get('cmd_code'),'010121','Back restores outgoing trade observations');
  assert.equal(latestTradeQuery().get('partner_code'),'840');
  await window.history.go(1);
  await window.history.go(1);
  assert.equal(latestTradeQuery().get('cmd_code'),'010129');
  await document.querySelectorAll('.nav-item').find(b=>b.dataset.page==='hs-catalog').fire('click');
  assert.equal(location.search,'','ordinary sidebar navigation clears the previous scope');
  await document.querySelectorAll('.nav-item').find(b=>b.dataset.page==='comtrade').fire('click');
  assert.equal(el('ct-ledger').hidden,false,'ordinary trade navigation goes to continuous sync');
  await document.querySelectorAll('.nav-item').find(b=>b.dataset.page==='hs-catalog').fire('click');
  link.href='/console?trade_view=analysis&hs_code=010121&hs_version=H6#comtrade';
  const beforeAnalysis=requests.filter(r=>r.path.endsWith('/comtrade/observations')).length;
  await el('page-hs-catalog').fire('click',{target:child});
  assert.equal(el('ct-analysis').hidden,false);assert.equal(el('ct-observations').hidden,true);
  const analysisParams=new URLSearchParams(requests.findLast(r=>r.path.endsWith('/comtrade/analysis/markets')).search);
  assert.equal(analysisParams.get('cmd_code'),'010121');assert.equal(analysisParams.get('classification_code'),'H6');
  assert.equal(requests.filter(r=>r.path.endsWith('/comtrade/observations')).length,beforeAnalysis);
  assert.match(el('ta-market-rows').textContent,/暂无/);
  await el('ct-show-observations').fire('click');
  assert.equal(latestTradeQuery().get('cmd_code'),'010121');
  assert.equal(latestTradeQuery().get('flow_code'),'M');assert.equal(el('ct-analysis').hidden,true);
  await window.history.go(-1);
  assert.equal(el('ct-analysis').hidden,false,'Back restores current product in the analysis tab');
  await el('ct-show-ledger').fire('click');assert.equal(location.search,'');

  console.log(JSON.stringify({ok:true,requests:requests.length,ids:ids.size,errors}));
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
