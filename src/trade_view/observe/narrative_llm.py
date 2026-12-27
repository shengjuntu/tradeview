from __future__ import annotations

import json
import logging
import os
import re
import urllib.request
from pathlib import Path
from typing import Any

import pandas as pd

from .narrative import NARRATIVE_CANDIDATE_LABELS

LOGGER = logging.getLogger(__name__)

NARRATIVE_EVENT_LABELS = {
    "weak_to_strong": "弱转强",
    "strong_to_weak": "强转弱",
    "pullback_confirmation": "回踩确认",
    "high_level_divergence": "高位分歧",
    "bottom_base_completed": "底部蓄势完成",
    "isolated_impulse_up": "孤立脉冲上涨",
    "none": "无正式叙事",
}

NARRATIVE_RISKS = {
    "weak_to_strong": [
        "若1到3日内跌回整理平台，叙事可能失效。",
        "若放量后无法持续站稳，容易转成假突破。",
    ],
    "strong_to_weak": [
        "若后续快速修复并重新站稳关键位，转弱叙事会被削弱。",
        "高位震荡中易反复，需防止单日信号误导。",
    ],
    "pullback_confirmation": [
        "若回踩放量且跌破平台上沿，确认叙事会失效。",
        "若反弹无量，后续延续性可能不足。",
    ],
    "high_level_divergence": [
        "分歧不代表立即转弱，但短线波动通常会加大。",
        "若再次放量新高且承接转强，该叙事会被削弱。",
    ],
    "bottom_base_completed": [
        "若再次出现新低，底部蓄势完成叙事会失效。",
        "若迟迟不能触发突破，容易继续横盘消耗。",
    ],
    "isolated_impulse_up": [
        "若后续没有整理和确认，脉冲上涨容易快速衰减。",
        "缺少平台支撑时，回撤通常更快。",
    ],
}

NARRATIVE_NEXT_FOCUS = {
    "weak_to_strong": ["观察是否继续站稳平台上沿。", "观察回踩时是否缩量。"],
    "strong_to_weak": ["观察是否跌破近期关键低点。", "观察反抽时是否明显缩量。"],
    "pullback_confirmation": ["观察回踩低点是否持续抬高。", "观察重新转强时量能是否恢复。"],
    "high_level_divergence": ["观察是否出现进一步放量滞涨。", "观察是否快速跌回突破位下方。"],
    "bottom_base_completed": ["观察是否出现突破触发。", "观察底部低点是否继续抬高。"],
    "isolated_impulse_up": ["观察是否形成新的整理平台。", "观察是否出现确认突破，而不是单日脉冲。"],
}

NARRATIVE_TITLES = {
    "weak_to_strong": "弱势结构开始转强",
    "strong_to_weak": "强势结构开始转弱",
    "pullback_confirmation": "突破后回踩确认中",
    "high_level_divergence": "高位分歧明显加剧",
    "bottom_base_completed": "底部蓄势接近完成",
    "isolated_impulse_up": "近期更像孤立脉冲上涨",
}

ALLOWED_NARRATIVE_TYPES = [
    "weak_to_strong",
    "strong_to_weak",
    "pullback_confirmation",
    "high_level_divergence",
    "bottom_base_completed",
    "isolated_impulse_up",
    "none",
]


def _safe_float(v: Any, default: float | None = 0.0) -> float | None:
    try:
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return default
        return float(v)
    except Exception:
        return default


def _strip_candidate_suffix(candidate_type: str | None) -> str:
    text = str(candidate_type or "").strip()
    return text[:-10] if text.endswith("_candidate") else text


def _evidence_to_lines(evidence_events: list[dict]) -> list[str]:
    lines: list[str] = []
    for item in evidence_events or []:
        label = item.get("label") or NARRATIVE_CANDIDATE_LABELS.get(str(item.get("event_type") or ""), str(item.get("event_type") or ""))
        event_date = item.get("event_date")
        if event_date and label:
            lines.append(f"{event_date} {label}")
        elif label:
            lines.append(str(label))
    return lines[:5]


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


