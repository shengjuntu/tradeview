from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import pandas as pd


def _to_ts_code(symbol: str) -> str:
    symbol = str(symbol).strip().replace('.SH', '').replace('.SZ', '').replace('.BJ', '')
    if symbol.startswith(('4', '8')):
        return f'{symbol}.BJ'
    if symbol.startswith('6'):
        return f'{symbol}.SH'
    return f'{symbol}.SZ'


@dataclass
class TushareKnowledgeAdapter:
    token: str | None = None

    def __post_init__(self) -> None:
        import tushare as ts
        token = self.token or os.environ.get('TUSHARE_TOKEN')
        if not token:
            raise ValueError('TUSHARE_TOKEN is required for knowledge adapter')
        self.pro = ts.pro_api(token)

    def anns_d(self, symbols: list[str] | None = None, start_date: str | None = None, end_date: str | None = None, ann_date: str | None = None) -> pd.DataFrame:
        frames: list[pd.DataFrame] = []
        if symbols:
            for sym in symbols:
                df = self.pro.anns_d(ts_code=_to_ts_code(sym), ann_date=ann_date, start_date=start_date, end_date=end_date)
                if df is not None and not df.empty:
                    frames.append(df)
        else:
            df = self.pro.anns_d(ann_date=ann_date, start_date=start_date, end_date=end_date)
            if df is not None and not df.empty:
                frames.append(df)
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    def research_report(self, symbols: list[str] | None = None, start_date: str | None = None, end_date: str | None = None,
                        trade_date: str | None = None, report_type: str | None = None, inst_csname: str | None = None, ind_name: str | None = None) -> pd.DataFrame:
        frames: list[pd.DataFrame] = []
        if symbols:
            for sym in symbols:
                df = self.pro.research_report(ts_code=_to_ts_code(sym), start_date=start_date, end_date=end_date, trade_date=trade_date,
                                              report_type=report_type, inst_csname=inst_csname, ind_name=ind_name)
                if df is not None and not df.empty:
                    frames.append(df)
        else:
            df = self.pro.research_report(start_date=start_date, end_date=end_date, trade_date=trade_date,
                                          report_type=report_type, inst_csname=inst_csname, ind_name=ind_name)
            if df is not None and not df.empty:
                frames.append(df)
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    def news(self, start_date: str, end_date: str, src: str) -> pd.DataFrame:
        df = self.pro.news(start_date=start_date, end_date=end_date, src=src)
        return df if df is not None else pd.DataFrame()

    def irm_qa_sh(self, symbols: list[str] | None = None, start_date: str | None = None, end_date: str | None = None, trade_date: str | None = None) -> pd.DataFrame:
        frames: list[pd.DataFrame] = []
        if symbols:
            for sym in symbols:
                df = self.pro.irm_qa_sh(ts_code=_to_ts_code(sym), start_date=start_date, end_date=end_date, trade_date=trade_date)
                if df is not None and not df.empty:
                    frames.append(df)
        else:
            df = self.pro.irm_qa_sh(start_date=start_date, end_date=end_date, trade_date=trade_date)
            if df is not None and not df.empty:
                frames.append(df)
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    def irm_qa_sz(self, symbols: list[str] | None = None, start_date: str | None = None, end_date: str | None = None, trade_date: str | None = None) -> pd.DataFrame:
        frames: list[pd.DataFrame] = []
        if symbols:
            for sym in symbols:
                df = self.pro.irm_qa_sz(ts_code=_to_ts_code(sym), start_date=start_date, end_date=end_date, trade_date=trade_date)
                if df is not None and not df.empty:
                    frames.append(df)
        else:
            df = self.pro.irm_qa_sz(start_date=start_date, end_date=end_date, trade_date=trade_date)
            if df is not None and not df.empty:
                frames.append(df)
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


SOURCE_HELP = {
    'anns_d': '上市公司公告元数据与 PDF 链接',
    'research_report': '券商研报',
    'news': '新闻快讯',
    'irm_qa_sh': '上证 e 互动问答',
    'irm_qa_sz': '深证互动易问答',
}


def filter_supported_sources() -> list[str]:
    return list(SOURCE_HELP.keys())
