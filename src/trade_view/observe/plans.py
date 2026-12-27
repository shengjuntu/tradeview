from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from .features import build_feature_frame

PLAN_RULE_VERSION = "watch_plan_v1"
ALERT_LEVELS = ["info", "watch", "prepare", "action", "risk", "invalidated"]
PLAN_TYPE_LABELS = {
    "build_position": "建仓计划",
    "manage_position": "持仓管理",
    "watch_strengthen": "观察强化",
    "add_position": "加仓计划",
    "reduce_position": "减仓计划",
}
ALERT_TYPE_LABELS = {
    "watch_entry": "建仓观察",
    "prepare_buy": "准备建仓",
    "buy_signal": "建仓信号",
    "watch_upgrade": "升级观察",
    "prepare_add": "准备加仓",
    "add_signal": "加仓信号",
    "reduce_signal": "减仓提示",
    "exit_alert": "退出预警",
    "plan_invalidated": "计划失效",
}


def _ts(v: Any) -> pd.Timestamp | None:
    if v is None or v == "":
        return None
    try:
        ts = pd.Timestamp(v)
        return ts.tz_localize(None) if ts.tzinfo else ts
    except Exception:
        return None


def _safe_float(v: Any, default: float | None = None) -> float | None:
    try:
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return default
        return float(v)
    except Exception:
        return default


def _json_safe(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): _json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_json_safe(x) for x in v]
    if isinstance(v, pd.Timestamp):
        return v.strftime('%Y-%m-%d')
    try:
        if pd.isna(v):
            return None
    except Exception:
        pass
    return v


def load_plan_yaml(path: str | Path) -> dict:
    raw = yaml.safe_load(Path(path).read_text(encoding='utf-8')) or {}
    if not isinstance(raw, dict):
        raise ValueError('plan yaml must be a mapping')
    symbol = str(raw.get('symbol') or '').strip()
    if not symbol:
        raise ValueError('plan yaml missing symbol')
    symbol = symbol.zfill(6)
    plan_name = str(raw.get('name') or raw.get('plan_name') or '').strip()
    if not plan_name:
        raise ValueError('plan yaml missing name')
    plan_type = str(raw.get('plan_type') or 'build_position').strip()
    status = str(raw.get('status') or 'active').strip()
    priority = str(raw.get('priority') or 'normal').strip()
    topic = str(raw.get('topic') or '').strip() or None
    position_state = raw.get('position_state') or {}
    if isinstance(position_state, str):
        position_state = {'mode': position_state}
    thresholds = raw.get('thresholds') or {}
    notify = raw.get('notify') or {}
    rules = {
        'entry_gate': raw.get('entry_gate') or {},
        'add_gate': raw.get('add_gate') or {},
        'reduce_gate': raw.get('reduce_gate') or {},
        'exit_gate': raw.get('exit_gate') or {},
        'watch_upgrade_gate': raw.get('watch_upgrade_gate') or {},
        'thresholds': {
            'trigger_score_watch': float(thresholds.get('trigger_score_watch', 0.35)),
            'trigger_score_prepare': float(thresholds.get('trigger_score_prepare', 0.55)),
            'trigger_score_action': float(thresholds.get('trigger_score_action', 0.75)),
        },
        'risk_params': raw.get('risk_params') or {},
        'notify': notify,
    }
    return {
        'symbol': symbol,
        'plan_name': plan_name,
        'plan_type': plan_type,
        'status': status,
        'priority': priority,
        'topic': topic,
        'thesis': str(raw.get('thesis') or '').strip(),
        'market_note': str(raw.get('market_note') or '').strip(),
        'plan_note': str(raw.get('plan_note') or '').strip(),
        'position_mode': str(position_state.get('mode') or 'flat').strip(),
        'cost_basis': _safe_float(position_state.get('cost_basis')),
        'position_size': _safe_float(position_state.get('position_size'), 0.0) or 0.0,
        'valid_from': _ts(raw.get('valid_from')),
        'valid_to': _ts(raw.get('valid_to')),
        'scan_frequency': str(raw.get('scan_frequency') or 'daily_close').strip(),
        'time_horizon': str(raw.get('time_horizon') or 'swing').strip(),
        'rules': rules,
        'source_file': str(path),
    }


def _load_event_features(row: pd.Series | dict | None) -> dict:
    if row is None:
        return {}
    try:
        raw = row.get('features_json') if hasattr(row, 'get') else None
        if isinstance(raw, str) and raw.strip():
            return json.loads(raw)
        if isinstance(raw, dict):
            return raw
    except Exception:
        pass
    return {}