def build_narrative_package(service, symbol: str, start=None, end=None) -> dict:
    watch = service.db.fetch_one(
        "SELECT * FROM watch_item WHERE symbol = ? ORDER BY CASE WHEN status='active' THEN 0 ELSE 1 END, updated_at DESC NULLS LAST, added_at DESC NULLS LAST LIMIT 1",
        [symbol],
    ) or {}
    stock = service.db.fetch_one("SELECT symbol, name FROM stock_master WHERE symbol = ?", [symbol]) or {}
    topic_name = None
    if watch.get("topic_id"):
        topic = service.db.fetch_one("SELECT name FROM topic WHERE id = ?", [watch.get("topic_id")]) or {}
        topic_name = topic.get("name")

    notes_df = pd.DataFrame()
    if watch.get("id"):
        try:
            notes_df = service.list_notes(str(watch.get("id")))
        except Exception:
            notes_df = pd.DataFrame()
    notes_context: list[str] = []
    if notes_df is not None and not notes_df.empty:
        for _, row in notes_df.head(3).iterrows():
            title = str(row.get("title") or "").strip()
            content = str(row.get("content") or "").strip().replace("\n", " ")
            notes_context.append((title + " " + content).strip()[:120])

    events_df = service.list_symbol_events(symbol, event_levels=["atomic", "structural"], limit=20, start=start, end=end)
    atomic_events: list[str] = []
    structural_events: list[str] = []
    if events_df is not None and not events_df.empty:
        for _, row in events_df.iterrows():
            event_text = f"{row.get('event_type')}@{pd.Timestamp(row.get('event_date')).strftime('%Y-%m-%d')}"
            if str(row.get("event_level") or "") == "atomic":
                atomic_events.append(event_text)
            elif str(row.get("event_level") or "") == "structural":
                structural_events.append(event_text)

    candidate_items = service.list_symbol_narrative_candidates(symbol, limit=10, start=start, end=end)
    detail = None
    if watch.get("id"):
        try:
            detail = service.get_watch_detail(str(watch.get("id")))
        except Exception:
            detail = None

    return _make_json_safe({
        "symbol": symbol,
        "name": stock.get("name") or watch.get("symbol") or symbol,
        "analysis_date": pd.Timestamp.now().strftime("%Y-%m-%d"),
        "watch_level": watch.get("watch_level"),
        "topic": topic_name,
        "price_stats": {
            "pct_since_add": _safe_float((detail or watch).get("pct_change_since_add"), default=None),
            "max_gain_since_add": _safe_float((detail or watch).get("max_gain_since_add"), default=None),
            "max_drawdown_since_add": _safe_float((detail or watch).get("max_drawdown_since_add"), default=None),
        },
        "event_snapshot": service.get_symbol_event_snapshot(symbol, start=start, end=end),
        "recent_atomic_events": atomic_events[:8],
        "recent_structural_events": structural_events[:8],
        "narrative_candidates": candidate_items,
        "notes_context": notes_context,
        "market_context": {
            "market_regime": None,
            "sector_regime": None,
        },
    })


def _heuristic_pick_candidate(package: dict) -> dict | None:
    candidates = list(package.get("narrative_candidates") or [])
    if not candidates:
        return None
    candidates.sort(key=lambda x: (_safe_float(x.get("confidence"), 0.0), _safe_float(x.get("strength"), 0.0), str(x.get("event_date") or "")), reverse=True)
    return candidates[0]


def _heuristic_narrative(package: dict) -> dict:
    top = _heuristic_pick_candidate(package)
    if not top:
        return {
            "narrative_event_type": "none",
            "phase": None,
            "strength": None,
            "confidence": None,
            "title": "无正式叙事",
            "summary": None,
            "evidence": [],
            "risks": [],
            "next_focus": [],
            "commentary": "当前没有足够强的叙事候选。",
            "provider": "heuristic",
        }
    narrative_type = _strip_candidate_suffix(top.get("candidate_type"))
    label = NARRATIVE_EVENT_LABELS.get(narrative_type, narrative_type)
    current_structure = (package.get("event_snapshot") or {}).get("current_structure")
    summary = str(top.get("summary") or "").strip() or f"当前更接近{label}叙事。"
    if current_structure:
        summary = f"{summary} 当前结构：{current_structure}。"
    evidence = _evidence_to_lines(top.get("evidence_events") or [])
    if not evidence:
        event_snapshot = package.get("event_snapshot") or {}
        recent_event = event_snapshot.get("recent_event_summary")
        if recent_event:
            evidence = [str(recent_event)]
    commentary = f"当前更接近{label}，这是基于最近结构事件与叙事候选的归纳结果。"
    return {
        "narrative_event_type": narrative_type,
        "phase": top.get("phase"),
        "strength": _safe_float(top.get("strength"), default=None),
        "confidence": min(0.95, max(_safe_float(top.get("confidence"), default=0.0) or 0.0, 0.55)),
        "title": NARRATIVE_TITLES.get(narrative_type, label),
        "summary": summary,
        "evidence": evidence[:5],
        "risks": list(NARRATIVE_RISKS.get(narrative_type, []))[:3],
        "next_focus": list(NARRATIVE_NEXT_FOCUS.get(narrative_type, []))[:3],
        "commentary": commentary,
        "provider": "heuristic",
    }


def _get_openai_settings(cfg, provider: str | None = None) -> dict:
    observe = (cfg.raw or {}).get("observe", {}) if cfg is not None else {}
    llm_cfg = observe.get("narrative_llm", {}) if isinstance(observe, dict) else {}
    openai_cfg = llm_cfg.get("openai_compatible", {}) if isinstance(llm_cfg, dict) else {}
    selected = provider or observe.get("narrative_provider") or "heuristic"
    return {
        "provider": selected,
        "base_url": openai_cfg.get("base_url") or "http://127.0.0.1:8000/v1",
        "model": openai_cfg.get("model") or "Qwen/Qwen2.5-7B-Instruct",
        "api_key_env": openai_cfg.get("api_key_env") or "OPENAI_API_KEY",
        "api_key": openai_cfg.get("api_key"),
        "timeout": int(openai_cfg.get("timeout", 60)),
        "temperature": float(openai_cfg.get("temperature", 0.2)),
        "max_tokens": int(openai_cfg.get("max_tokens", 900)),
        "fallback_to_heuristic": bool(openai_cfg.get("fallback_to_heuristic", True)),
        "save_raw_response": bool(openai_cfg.get("save_raw_response", True)),
    }


