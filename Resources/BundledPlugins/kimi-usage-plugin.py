#!/usr/bin/env python3
# UsageBoardPlugin:
# {
#   "schemaVersion": 1,
#   "name": "Kimi",
#   "name@zh-Hans": "Kimi",
#   "name@en": "Kimi",
#   "icon": "icons/light/kimi.png",
#   "description": "查询 Kimi Code 用量",
#   "description@zh-Hans": "查询 Kimi Code 用量",
#   "description@en": "Query Kimi Code usage",
#   "parameters": [
#     {
#       "name": "PLAN",
#       "label": "Subscription Plan",
#       "label@zh-Hans": "订阅计划",
#       "label@en": "Subscription Plan",
#       "type": "choice",
#       "required": false,
#       "defaultValue": "Go",
#       "options": [
#         {"label": "Go", "value": "Go"},
#         {"label": "Plus", "value": "Plus"},
#         {"label": "Pro", "value": "Pro"},
#         {"label": "Max", "value": "Max"}
#       ]
#     },
#     {
#       "name": "API_KEY",
#       "label": "Api Key",
#       "label@zh-Hans": "Api Key",
#       "label@en": "API Key",
#       "type": "secret",
#       "required": true,
#       "placeholder": "Kimi Code API Key"
#     }
#   ]
# }
# /UsageBoardPlugin
"""UsageBoard plugin for Kimi Code quota usage."""

from __future__ import annotations

import math
import os
import sys
from datetime import datetime
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from _common import (  # noqa: E402
    app_language,
    color_for_pct,
    failure,
    fetch_json,
    make_translator,
    parse_usageboard_params,
    require_api_key,
    run_query,
    status_for_pct,
    success,
)


ENDPOINT = "https://api.kimi.com/coding/v1/usages"
# Kimi Code 用量端点面向其 CLI 客户端，保留与 @moonshot-ai/kimi-code 一致的 UA 以兼容服务端校验。
USER_AGENT = "kimi-code/0.27.0"

# Kimi Code 订阅计划 → 徽标颜色。用量 API 已不返回会员等级，套餐仅来自手动配置。
PLAN_BADGE_COLOR = {
    "Go": "gray",
    "Plus": "indigo",
    "Pro": "blue",
    "Max": "orange",
}

# usages 键 → (项目 id, 文案键)，按展示顺序排列。
USAGES = [
    ("limit_5h", "kimi-5h", "usage_5h"),
    ("limit_month_code", "kimi-month-code", "usage_month_code"),
    ("limit_month_total", "kimi-month-total", "usage_month_total"),
]

TRANSLATIONS = {
    "usage_5h":          {"zh-Hans": "5 小时用量",    "en": "5-hour usage"},
    "usage_month_total": {"zh-Hans": "月总用量",      "en": "Monthly total usage"},
    "usage_month_code":  {"zh-Hans": "月 Code 用量",  "en": "Monthly Code usage"},
    "no_quota_items": {"zh-Hans": "未获取到配额数据", "en": "No quota data found."},
}


def used_ratio(raw: Any) -> float | None:
    """Return a clamped 0…1 `used_ratio`, or None when absent or invalid so the entry is skipped (a real 0 is valid)."""
    if not isinstance(raw, (int, float, str)):
        return None
    try:
        ratio = float(raw)
    except (ValueError, OverflowError):
        return None
    if not math.isfinite(ratio):
        return None
    return min(max(ratio, 0.0), 1.0)


def parse_reset_time(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        # The timezone of naive API timestamps is unverified, and Core rejects
        # offset-less timestamps outright; omit rather than guess a timezone.
        return None
    return dt.isoformat().replace("+00:00", "Z")


def fetch_usage(api_key: str) -> dict[str, Any]:
    return fetch_json(ENDPOINT, headers={
        "Accept": "application/json",
        "Authorization": f"Bearer {api_key}",
        "User-Agent": USER_AGENT,
    }, timeout=10)


def build_items(payload: dict[str, Any], language: str, translate: Any) -> list[dict[str, Any]]:
    usages = payload.get("usages")
    if not isinstance(usages, dict):
        return []

    items: list[dict[str, Any]] = []
    for key, item_id, label_key in USAGES:
        entry = usages.get(key)
        if not isinstance(entry, dict):
            continue
        ratio = used_ratio(entry.get("used_ratio"))
        if ratio is None:
            continue
        # 响应只给出已用比例、没有绝对数值，按百分制输出；status/color 在插件内计算，故在此钳制。
        used = ratio * 100
        items.append({
            "id": item_id,
            "name": translate(language, label_key),
            "used": used,
            "limit": 100,
            "displayStyle": "percent",
            "resetAt": parse_reset_time(entry.get("reset_time")),
            "status": status_for_pct(used),
            "color": color_for_pct(used),
        })

    return items


def main() -> int:
    params = parse_usageboard_params(sys.argv[1:])
    language = app_language(params)
    translate = make_translator(TRANSLATIONS)

    api_key = require_api_key(params)
    if not api_key:
        return failure(translate(language, "missing_api_key"))

    payload = run_query(lambda: fetch_usage(api_key), translate, language)
    if payload is None:
        return 0

    try:
        items = build_items(payload, language, translate)
    except Exception:
        return failure(translate(language, "usage_parse_failed"))

    if not items:
        return failure(translate(language, "no_quota_items"))

    configured_plan = params.get("PLAN", "").strip()
    badge = configured_plan if configured_plan in PLAN_BADGE_COLOR else None
    return success(items, badge=badge, badgeColor=PLAN_BADGE_COLOR.get(badge))


if __name__ == "__main__":
    sys.exit(main())
