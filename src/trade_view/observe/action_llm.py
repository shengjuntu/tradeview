from __future__ import annotations

import json
import logging
import os
import re
import urllib.request
from pathlib import Path
from typing import Any

import pandas as pd

from .narrative_llm import _extract_json_from_text

LOGGER = logging.getLogger(__name__)

ACTION_LABELS = {
    "buy": "买入",
    "hold": "持有",
    "sell": "卖出",
}
ALLOWED_ACTIONS = ["buy", "hold", "sell"]
ACTION_RULE_VERSION = "action_v1"


def _safe_float(v: Any, default: float | None = 0.0) -> float | None:
    try:
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return default
        return float(v)
    except Exception:
        return default


def _make_json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _make_json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_make_json_safe(v) for v in value]
    if isinstance(value, tuple):
        return [_make_json_safe(v) for v in value]
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d")
    try:
        if pd.isna(value):
            return None
    except Exception:
        pass
    return value


def build_action_package(service, symbol: str, start=None, end=None) -> dict:
    watch = service.db.fetch_one(
        "SELECT * FROM watch_item WHERE symbol = ? ORDER BY CASE WHEN status='active' THEN 0 ELSE 1 END, updated_at DESC NULLS LAST, added_at DESC NULLS LAST LIMIT 1",
        [symbol],
    ) or {}
    stock = service.db.fetch_one("SELECT symbol, name FROM stock_master WHERE symbol = ?", [symbol]) or {}
    topic_name = None
    if watch.get("topic_id"):
        topic = service.db.fetch_one("SELECT name FROM topic WHERE id = ?", [watch.get("topic_id")]) or {}
        topic_name = topic.get("name")
    trades_df = pd.DataFrame()
    position_qty = 0.0
    avg_cost = None
    if watch.get("id"):
        try:
            trades_df = service.list_trades(str(watch.get("id")))
        except Exception:
            trades_df = pd.DataFrame()
    if trades_df is not None and not trades_df.empty:
        df = trades_df.copy()
        df["quantity"] = pd.to_numeric(df.get("quantity"), errors="coerce")
        df["price"] = pd.to_numeric(df.get("price"), errors="coerce")
        buys = df[df["trade_type"].astype(str).str.lower().isin(["buy", "add", "increase"])].copy()
        sells = df[df["trade_type"].astype(str).str.lower().isin(["sell", "reduce", "decrease"])].copy()
        buy_qty = float(buys["quantity"].fillna(0).sum()) if not buys.empty else 0.0
        sell_qty = float(sells["quantity"].fillna(0).sum()) if not sells.empty else 0.0
        position_qty = buy_qty - sell_qty
        if buy_qty > 0:
            amount = float((buys["quantity"].fillna(0) * buys["price"].fillna(0)).sum())
            avg_cost = amount / buy_qty if buy_qty > 0 else None
    position_mode = "holding" if position_qty > 0 else "flat"
    detail = None
    if watch.get("id"):
        try:
            detail = service.get_watch_detail(str(watch.get("id")))
        except Exception:
            detail = None
    narrative = service.get_symbol_narrative_event_snapshot(symbol, start=start, end=end)
    candidates = service.get_symbol_narrative_candidate_snapshot(symbol, start=start, end=end)
    event_snapshot = service.get_symbol_event_snapshot(symbol, start=start, end=end)
    latest_price = (detail or watch).get("latest_price")
    latest_price = _safe_float(latest_price, None)
    unrealized_pct = None
    if position_mode == "holding" and avg_cost and latest_price:
        unrealized_pct = (latest_price / avg_cost - 1.0) * 100.0
    return _make_json_safe({
        "symbol": symbol,
        "name": stock.get("name") or watch.get("symbol") or symbol,
        "analysis_date": pd.Timestamp.now().strftime("%Y-%m-%d"),
        "watch_level": watch.get("watch_level"),
        "topic": topic_name,
        "position_mode": position_mode,
        "position": {
            "quantity": position_qty,
            "avg_cost": avg_cost,
            "latest_price": latest_price,
            "unrealized_pct": unrealized_pct,
        },
        "price_stats": {
            "pct_since_add": _safe_float((detail or watch).get("pct_change_since_add"), default=None),
            "max_gain_since_add": _safe_float((detail or watch).get("max_gain_since_add"), default=None),
            "max_drawdown_since_add": _safe_float((detail or watch).get("max_drawdown_since_add"), default=None),
        },
        "event_snapshot": event_snapshot,
        "narrative_event": narrative,
        "narrative_candidate": candidates,
    })