def _build_system_prompt() -> str:
    allowed = ", ".join(ALLOWED_NARRATIVE_TYPES)
    return (
        "你是A股研究系统中的叙事事件分析器。"
        "只能基于输入中的结构化证据做判断，不得发明不存在的K线形态或市场背景。"
        f" narrative_event_type 必须从这些值里选择: {allowed}。"
        " 必须只返回一个JSON对象，不要输出额外解释。"
        " JSON字段必须包含: narrative_event_type, phase, strength, confidence, title, summary, evidence, risks, next_focus, commentary。"
        " 如果证据不足，请输出 narrative_event_type='none'。"
        " evidence/risks/next_focus 必须是字符串数组。"
    )


def _build_user_prompt(package: dict) -> str:
    compact = json.dumps(_make_json_safe(package), ensure_ascii=False, indent=2)
    return "请根据以下结构化输入生成正式叙事事件JSON：\n" + compact


class OpenAICompatibleNarrativeProvider:
    def __init__(self, cfg, provider_name: str | None = None) -> None:
        self.cfg = cfg
        self.settings = _get_openai_settings(cfg, provider_name)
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
        out_dir = Path(self.cfg.outputs_dir) / "narrative_llm_logs"
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = pd.Timestamp.now().strftime("%Y%m%d_%H%M%S_%f")
        path = out_dir / f"narrative_{stamp}.json"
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

    def analyze_candidate_package(self, package: dict) -> dict:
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
            raise RuntimeError(f"openai_compatible provider failed: {exc}") from exc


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


def _extract_json_from_text(text: str) -> dict:
    text = str(text or "").strip()
    if not text:
        raise ValueError("Empty provider content")
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.S)
    if fenced:
        text = fenced.group(1)
    try:
        return json.loads(text)
    except Exception:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            return json.loads(text[start:end + 1])
        raise


def analyze_narrative_with_llm(package: dict, provider=None, cfg=None) -> dict:
    if callable(provider):
        return parse_narrative_response(provider(package))
    if hasattr(provider, "analyze_candidate_package"):
        return parse_narrative_response(provider.analyze_candidate_package(package))

    provider_name = str(provider or (cfg.observe_settings().get("narrative_provider") if cfg is not None else "heuristic") or "heuristic")
    normalized = provider_name.lower().replace("-", "_")
    if normalized in {"heuristic", "rule", "local", "none"}:
        return parse_narrative_response(_heuristic_narrative(package))
    if normalized in {"openai_compatible", "openai", "vllm"}:
        settings = _get_openai_settings(cfg, provider_name)
        try:
            analyzer = OpenAICompatibleNarrativeProvider(cfg, provider_name)
            result = parse_narrative_response(analyzer.analyze_candidate_package(package))
            result["provider"] = provider_name
            result["source_model"] = settings.get("model")
            return result
        except Exception as exc:
            LOGGER.warning("Narrative provider %s failed: %s", provider_name, exc)
            if settings.get("fallback_to_heuristic", True):
                fallback = parse_narrative_response(_heuristic_narrative(package))
                fallback["provider"] = f"heuristic_fallback({provider_name})"
                fallback["source_model"] = settings.get("model")
                fallback["commentary"] = ((fallback.get("commentary") or "") + f" Provider失败，已回退到heuristic：{exc}").strip()
                return fallback
            raise
    raise ValueError(f"Unsupported narrative provider: {provider_name!r}")


def parse_narrative_response(data: dict) -> dict:
    data = data or {}
    evidence = data.get("evidence")
    risks = data.get("risks")
    next_focus = data.get("next_focus")
    narrative_type = str(data.get("narrative_event_type") or "none")
    if narrative_type not in ALLOWED_NARRATIVE_TYPES:
        narrative_type = "none"
    return {
        "narrative_event_type": narrative_type,
        "phase": data.get("phase"),
        "strength": _safe_float(data.get("strength"), default=None),
        "confidence": _safe_float(data.get("confidence"), default=None),
        "title": str(data.get("title") or NARRATIVE_TITLES.get(narrative_type, "")),
        "summary": data.get("summary"),
        "evidence": evidence if isinstance(evidence, list) else ([evidence] if evidence else []),
        "risks": risks if isinstance(risks, list) else ([risks] if risks else []),
        "next_focus": next_focus if isinstance(next_focus, list) else ([next_focus] if next_focus else []),
        "commentary": data.get("commentary"),
        "provider": data.get("provider"),
        "source_model": data.get("source_model"),
    }
