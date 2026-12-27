from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Dataset:
    name: str
    label: str
    category: str
    primary_key: tuple[str, ...]
    date_field: str | None
    fields: dict[str, str]
    params: tuple[str, ...]
    doc_id: int
    max_rows: int = 6000
    units: dict[str, str] | None = None

    def describe(self) -> dict[str, Any]:
        return {
            'name': self.name, 'label': self.label, 'category': self.category,
            'primary_key': list(self.primary_key), 'date_field': self.date_field,
            'params': list(self.params), 'required_fields': list(self.primary_key),
            'fields': [{'name': name, 'type': dtype, 'unit': (self.units or {}).get(name)} for name, dtype in self.fields.items()],
            'max_rows': self.max_rows,
            'docs_url': f'https://tushare.pro/document/2?doc_id={self.doc_id}',
            'adjustment': 'none' if self.name in {'daily', 'stk_limit'} else None,
            'schema_version': 1,
            'coverage': 'Explicitly selected partitions; an empty response does not delete stored data.',
        }


def _fields(text: str, numeric: str = '') -> dict[str, str]:
    out = {key: 'VARCHAR' for key in text.split()}
    out.update({key: 'DOUBLE' for key in numeric.split()})
    return out


DAY_PARAMS = ('trade_date', 'start_date', 'end_date', 'ts_code')
DATASETS = {
    d.name: d for d in [
        Dataset('stock_basic', '股票基础信息', 'reference', ('ts_code',), None,
                _fields('ts_code symbol name area industry fullname enname cnspell market exchange curr_type list_status list_date delist_date is_hs act_name act_ent_type'),
                ('ts_code', 'list_status', 'exchange'), 25),
        Dataset('trade_cal', '交易日历', 'reference', ('exchange', 'cal_date'), 'cal_date',
                _fields('exchange cal_date pretrade_date', 'is_open'),
                ('start_date', 'end_date', 'exchange', 'is_open'), 26),
        Dataset('daily', '未复权日线', 'market', ('ts_code', 'trade_date'), 'trade_date',
                _fields('ts_code trade_date', 'open high low close pre_close change pct_chg vol amount'),
                DAY_PARAMS, 27, units={'open': 'CNY', 'close': 'CNY', 'vol': '手', 'amount': '千元', 'pct_chg': '%'}),
        Dataset('adj_factor', '复权因子', 'market', ('ts_code', 'trade_date'), 'trade_date',
                _fields('ts_code trade_date', 'adj_factor'), DAY_PARAMS, 28),
        Dataset('daily_basic', '每日指标', 'market', ('ts_code', 'trade_date'), 'trade_date',
                _fields('ts_code trade_date', 'close turnover_rate turnover_rate_f volume_ratio pe pe_ttm pb ps ps_ttm dv_ratio dv_ttm total_share float_share free_share total_mv circ_mv'),
                DAY_PARAMS, 32, units={'close': 'CNY', 'turnover_rate': '%', 'total_share': '万股', 'float_share': '万股', 'total_mv': '万元', 'circ_mv': '万元'}),
        Dataset('stk_limit', '每日涨跌停价', 'market', ('ts_code', 'trade_date'), 'trade_date',
                _fields('ts_code trade_date', 'pre_close up_limit down_limit'), DAY_PARAMS, 183, max_rows=5800),
        Dataset('limit_list_d', '涨跌停统计', 'shortline', ('ts_code', 'trade_date', 'limit'), 'trade_date',
                _fields('ts_code trade_date name industry first_time last_time up_stat limit', 'close pct_chg amount limit_amount float_mv total_mv turnover_ratio fd_amount open_times limit_times'),
                DAY_PARAMS + ('limit_type',), 298, max_rows=2500),
        Dataset('limit_list_ths', '同花顺涨跌停池', 'shortline', ('ts_code', 'trade_date', 'limit_type', 'market'), 'trade_date',
                _fields('ts_code trade_date name limit_type market tag status lu_desc first_lu_time last_lu_time', 'price pct_chg open_num limit_order limit_amount turnover_rate free_float lu_limit_order limit_up_suc_rate turnover rise_rate sum_float'),
                DAY_PARAMS + ('limit_type', 'market'), 355, max_rows=4000),
        Dataset('limit_step', '连板天梯', 'shortline', ('ts_code', 'trade_date'), 'trade_date',
                _fields('ts_code trade_date name', 'nums'), DAY_PARAMS, 356, max_rows=2000),
        Dataset('limit_cpt_list', '涨停板块', 'shortline', ('ts_code', 'trade_date'), 'trade_date',
                _fields('ts_code trade_date name up_stat', 'days cons_nums up_nums pct_chg'), DAY_PARAMS, 357, max_rows=2000),
        Dataset('top_list', '龙虎榜每日明细', 'shortline', ('ts_code', 'trade_date', 'reason'), 'trade_date',
                _fields('ts_code trade_date name reason', 'close pct_change turnover_rate amount l_sell l_buy l_amount net_amount net_rate amount_rate float_values'),
                DAY_PARAMS, 106, max_rows=10000),
        Dataset('top_inst', '龙虎榜机构明细', 'shortline', ('ts_code', 'trade_date', 'exalter', 'side', 'reason'), 'trade_date',
                _fields('ts_code trade_date exalter side reason', 'buy buy_rate sell sell_rate net_buy'), DAY_PARAMS, 107, max_rows=10000),
    ]
}


def get_dataset(name: str) -> Dataset:
    try:
        return DATASETS[name]
    except KeyError:
        raise ValueError(f'Unsupported dataset: {name}') from None