def _heuristic_action(package: dict) -> dict:
    narrative = package.get("narrative_event") or {}
    ntype = str(narrative.get("top_narrative_type") or "")
    nlabel = str(narrative.get("top_narrative_label") or "")
    pos_mode = str(package.get("position_mode") or "flat")
    summary_base = str(narrative.get("narrative_summary") or "").strip()
    event_snapshot = package.get("event_snapshot") or {}
    current_structure = str(event_snapshot.get("current_structure") or "").strip()
    reasons = []
    risks = list((narrative.get("risks") or [])[:3])
    trigger_points = list((narrative.get("next_focus") or [])[:3])
    strength = _safe_float(narrative.get("narrative_strength"), 0.55) or 0.55
    confidence = _safe_float(narrative.get("narrative_confidence"), 0.60) or 0.60

    action = "hold"
    title = "继续观察"
    if ntype in {"weak_to_strong", "pullback_confirmation"}:
        reasons.append(f"当前正式叙事为{nlabel}。")
        if current_structure:
            reasons.append(f"当前结构：{current_structure}。")
        if pos_mode == "holding":
            action = "hold"
            title = "结构未坏，继续持有"
        else:
            action = "buy"
            title = "结构偏强，可考虑买入"
        confidence = max(confidence, 0.70)
    elif ntype in {"strong_to_weak", "high_level_divergence"}:
        reasons.append(f"当前正式叙事为{nlabel}，偏向风险控制。")
        if current_structure:
            reasons.append(f"当前结构：{current_structure}。")
        action = "sell"
        title = "结构转弱，优先卖出/回避"
        confidence = max(confidence, 0.72)
    elif ntype == "bottom_base_completed":
        reasons.append("底部蓄势趋于完整，但仍需等待更强触发。")
        if pos_mode == "holding":
            action = "hold"
            title = "底部结构改善，继续持有观察"
        else:
            action = "hold"
            title = "先观察，等待突破确认"
        confidence = max(confidence, 0.64)
    elif ntype == "isolated_impulse_up":
        reasons.append("当前更像孤立脉冲上涨，结构支撑不足。")
        if pos_mode == "holding":
            action = "hold"
            title = "不追强，谨慎持有"
        else:
            action = "hold"
            title = "暂不追买，继续观察"
        confidence = max(confidence, 0.62)
    else:
        reasons.append("缺少足够强的正式叙事支持。")
        if current_structure:
            reasons.append(f"当前结构：{current_structure}。")
        action = "hold"
        title = "保持观望/持有"

    if not summary_base:
        summary_base = title
    summary = summary_base
    if pos_mode == "flat" and action == "hold":
        summary = (summary + " 当前无持仓时，hold 表示继续观察，不建议立即买入。").strip()
    elif pos_mode == "holding" and action == "hold":
        summary = (summary + " 当前以继续持有为主。").strip()
    if not risks:
        risks = ["若结构快速恶化，当前建议会失效。"]
    if not trigger_points:
        trigger_points = ["观察下一次结构确认或失效信号。"]

    return {
        "action": action,
        "confidence": min(0.95, max(confidence, 0.55)),
        "strength": min(0.95, max(strength, 0.50)),
        "title": title,
        "summary": summary,
        "reasons": reasons[:4],
        "risks": risks[:4],
        "trigger_points": trigger_points[:4],
        "position_mode": pos_mode,
        "provider": "heuristic",
    }