def _has_event(events_df: pd.DataFrame, event_type: str, lookback_days: int = 20, as_of: pd.Timestamp | None = None) -> tuple[bool, dict | None]:
    if events_df is None or events_df.empty:
        return False, None
    df = events_df[events_df['event_type'].astype(str) == str(event_type)].copy()
    if df.empty:
        return False, None
    if as_of is not None:
        df = df[df['event_date'] <= as_of]
    if df.empty:
        return False, None
    if lookback_days and as_of is not None:
        df = df[df['event_date'] >= as_of - pd.Timedelta(days=int(lookback_days))]
    if df.empty:
        return False, None
    row = df.sort_values(['event_date', 'created_at'], ascending=[False, False]).iloc[0]
    return True, row.to_dict()


def _latest_platform(events_df: pd.DataFrame, as_of: pd.Timestamp | None = None) -> dict | None:
    if events_df is None or events_df.empty:
        return None
    cands = events_df[events_df['event_type'].isin(['consolidation', 'confirmed_breakout', 'breakout_attempt', 'pullback_after_breakout'])].copy()
    if as_of is not None:
        cands = cands[cands['event_date'] <= as_of]
    if cands.empty:
        return None
    row = cands.sort_values(['event_date', 'created_at'], ascending=[False, False]).iloc[0]
    f = _load_event_features(row)
    return {
        'event_type': row.get('event_type'),
        'event_date': _ts(row.get('event_date')),
        'base_high': _safe_float(f.get('base_high') or f.get('platform_high') or f.get('breakout_base_high')),
        'base_low': _safe_float(f.get('base_low') or f.get('platform_low') or f.get('breakout_base_low')),
        'features': f,
    }


def _compare(val: Any, op: str, target: Any) -> bool:
    if op == 'between':
        lo, hi = target[0], target[1]
        vv = _safe_float(val)
        return vv is not None and vv >= float(lo) and vv <= float(hi)
    if op == 'in':
        return val in list(target)
    vv = _safe_float(val, None)
    tv = _safe_float(target, None)
    if op in ('==', '='):
        return val == target
    if vv is None or tv is None:
        return False
    if op == '>':
        return vv > tv
    if op == '>=':
        return vv >= tv
    if op == '<':
        return vv < tv
    if op == '<=':
        return vv <= tv
    return False


