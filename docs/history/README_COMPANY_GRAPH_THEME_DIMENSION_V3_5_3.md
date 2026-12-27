# V3.5.3 company_graph theme dimension fix

本版继续收口 `company_graph` 的数据同步质量，重点解决 `ths_index / dc_index` 中“题材、指数、风格、地域、行业、市场标签”混在同一张 `theme_node / company_theme_edge` 表里的问题。

## 背景

同花顺 / 东方财富题材接口返回的标签并不全是严格意义上的“概念题材”。例如：

- 同花顺全A、同花顺沪深全A、同花顺创指：宽基/样本池
- 深股通、陆股通：市场通道
- 高估值、高盈利、高动量、高价股：风格因子
- 安徽：地域
- 其他电子、工业(A股)、贸易公司与经销商Ⅲ(A股)：行业
- 昨日高振幅、近期强势：短期事件标签

如果全部作为 `themes` 使用，会污染后续“题材热度、涨停题材、概念共振”分析。

## 主要改动

### 1. `theme_node` 增加 `theme_type`

```text
theme_type:
  concept   真正概念/题材
  event     短期事件标签
  industry  行业标签
  region    地域标签
  index     宽基/指数/样本池
  style     风格因子
  market    市场通道/市场范围
  other     其他
```

### 2. `company_theme_edge` 增加 `theme_type`

公司—题材边保留完整原始关系，但标注类型，方便下游选择是否过滤。

### 3. `company-graph-company` 查询结果分组

现在返回：

```json
{
  "themes": [],
  "theme_concepts": [],
  "theme_events": [],
  "theme_industries": [],
  "theme_styles": [],
  "theme_indices": [],
  "theme_regions": [],
  "theme_markets": [],
  "theme_all": []
}
```

其中：

- `themes`：兼容字段，默认只包含 `concept + event`，适合题材研究默认视图。
- `theme_all`：完整标签，不丢原始数据。

### 4. 主题搜索支持 `--theme-type`

```bash
trade-view company-graph-theme-search --theme-name 算力 --theme-type concept
trade-view company-graph-theme-search --theme-name 高动量 --theme-type style
trade-view company-graph-theme-search --theme-name 安徽 --theme-type region
```

## 需要重新同步

已有旧库会自动补列，但旧数据不会自动分类。建议升级后重新同步题材：

```bash
trade-view company-graph-sync-themes --provider ths --symbols 300475
trade-view company-graph-sync-themes --provider dc --symbols 300475
```

然后查询：

```bash
trade-view company-graph-company --symbol 300475
```

## 数据边界

本版不删除任何原始标签，只是给标签加分类。后续 warehouse / 策略研究默认读取 `concept/event`，需要风格或行业标签时再显式读取对应分组。