def _get_action_settings(cfg, provider: str | None = None) -> dict:
    observe = (cfg.raw or {}).get("observe", {}) if cfg is not None else {}
    llm_cfg = observe.get("action_llm", {}) if isinstance(observe, dict) else {}
    openai_cfg = llm_cfg.get("openai_compatible", {}) if isinstance(llm_cfg, dict) else {}
    selected = provider or observe.get("action_provider") or "heuristic"
    return {
        "provider": selected,
        "base_url": openai_cfg.get("base_url") or (observe.get("narrative_llm", {}).get("openai_compatible", {}).get("base_url") if isinstance(observe.get("narrative_llm"), dict) else "http://127.0.0.1:8000/v1") or "http://127.0.0.1:8000/v1",
        "model": openai_cfg.get("model") or (observe.get("narrative_llm", {}).get("openai_compatible", {}).get("model") if isinstance(observe.get("narrative_llm"), dict) else "Qwen/Qwen2.5-7B-Instruct") or "Qwen/Qwen2.5-7B-Instruct",
        "api_key_env": openai_cfg.get("api_key_env") or "OPENAI_API_KEY",
        "api_key": openai_cfg.get("api_key"),
        "timeout": int(openai_cfg.get("timeout", 60)),
        "temperature": float(openai_cfg.get("temperature", 0.2)),
        "max_tokens": int(openai_cfg.get("max_tokens", 900)),
        "fallback_to_heuristic": bool(openai_cfg.get("fallback_to_heuristic", True)),
        "save_raw_response": bool(openai_cfg.get("save_raw_response", True)),
    }


def _build_system_prompt() -> str:
    allowed = ", ".join(ALLOWED_ACTIONS)
    return (
        "你是A股研究系统中的操作建议分析器。"
        "只能基于输入中的结构化证据做判断，不得发明不存在的形态、仓位或风险。"
        f" action 必须从这些值里选择: {allowed}。"
        " 必须只返回一个JSON对象，不要输出额外解释。"
        " JSON字段必须包含: action, confidence, strength, title, summary, reasons, risks, trigger_points, position_mode。"
        " reasons/risks/trigger_points 必须是字符串数组。"
        " 如果当前无持仓，hold 表示继续观察而不是立即买入。"
    )


def _build_user_prompt(package: dict) -> str:
    compact = json.dumps(_make_json_safe(package), ensure_ascii=False, indent=2)
    return "请根据以下结构化输入生成操作建议JSON：\n" + compact


