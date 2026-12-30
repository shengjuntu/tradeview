# TradeView 5.38.0 · 关税历史

## 升级

保留原数据目录和配置，停止旧服务。在解压目录的根目录里，用原虚拟环境执行下列命令后沿用原方式重启。新版本增加安全解析 XML 的依赖，安装时请允许安装依赖项。

```bash
python -m pip install --upgrade .
```

从「全球贸易」进入「关税历史」，旧链接 `/tariffs/` 仍可用。也可从 Comtrade 月度明细、产品市场和 GTA 工作区携带六位 HS 编码进入。经济体编码按 WITS 目录选择，页面不会把其他系统的国家编号直接传给 WITS。GTA 密钥不参与查询。设置访问保护的站点使用原 TradeView 访问密钥，公网部署应启用 HTTPS。

年度税率上方显示最近有值年份、与上年的百分点差、当年税率范围和有值年度数。只有连续两年都有税率、HS 版本相同且税率类型一致时才显示年度差值。选择具体伙伴后，指标使用该伙伴的数据，最惠国基准单列。

## 先查一条大豆历史

1. 选「新西兰 → 中国 · 大豆」，起始年改成 2012，点击「更新 WITS」。这里的编码 120190 指其他大豆，不含种用子目。
2. 对照两组年度税率。伙伴代码 554 是新西兰，000 是单独查询的基准序列。展开明细查看 MFN、PREF、最低和最高税率、HS 版本与非从价税目数。
3. 将伙伴改为美国 840。即使伙伴没有记录，基准仍可单独显示。圆点为实际零值，短横线为缺数。不要用基准填补伙伴缺口。
4. 再次打开用「查询本地」读取。按年份筛选只改变本地视图。「更新 WITS」请求该商品的可用年份，每次一个报告方、一个伙伴和一个商品。指定伙伴另查 000。本页按需查询。启用 News2Douyin 监测后，由其定时请求已选的单个商品与市场。

2026 年 12 月 13 日的隔离测试中，156 / 000 / 120190 返回 2012 至 2023 年的 12 个年度，156 / 554 返回 2014 至 2021 年的 8 个年度，156 / 840 返回 NoRecordsFound。以后数据可能更新。WITS 展示国内税目从价税率的简单平均值，无法直接据此计算某一票货物的应纳税额。跨版本税号可能发生变化，当前不自动转码。伙伴分组优惠和例外请回到原表核实。

## 导入 WTO–IMF 关税变动