def _evaluate_condition(cond: dict, ctx: dict) -> tuple[bool, str]:
    ctype = str(cond.get('type') or cond.get('condition_type') or '').strip()
    if not ctype:
        return False, 'empty condition'
    latest = ctx.get('latest_feature') or {}
    prev = ctx.get('prev_feature') or {}
    prev2 = ctx.get('prev2_feature') or {}
    events_df = ctx.get('events_df')
    as_of = ctx.get('as_of')
    narrative = ctx.get('narrative') or {}
    position = ctx.get('position') or {}
    platform = ctx.get('platform') or {}

    if ctype in {'has_event', 'not_has_event'}:
        ok, row = _has_event(events_df, str(cond.get('event') or ''), int(cond.get('lookback_days', 20) or 20), as_of=as_of)
        if ctype == 'not_has_event':
            return (not ok), (f"最近未出现{cond.get('event')}" if not ok else f"最近出现{cond.get('event')}")
        return ok, (f"最近出现{cond.get('event')}" if ok else f"最近未出现{cond.get('event')}")
    if ctype == 'mild_volume_expand':
        vr = _safe_float(latest.get('volume_ratio_5d'), None)
        lo, hi = cond.get('value', [1.2, 2.0])
        ok = vr is not None and vr >= float(lo) and vr <= float(hi)
        return ok, f"量比5={vr:.2f} (温和放量区间[{lo}, {hi}])" if vr is not None else '量比缺失'
    if ctype == 'volume_shrink_max':
        vr = _safe_float(latest.get('volume_ratio_5d'), None)
        hi = float(cond.get('value', 0.8) or 0.8)
        ok = vr is not None and vr <= hi
        return ok, f"量比5={vr:.2f} <= {hi}" if vr is not None else '量比缺失'
    if ctype == 'volume_expand_min':
        vr = _safe_float(latest.get('volume_ratio_5d'), None)
        lo = float(cond.get('value', 1.2) or 1.2)
        ok = vr is not None and vr >= lo
        return ok, f"量比5={vr:.2f} >= {lo}" if vr is not None else '量比缺失'
    if ctype == 'two_day_up_close':
        c0, c1, c2 = _safe_float(latest.get('close'), None), _safe_float(prev.get('close'), None), _safe_float(prev2.get('close'), None)
        ok = c0 is not None and c1 is not None and c2 is not None and c0 > c1 and c1 > c2
        return ok, '最近两日收盘连续抬高'
    if ctype == 'three_day_up_close':
        c0, c1, c2 = _safe_float(latest.get('close'), None), _safe_float(prev.get('close'), None), _safe_float(prev2.get('close'), None)
        prev3 = ctx.get('prev3_feature') or {}
        c3 = _safe_float(prev3.get('close'), None)
        ok = all(v is not None for v in [c0, c1, c2, c3]) and c0 > c1 > c2 > c3
        return ok, '最近三日收盘连续抬高'
    if ctype == 'close_above_platform':
        close = _safe_float(latest.get('close'), None)
        base_high = _safe_float(platform.get('base_high'), None)
        margin = float(cond.get('value', 0.0) or 0.0)
        ok = close is not None and base_high is not None and close >= base_high * (1.0 + margin)
        return ok, f"收盘站上平台上沿({base_high})" if base_high is not None else '平台上沿缺失'
    if ctype == 'break_platform_support':
        close = _safe_float(latest.get('close'), None)
        base_low = _safe_float(platform.get('base_low'), None)
        tol = float(cond.get('value', 0.0) or 0.0)
        if base_low is None:
            base_low = _safe_float(platform.get('base_high'), None)
        ok = close is not None and base_low is not None and close < base_low * (1.0 - tol)
        return ok, f"跌破平台支撑({base_low})" if base_low is not None else '平台支撑缺失'
    if ctype == 'rsi_above':
        rsi = _safe_float(latest.get('rsi_14'), None)
        v = float(cond.get('value', 55) or 55)
        return (rsi is not None and rsi > v), (f"RSI14={rsi:.2f}>{v}" if rsi is not None else 'RSI缺失')
    if ctype == 'rsi_below':
        rsi = _safe_float(latest.get('rsi_14'), None)
        v = float(cond.get('value', 45) or 45)
        return (rsi is not None and rsi < v), (f"RSI14={rsi:.2f}<{v}" if rsi is not None else 'RSI缺失')
    if ctype == 'macd_hist_increasing':
        val = latest.get('macd_hist_increasing')
        ok = bool(int(val)) if val is not None and not pd.isna(val) else False
        return ok, 'MACD柱体继续增强'
    if ctype == 'adx_above':
        adx = _safe_float(latest.get('adx_14'), None)
        v = float(cond.get('value', 20) or 20)
        return (adx is not None and adx > v), (f"ADX14={adx:.2f}>{v}" if adx is not None else 'ADX缺失')
    if ctype == 'close_above_ema20':
        close = _safe_float(latest.get('close'), None)
        ema = _safe_float(latest.get('ema_20'), None)
        ok = close is not None and ema is not None and close > ema
        return ok, f"收盘高于EMA20({ema:.2f})" if ema is not None else 'EMA20缺失'
    if ctype == 'long_upper_shadow_with_volume_expand':
        upper = _safe_float(latest.get('upper_shadow_ratio'), None)
        vr = _safe_float(latest.get('volume_ratio_5d'), None)
        ok = upper is not None and vr is not None and upper >= 0.4 and vr >= 1.5
        return ok, '长上影且放量'
    if ctype == 'has_narrative':
        target = str(cond.get('narrative') or cond.get('value') or '')
        cur = str(narrative.get('top_narrative_type') or '')
        ok = cur == target
        return ok, (f"正式叙事为{target}" if ok else f"正式叙事非{target}")
    if ctype == 'not_has_narrative':
        target = str(cond.get('narrative') or cond.get('value') or '')
        cur = str(narrative.get('top_narrative_type') or '')
        ok = cur != target
        return ok, (f"正式叙事非{target}" if ok else f"正式叙事为{target}")
    if ctype == 'position_mode_is':
        target = str(cond.get('value') or cond.get('mode') or '')
        cur = str(position.get('position_mode') or '')
        return cur == target, f"当前持仓状态={cur}"
    if ctype == 'unrealized_pct_above':
        val = _safe_float(position.get('unrealized_pct'), None)
        target = float(cond.get('value', 0) or 0)
        return (val is not None and val > target), (f"浮盈亏={val:.2f}%" if val is not None else '浮盈亏缺失')
    if ctype == 'unrealized_pct_below':
        val = _safe_float(position.get('unrealized_pct'), None)
        target = float(cond.get('value', 0) or 0)
        return (val is not None and val < target), (f"浮盈亏={val:.2f}%" if val is not None else '浮盈亏缺失')
    if ctype == 'feature_compare':
        feat = str(cond.get('feature') or '')
        op = str(cond.get('op') or cond.get('operator') or '>')
        target = cond.get('value')
        val = latest.get(feat)
        ok = _compare(val, op, target)
        return ok, f"{feat} {op} {target}"
    if ctype == 'bb_squeeze':
        flag = latest.get('bb_squeeze_flag')
        ok = bool(int(flag)) if flag is not None and not pd.isna(flag) else False
        return ok, '布林带收口'
    if ctype == 'atr_contract':
        flag = latest.get('atr_contract_flag')
        ok = bool(int(flag)) if flag is not None and not pd.isna(flag) else False
        return ok, 'ATR收缩'
    return False, f'unsupported condition: {ctype}'