class OpenAICompatibleActionProvider:
    def __init__(self, cfg, provider_name: str | None = None) -> None:
        self.cfg = cfg
        self.settings = _get_action_settings(cfg, provider_name)
        self.provider_name = provider_name or self.settings.get("provider") or "openai_compatible"

    def _endpoint(self) -> str:
        base_url = str(self.settings.get("base_url") or "").rstrip("/")
        if base_url.endswith("/chat/completions"):
            return base_url
        return base_url + "/chat/completions"

    def _headers(self) -> dict:
        api_key = self.settings.get("api_key") or os.environ.get(str(self.settings.get("api_key_env") or "OPENAI_API_KEY"), "")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def _payload(self, package: dict) -> dict:
        return {
            "model": self.settings.get("model"),
            "temperature": self.settings.get("temperature", 0.2),
            "max_tokens": self.settings.get("max_tokens", 900),
            "messages": [
                {"role": "system", "content": _build_system_prompt()},
                {"role": "user", "content": _build_user_prompt(package)},
            ],
            "response_format": {"type": "json_object"},
        }

    def _save_raw(self, payload: dict, response_data: dict | None, response_text: str | None, error: str | None) -> None:
        if not self.settings.get("save_raw_response", True) or self.cfg is None:
            return
        out_dir = Path(self.cfg.outputs_dir) / "action_llm_logs"
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = pd.Timestamp.now().strftime("%Y%m%d_%H%M%S_%f")
        path = out_dir / f"action_{stamp}.json"
        record = {
            "provider": self.provider_name,
            "model": self.settings.get("model"),
            "endpoint": self._endpoint(),
            "payload": _make_json_safe(payload),
            "response": response_data,
            "response_text": response_text,
            "error": error,
        }
        path.write_text(json.dumps(_make_json_safe(record), ensure_ascii=False, indent=2), encoding="utf-8")

    def analyze_package(self, package: dict) -> dict:
        payload = self._payload(package)
        response_data = None
        response_text = None
        try:
            req = urllib.request.Request(
                self._endpoint(),
                data=json.dumps(payload).encode("utf-8"),
                headers=self._headers(),
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=self.settings.get("timeout", 60)) as resp:
                response_text = resp.read().decode("utf-8", errors="replace")
            response_data = json.loads(response_text)
            self._save_raw(payload, response_data, response_text, None)
            return _extract_openai_message_json(response_data)
        except Exception as exc:
            self._save_raw(payload, response_data, response_text, str(exc))
            raise RuntimeError(f"openai_compatible action provider failed: {exc}") from exc


def _extract_openai_message_json(data: dict) -> dict:
    choices = data.get("choices") or []
    if not choices:
        raise ValueError("No choices in provider response")
    msg = choices[0].get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        text = "\n".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    else:
        text = str(content or "")
    return _extract_json_from_text(text)


def parse_action_response(data: dict) -> dict:
    data = data or {}
    action = str(data.get("action") or "hold").lower().strip()
    if action not in ALLOWED_ACTIONS:
        action = "hold"
    reasons = data.get("reasons")
    risks = data.get("risks")
    trigger_points = data.get("trigger_points")
    return {
        "action": action,
        "confidence": _safe_float(data.get("confidence"), default=None),
        "strength": _safe_float(data.get("strength"), default=None),
        "title": str(data.get("title") or ACTION_LABELS.get(action, action)),
        "summary": data.get("summary"),
        "reasons": reasons if isinstance(reasons, list) else ([reasons] if reasons else []),
        "risks": risks if isinstance(risks, list) else ([risks] if risks else []),
        "trigger_points": trigger_points if isinstance(trigger_points, list) else ([trigger_points] if trigger_points else []),
        "position_mode": str(data.get("position_mode") or "flat"),
        "provider": data.get("provider"),
        "source_model": data.get("source_model"),
    }


def analyze_action_with_llm(package: dict, provider=None, cfg=None) -> dict:
    if callable(provider):
        return parse_action_response(provider(package))
    if hasattr(provider, "analyze_package"):
        return parse_action_response(provider.analyze_package(package))

    provider_name = str(provider or (cfg.observe_settings().get("action_provider") if cfg is not None else "heuristic") or "heuristic")
    normalized = provider_name.lower().replace("-", "_")
    if normalized in {"heuristic", "rule", "local", "none"}:
        return parse_action_response(_heuristic_action(package))
    if normalized in {"openai_compatible", "openai", "vllm"}:
        settings = _get_action_settings(cfg, provider_name)
        try:
            analyzer = OpenAICompatibleActionProvider(cfg, provider_name)
            result = parse_action_response(analyzer.analyze_package(package))
            result["provider"] = provider_name
            result["source_model"] = settings.get("model")
            return result
        except Exception as exc:
            LOGGER.warning("Action provider %s failed: %s", provider_name, exc)
            if settings.get("fallback_to_heuristic", True):
                fallback = parse_action_response(_heuristic_action(package))
                fallback["provider"] = f"heuristic_fallback({provider_name})"
                fallback["source_model"] = settings.get("model")
                return fallback
            raise
    raise ValueError(f"Unsupported action provider: {provider_name!r}")