1. 到 [官方 HS6 下载页](https://ttd.wto.org/en/download/tariff-actions/six-digit) 按页面说明领取文件。本版没有代填邮箱、自动领取或预置正式数据。正式文件表头待取得样本后实测。
2. 选「导入 WTO–IMF 文件」。支持 UTF-8 CSV、TSV、内含 CSV 或 TSV 的 ZIP，以及 XLSX。上传上限 256 MiB，ZIP 内一次读取一个表，单表解压上限 2 GiB，XLSX 解压合计最多 256 MiB。大表可拆成多个文件。多表先选择表，再预览。首行不是字段名时可以改表头行。部署反向代理时注意外层上传大小和等待时间。
3. 选择数据发布日和数值单位。普通百分数的 3 表示 3%，按小数读取时 0.03 表示 3%。Excel 百分比使用底层数值。调整幅度使用相同的比例，入库后以百分点显示。不要把税率的相对增幅直接当作百分点。
4. 对照样例手动确认列。进口方、伙伴、HS6、实施日必填，当期税率与变动幅度至少一列。其他列可选。只保留有明确来源的字段，不自动推算新税率、前值或相邻记录差额。基期税率和不同税种应分列核实或分表导入。年度宽表、税率与变化量混用不同单位、复合税公式等需先整理。
5. 点「确认映射并导入」。字段异常会报告行号并整批回滚。同一文件、表、映射、单位与发布日重复提交不会重复写入。导入后在「本地查询与导入记录」点「查看首条所在序列」。同一商品与伙伴默认选发布日最新的一批，可切换至旧批次，各表分别查询。实施日区间与年度筛选共用起止年份。
6. 预览和提交分别上传同一份文件。系统核对 SHA-256，保存批次、表名、列映射、源行号和选取的数值。请自行留存获得授权的原始文件。

可接受的表结构举例，以下仅是测试格式，示例数值不代表真实政策。

```csv
reporter,partner,hs6,implementation_date,old_rate,new_rate,change_pp,hs_version,measure,source
CHN,NZL,120190,2020-01-01,6,5,-1,H5,示例调整,测试文件
```

经济体使用 WITS 三位代码或已识别的 ISO3。欧盟 EUN 对应 918，EUU 同样映射到 918。WLD 在导入时保留为 000 这一通用伙伴键，具体法律含义以原文件为准。实施日支持 YYYY-MM-DD、YYYY/MM/DD、YYYYMMDD 或 Excel 日期。HS6 允许五位数字补一个前导零。严禁混入实际凭证或不应公开的个人信息。

## 服务与维护

- 独立 SQLite 库位于 `<data_dir>/tariffs/history.sqlite3`，自动建表。备份请使用 SQLite 备份功能或停服后连同目录一起备份。WITS 采用按序列的版本存储，保存原始成功响应及新版本。请求失败保留旧值。上游明确返回无记录时会标记并保留过去已成功取得的序列。旧版随原始批次保留。
- `GET /api/v1/tariffs/catalogue` 返回最近查询与最近 30 个导入批次。
- `GET /api/v1/tariffs/history?reporter=156&partner=554&hs_code=120190&start=2012&end=2025` 查询本地库。可选 method、batch、page，变动记录每页 50 条。
- `POST /api/v1/tariffs/wits` 使用 JSON 对象 `{"reporter":"156","partner":"000","hs_code":"120190","method":"reported","force":false}`。另一种口径为 aveestimated。默认 24 小时内复用已查序列，网页按钮主动更新。每次 API 请求只处理指定的一个伙伴。
- `POST /api/v1/tariffs/wto/preview` 与 `/api/v1/tariffs/wto/commit` 使用 application/octet-stream。X-Filename 为 URL 编码的文件名。member 和 header_row 为查询参数。提交用 X-Import-Options 传入 JSON，字段包括 sha、release、unit 和 mapping。列索引从 0 开始。管理操作校验来源和访问权限。未开放 MCP 写入。
- News2Douyin 0.91.0 可通过 `NEWS2DOUYIN_TRADE_VIEW_PUBLIC_URL` 连接此页，仅经审核的六位税号可从证据页直接带入。未自动向外发送公告、研究或登录凭据。

[WITS API 说明](https://wits.worldbank.org/witsapiintro.aspx) · [接口手册](https://wits.worldbank.org/data/public/WITSAPI_UserGuide.pdf) · [经济体和伙伴代码表](https://wits.worldbank.org/API/V1/wits/datasource/trn/country/ALL) · [WTO–IMF 方法和更新](https://ttd.wto.org/en/reports/tariff-actions)

## 向 News2Douyin 提供监测数据

先升级本服务，再升级 News2Douyin。已有的关税历史目录和导入记录继续使用。配置与监测任务由 News2Douyin 管理，详见其 docs/TRADE-POLICY.md。单独运行 TradeView 时不会主动刷新选题。

- `POST /api/v1/tariffs/monitor` 接收 JSON，示例为 `{"reporter":"156","partner":"000","hs_code":"120190","mode":"auto"}`。可选 auto（WITS 复用 24 小时缓存）、force（立即重查）或 local（不请求 WITS）。只读取 reported 口径。WITS 返回空或暂时失败时，保留库中旧数据，本次不拿旧值充当新结果。
- 返回匹配进口方、伙伴和 HS6 的最新 WTO–IMF 表，以发布日和批次号为序。单组超过 2000 行时明确报错，不截断比较。不同文件或分表覆盖同一组时请先合并为完整版本。没有下载代理，也不向 WTO 发送邮箱信息。
- `GET /api/v1/tariffs/context?reporter=156&hs_code=120190&edition=H6&day=2026-12-01&product=大豆` 查本机资料。以实施月和当前月中较早者为界，取之前 12 个完整月份。年度均值以该年 1 月为界。仅当 WITS 报告方的 ISO3 能在 Comtrade 本地目录匹配唯一经济体，且 HS 版本为 H0 至 H6，才查询已核验的同版同码进口数据。外部采集器或缺少版本会提示原因。
- 全球进口额只用伙伴 0 的世界合计。单一供应地按已观测美元金额列前五名，逐项展示月份数。它反映整个进口市场的规模，无法代替特定优惠政策覆盖的贸易额。公司图谱按产品名或主营项目名称匹配最多六家公司，供后续核实。
- 两个接口沿用管理端访问规则。配置 `TRADE_VIEW_API_KEY` 时使用同一服务密钥放在 X-API-Key 请求头，MCP 只读密钥不能触发刷新。无密钥时须通过现有局域网与主机名检查。反向代理请为在线查询预留至少 130 秒的上游超时。
- 历史页可使用 reporter、partner、hs_code、year 和 batch 参数回查。WTO 批次可复查导入表，WITS 页面展示当前缓存的年度序列，历史快照的摘要与来源标识在选题证据中保留。

## 全市场发现 · 5.37.0

在 News2Douyin 0.91.0 的「贸易政策 → 全市场发现」设置检查计划。接口沿用 TradeView 管理端的访问控制。没有启用计划时不会自动访问 WITS。启用后由 TradeView 自己执行，关闭网页不影响任务。新库位于数据目录 tariffs/discovery.sqlite3，包含进度、缓存、分组和上次有效结果。原 history.sqlite3 保持独立。备份应在服务停止后同时保留两者。

### 比较范围

- 先核对已有 WTO–IMF 文件。仅本地模式不发起外部请求。其他模式会再取 WITS 商品名录和所选市场的全部商品年度表。常用市场含中国、日本、美国、欧盟、印度、巴西、韩国、越南、澳大利亚、加拿大、墨西哥和新西兰。全部范围按内置 WITS 报告方清单选择，可能包括关税区、历史经济体和没有可比数据的市场。
- WITS 使用伙伴 000、reported、MFN、SimpleAverage。自动模式从上一公历年度向前查找，最多检查六个完整年份，取最近可比的相邻两年。手动选择截止年固定比较该年与上年。只比较同一 HS6、同一 HS 版本且两期均有值的商品。小于 0.00001 个百分点的差异按浮点噪声忽略。保留税目数、非从价税目数、文件摘要和原表链接。分组按报告方、年度、HS 版本、商品章和方向。章节名称是中文简写，英文描述来自 WITS 目录，均需回到原表确认。
- WTO 检查所有已导入批次。相同进口方、伙伴、HS6、实施日、措施名及版本按发布日和批次号采用较新记录。缺少幅度又缺少前后值、数值矛盾或同批记录冲突时跳过。没有推定撤销。按进口方、实施日、措施名、出处和方向聚合多个伙伴与商品。无出处和措施名时按章归组，仅供选题。组内最大变化是单条记录的绝对幅度，不代表平均关税或影响金额。
- 计划支持一次、每天、每 7 天或每 30 天。上轮结束后计算下次时间。下载串行进行。WITS 年度文件与明确的无记录答复缓存 24 小时，商品名录缓存 7 天。失败最多尝试三次，遇限流全队列暂停 30 分钟。任务可暂停、恢复、仅重试失败项。暂停或服务退出不会提交迟到的结果。未完成、失败或不可比时，已有结果标注为「上次结果」，不会进入首页推荐。
- 目录可用年份与实际整表返回范围可能不同，因此自动查找直接核对年度文件，未依据目录年份裁剪。WITS 年度差异不能推断某月某日政策变化。没有自动下载 WTO–IMF 文件。

### 端点

- `POST /api/v1/tariffs/discovery` 的 JSON 示例为 `{"action":"start","mode":"custom","codes":["156","392","076","356"],"year":2023,"period":0}`。mode 也可填 local、common、all。year 为 0 时自动取年。period 为 0、1、7、30。其他操作使用 pause、resume、retry。
- `GET /api/v1/tariffs/discovery` 返回计划、覆盖范围和分组。source 可选 all、WITS、WTO。reporter 按三位码筛选。hs 支持 2、4、6 位前缀。direction 为 -1、0、1。minimum 按组内最高绝对变动值筛选。china 表示是否要求明确涉中国。order 为 recent、soon、delta、size，其中 soon 仅列未来实施的 WTO 记录。page 从 1 开始，每页 12 组。
- `GET /api/v1/tariffs/discovery/{id}` 按组查看明细与来源，支持 hs、page，每页 50 行。扫描结果更新后，已被替换的组可能不可再查。News2Douyin 已立项的选题会留存当时的分组、来源和代表样本。

[WITS 接口手册](https://wits.worldbank.org/data/public/WITSAPI_UserGuide.pdf) · [商品目录](https://wits.worldbank.org/API/V1/wits/datasource/trn/product/all)