def _score_gate(gate_name: str, gate_cfg: dict, ctx: dict, thresholds: dict) -> dict:
    required = gate_cfg.get('required') or []
    scoring = gate_cfg.get('scoring') or []
    veto = gate_cfg.get('veto') or []
    matched_required = []
    missing_required = []
    matched_veto = []
    matched_scoring = []
    required_ok = True
    for cond in required:
        ok, msg = _evaluate_condition(cond or {}, ctx)
        if ok:
            matched_required.append(msg)
        else:
            required_ok = False
            missing_required.append(msg)
    veto_hit = False
    for cond in veto:
        ok, msg = _evaluate_condition(cond or {}, ctx)
        if ok:
            veto_hit = True
            matched_veto.append(msg)
    total_weight = 0.0
    hit_weight = 0.0
    for cond in scoring:
        weight = float((cond or {}).get('weight', 1.0) or 1.0)
        total_weight += weight
        ok, msg = _evaluate_condition(cond or {}, ctx)
        if ok:
            hit_weight += weight
            matched_scoring.append(msg)
    score = 0.0
    if total_weight > 0:
        score = hit_weight / total_weight
    elif required_ok and not veto_hit:
        score = 1.0
    level = 'info'
    status = 'idle'
    if veto_hit:
        level = 'invalidated'
        status = 'invalidated'
    elif not required_ok:
        level = 'info'
        status = 'waiting'
    else:
        score_watch = float(thresholds.get('trigger_score_watch', 0.35) or 0.35)
        score_prepare = float(thresholds.get('trigger_score_prepare', 0.55) or 0.55)
        score_action = float(thresholds.get('trigger_score_action', 0.75) or 0.75)
        if score >= score_action:
            level = 'action'
            status = 'triggered'
        elif score >= score_prepare:
            level = 'prepare'
            status = 'armed'
        elif score >= score_watch:
            level = 'watch'
            status = 'watching'
        else:
            level = 'info'
            status = 'watching'
    return {
        'gate_name': gate_name,
        'required_ok': required_ok,
        'veto_hit': veto_hit,
        'matched_required': matched_required,
        'missing_required': missing_required,
        'matched_veto': matched_veto,
        'matched_scoring': matched_scoring,
        'score': float(round(score, 4)),
        'level': level,
        'status': status,
    }


def _gate_alert_type(plan_type: str, gate_name: str, level: str) -> str:
    if level == 'invalidated':
        return 'plan_invalidated'
    gate_name = str(gate_name)
    if gate_name == 'entry_gate':
        return {'watch': 'watch_entry', 'prepare': 'prepare_buy', 'action': 'buy_signal'}.get(level, 'watch_entry')
    if gate_name == 'add_gate':
        return {'prepare': 'prepare_add', 'action': 'add_signal', 'watch': 'prepare_add'}.get(level, 'prepare_add')
    if gate_name == 'reduce_gate':
        return 'reduce_signal'
    if gate_name == 'exit_gate':
        return 'exit_alert'
    if gate_name == 'watch_upgrade_gate':
        return 'watch_upgrade'
    if plan_type == 'manage_position' and level == 'action':
        return 'reduce_signal'
    return 'watch_entry'


def evaluate_plan(plan_row: dict, bars_df: pd.DataFrame, events_df: pd.DataFrame, narrative_snapshot: dict | None = None, watch_detail: dict | None = None) -> dict:
    bars = bars_df.copy() if bars_df is not None else pd.DataFrame()
    if bars is None or bars.empty:
        return {
            'status': 'missing_bars',
            'gates': [],
            'alerts': [],
            'primary_state': 'missing_bars',
            'primary_score': 0.0,
            'primary_level': 'info',
            'message': 'missing local daily bars',
        }
    feat = build_feature_frame(bars)
    if feat.empty:
        return {
            'status': 'missing_features', 'gates': [], 'alerts': [], 'primary_state': 'missing_features', 'primary_score': 0.0, 'primary_level': 'info', 'message': 'feature frame empty'
        }
    latest = feat.iloc[-1].to_dict()
    prev = feat.iloc[-2].to_dict() if len(feat) >= 2 else {}
    prev2 = feat.iloc[-3].to_dict() if len(feat) >= 3 else {}
    prev3 = feat.iloc[-4].to_dict() if len(feat) >= 4 else {}
    as_of = _ts(latest.get('trade_date'))
    rules = plan_row.get('rules') or {}
    thresholds = rules.get('thresholds') or {}
    watch_detail = watch_detail or {}
    position_mode = str(plan_row.get('position_mode') or watch_detail.get('position_state') or 'flat')
    latest_price = _safe_float(watch_detail.get('latest_price') or latest.get('close'), None)
    cost_basis = _safe_float(plan_row.get('cost_basis') or watch_detail.get('cost_basis'), None)
    unrealized_pct = None
    if cost_basis is not None and latest_price is not None and cost_basis != 0:
        unrealized_pct = (latest_price / cost_basis - 1.0) * 100.0
    ctx = {
        'latest_feature': latest,
        'prev_feature': prev,
        'prev2_feature': prev2,
        'prev3_feature': prev3,
        'events_df': events_df.copy() if events_df is not None else pd.DataFrame(),
        'narrative': narrative_snapshot or {},
        'position': {
            'position_mode': position_mode,
            'cost_basis': cost_basis,
            'position_size': _safe_float(plan_row.get('position_size'), 0.0) or 0.0,
            'latest_price': latest_price,
            'unrealized_pct': unrealized_pct,
        },
        'platform': _latest_platform(events_df, as_of=as_of),
        'as_of': as_of,
    }

    gates = []
    for gate_name in ['entry_gate', 'add_gate', 'reduce_gate', 'exit_gate', 'watch_upgrade_gate']:
        gate_cfg = rules.get(gate_name) or {}
        if gate_cfg:
            gates.append(_score_gate(gate_name, gate_cfg, ctx, thresholds))

    alerts = []
    for gate in gates:
        if gate['level'] in {'watch', 'prepare', 'action', 'invalidated'}:
            reasons = list(gate['matched_required']) + list(gate['matched_scoring'])
            risks = list(gate['matched_veto'])
            if gate['missing_required'] and gate['level'] != 'invalidated':
                risks.extend([f'未满足：{x}' for x in gate['missing_required'][:2]])
            title = f"{PLAN_TYPE_LABELS.get(str(plan_row.get('plan_type')), str(plan_row.get('plan_type')))} - {ALERT_TYPE_LABELS.get(_gate_alert_type(str(plan_row.get('plan_type')), gate['gate_name'], gate['level']), gate['gate_name'])}"
            summary = f"{plan_row.get('plan_name')}：{gate['gate_name']} 当前等级={gate['level']}，得分={gate['score']:.2f}"
            next_focus = []
            if gate['level'] in {'watch', 'prepare'}:
                next_focus.append('继续观察是否提升到 action 级别')
            elif gate['level'] == 'action':
                next_focus.append('今日需重点复核并决定是否执行计划')
            elif gate['level'] == 'invalidated':
                next_focus.append('本计划需重新评估或暂停')
            alerts.append({
                'alert_type': _gate_alert_type(str(plan_row.get('plan_type')), gate['gate_name'], gate['level']),
                'level': gate['level'],
                'score': gate['score'],
                'title': title,
                'summary': summary,
                'reasons': reasons[:6],
                'risks': risks[:6],
                'next_focus': next_focus[:4],
                'gate_name': gate['gate_name'],
                'payload': {'gate': gate, 'as_of': _json_safe(as_of)},
            })
    primary = None
    if alerts:
        rank = {'invalidated': 5, 'action': 4, 'prepare': 3, 'watch': 2, 'info': 1}
        primary = sorted(alerts, key=lambda x: (rank.get(x['level'], 0), x['score']), reverse=True)[0]
    return {
        'status': 'ready',
        'as_of': as_of,
        'gates': gates,
        'alerts': alerts,
        'primary_state': primary['alert_type'] if primary else 'idle',
        'primary_score': primary['score'] if primary else 0.0,
        'primary_level': primary['level'] if primary else 'info',
        'primary_alert': primary,
        'position': ctx['position'],
    }
