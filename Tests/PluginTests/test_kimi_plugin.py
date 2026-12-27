"""Tests for kimi-usage-plugin.py — run with: python3 -m unittest discover -s Tests/PluginTests"""

import importlib.util
import json
import sys
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch

PLUGIN_PATH = Path(__file__).parent.parent.parent / "Resources" / "BundledPlugins" / "kimi-usage-plugin.py"


def load_plugin():
    plugin_dir = str(PLUGIN_PATH.parent)
    if plugin_dir not in sys.path:
        sys.path.insert(0, plugin_dir)
    spec = importlib.util.spec_from_file_location("kimi_plugin", PLUGIN_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


plugin = load_plugin()

# 当前 /usages 响应的 usages 每项只有 0…1 的 used_ratio 与可选 reset_time；保留旧版 user.membership 以验证其被忽略。
FAKE_USAGE = {
    "user": {
        "userId": "test-user",
        "membership": {"level": "LEVEL_INTERMEDIATE"},
    },
    "usages": {
        "limit_5h": {"used_ratio": 0.01, "reset_time": "2026-07-17T19:16:52Z"},
        "limit_7d": {"used_ratio": 0.5, "reset_time": "2026-07-24T14:16:52Z"},
        "limit_month_total": {"used_ratio": 0.6, "reset_time": "2026-08-01T00:00:00Z"},
        "limit_month_code": {"used_ratio": 0.95},
    },
}


def run_main(argv_extra=None, fake_response=None):
    """Run plugin main() with given argv, optionally patching fetch_usage, return parsed stdout JSON."""
    argv = ["kimi-usage-plugin.py"] + (argv_extra or [])
    with patch("sys.argv", argv):
        with patch("sys.stdout", new_callable=StringIO) as mock_out:
            if fake_response is not None:
                with patch.object(plugin, "fetch_usage", return_value=fake_response):
                    try:
                        plugin.main()
                    except SystemExit:
                        pass
            else:
                try:
                    plugin.main()
                except SystemExit:
                    pass
            return json.loads(mock_out.getvalue())


def translate():
    return plugin.make_translator(plugin.TRANSLATIONS)


class TestParseResetTime(unittest.TestCase):
    def test_z_suffix_kept(self):
        self.assertEqual(plugin.parse_reset_time("2026-07-24T14:16:52Z"), "2026-07-24T14:16:52Z")

    def test_explicit_offset_kept(self):
        self.assertEqual(
            plugin.parse_reset_time("2026-07-24T22:16:52+08:00"),
            "2026-07-24T22:16:52+08:00",
        )

    def test_naive_timestamp_omitted(self):
        # Naive timestamps have no verified timezone; they must be omitted
        # rather than passed through (Core would reject the whole output).
        self.assertIsNone(plugin.parse_reset_time("2026-07-24T14:16:52"))

    def test_invalid_and_empty_values_omitted(self):
        for value in ("not-a-time", "", None, 123, {}):
            self.assertIsNone(plugin.parse_reset_time(value), repr(value))

    def test_bad_reset_time_does_not_break_other_items(self):
        payload = {"usages": {
            "limit_5h": {"used_ratio": 0.01, "reset_time": "2026-07-17T19:16:52"},
            "limit_month_total": {"used_ratio": 0.6, "reset_time": "2026-08-01T00:00:00Z"},
        }}
        items = plugin.build_items(payload, "zh-Hans", translate())
        window = next(item for item in items if item["id"] == "kimi-5h")
        monthly = next(item for item in items if item["id"] == "kimi-month-total")
        self.assertIsNone(window["resetAt"])
        self.assertEqual(window["used"], 1)
        self.assertEqual(monthly["resetAt"], "2026-08-01T00:00:00Z")


class TestErrorFormat(unittest.TestCase):
    """Error output must use {"error": "message"} format with no items."""

    def test_missing_api_key_outputs_error_field_not_items(self):
        output = run_main([])
        self.assertIn("error", output)
        self.assertNotIn("items", output)

    def test_missing_api_key_exits_zero(self):
        with patch("sys.argv", ["kimi-usage-plugin.py"]):
            with patch("sys.stdout", new_callable=StringIO):
                try:
                    plugin.main()
                    exit_code = 0
                except SystemExit as e:
                    exit_code = e.code or 0
        self.assertEqual(exit_code, 0)

    def test_empty_payload_outputs_no_quota_error(self):
        output = run_main(["--usageboard-param", "API_KEY=fake"], fake_response={})
        self.assertIn("error", output)
        self.assertNotIn("items", output)

    def test_usages_without_valid_ratio_outputs_no_quota_error(self):
        # used_ratio 缺失或非法的条目被省略；全部省略时按无配额数据处理，而不是输出成功的空列表。
        payload = {"usages": {"limit_5h": {"reset_time": "2026-07-17T19:16:52Z"},
                              "limit_month_total": {"used_ratio": "abc"}}}
        output = run_main(["--usageboard-param", "API_KEY=fake"], fake_response=payload)
        self.assertIn("error", output)
        self.assertNotIn("items", output)


class TestUsedRatio(unittest.TestCase):
    """used_ratio 是 0…1 比例；缺失或非法时返回 None 以省略条目，真实的 0 保持有效。"""

    def test_zero_is_valid(self):
        self.assertEqual(plugin.used_ratio(0), 0)
        self.assertEqual(plugin.used_ratio("0"), 0)

    def test_accepts_numbers_and_numeric_strings(self):
        self.assertEqual(plugin.used_ratio(0.25), 0.25)
        self.assertEqual(plugin.used_ratio("0.25"), 0.25)

    def test_missing_or_invalid_returns_none(self):
        for value in (None, "abc", "", {}, [], float("nan"), float("inf"), "nan", "-inf"):
            self.assertIsNone(plugin.used_ratio(value), repr(value))

    def test_clamps_to_unit_interval(self):
        self.assertEqual(plugin.used_ratio(-0.5), 0)
        self.assertEqual(plugin.used_ratio(1.5), 1)


class TestBuildItems(unittest.TestCase):
    """build_items 把 usages 的三项比例按展示顺序转为百分制项目。"""

    def test_parses_three_usages_in_order(self):
        items = plugin.build_items(FAKE_USAGE, "zh-Hans", translate())
        self.assertEqual([item["id"] for item in items],
                         ["kimi-5h", "kimi-month-total", "kimi-month-code"])
        self.assertEqual([item["name"] for item in items],
                         ["5 小时用量", "月总用量", "月 Code 用量"])

        window, month_total, month_code = items
        # used_ratio 0.01 → 1%：normal，blue
        self.assertEqual(window["used"], 1)
        self.assertEqual(window["resetAt"], "2026-07-17T19:16:52Z")
        self.assertEqual(window["status"], "normal")
        self.assertEqual(window["color"], "blue")

        # used_ratio 0.6 → 60%：normal，yellow
        self.assertEqual(month_total["used"], 60)
        self.assertEqual(month_total["resetAt"], "2026-08-01T00:00:00Z")
        self.assertEqual(month_total["status"], "normal")
        self.assertEqual(month_total["color"], "yellow")

        # used_ratio 0.95 → 95%：critical，red；未提供 reset_time 时省略
        self.assertEqual(month_code["used"], 95)
        self.assertIsNone(month_code["resetAt"])
        self.assertEqual(month_code["status"], "critical")
        self.assertEqual(month_code["color"], "red")

        for item in items:
            self.assertEqual(item["limit"], 100)
            self.assertEqual(item["displayStyle"], "percent")

    def test_english_labels(self):
        items = plugin.build_items(FAKE_USAGE, "en", translate())
        self.assertEqual([item["name"] for item in items],
                         ["5-hour usage", "Monthly total usage", "Monthly Code usage"])

    def test_ignores_limit_7d(self):
        # 响应中的 limit_7d 不在展示范围内。
        payload = {"usages": {"limit_7d": {"used_ratio": 0.5}}}
        self.assertEqual(plugin.build_items(payload, "zh-Hans", translate()), [])

    def test_ignores_legacy_limits_and_usage_fields(self):
        # 旧版 limits/usage 结构不再读取，不与新结构混用，也不作为回退。
        payload = {
            "limits": [{"window": {"duration": 300, "timeUnit": "TIME_UNIT_MINUTE"},
                        "detail": {"limit": "100", "used": "1", "remaining": "99"}}],
            "usage": {"limit": "100", "remaining": "40"},
        }
        self.assertEqual(plugin.build_items(payload, "zh-Hans", translate()), [])

    def test_skips_entries_without_valid_ratio(self):
        # used_ratio 缺失或非法的条目被省略；真实的 0 是有效用量，必须保留。
        payload = {"usages": {
            "limit_5h": {"used_ratio": 0},
            "limit_month_total": {"reset_time": "2026-08-01T00:00:00Z"},
            "limit_month_code": {"used_ratio": "abc"},
        }}
        items = plugin.build_items(payload, "zh-Hans", translate())
        self.assertEqual([item["id"] for item in items], ["kimi-5h"])
        self.assertEqual(items[0]["used"], 0)
        self.assertEqual(items[0]["status"], "normal")

    def test_null_ratio_skips_entry(self):
        payload = {"usages": {"limit_5h": {"used_ratio": None}}}
        self.assertEqual(plugin.build_items(payload, "zh-Hans", translate()), [])

    def test_clamps_ratio_to_percent_bounds(self):
        # 超出 0…1 的比例钳制到 0%/100%，使插件计算的 status/color 与 Core 钳制后的进度一致。
        payload = {"usages": {"limit_5h": {"used_ratio": -0.2},
                              "limit_month_total": {"used_ratio": 1.2}}}
        low, high = plugin.build_items(payload, "zh-Hans", translate())
        self.assertEqual((low["used"], low["status"], low["color"]), (0, "normal", "blue"))
        self.assertEqual((high["used"], high["status"], high["color"]), (100, "critical", "red"))

    def test_accepts_numeric_string_ratio(self):
        payload = {"usages": {"limit_month_code": {"used_ratio": "0.83"}}}
        items = plugin.build_items(payload, "zh-Hans", translate())
        self.assertEqual(items[0]["used"], 83)
        self.assertEqual(items[0]["status"], "warning")
        self.assertEqual(items[0]["color"], "orange")

    def test_missing_or_malformed_usages(self):
        for payload in ({}, {"usages": None}, {"usages": []}, {"usages": "x"},
                        {"usages": {"limit_5h": "0.5", "limit_month_total": None}}):
            self.assertEqual(plugin.build_items(payload, "zh-Hans", translate()), [], repr(payload))


class TestMainFlow(unittest.TestCase):
    """main() with patched fetch_usage produces success payload and resolves badge."""

    def test_success_output_has_schema_version_and_badge(self):
        output = run_main(["--usageboard-param", "API_KEY=fake",
                           "--usageboard-param", "PLAN=Pro"], fake_response=FAKE_USAGE)
        self.assertIn("schemaVersion", output)
        self.assertEqual(output["badge"], "Pro")
        self.assertEqual(output["badgeColor"], "blue")
        self.assertEqual(len(output["items"]), 3)

    def test_configured_plans_set_badge_with_existing_colors(self):
        # FAKE_USAGE 携带旧版 user.membership 字段，验证响应中的会员等级被完全忽略。
        for plan, color in [("Go", "gray"), ("Plus", "indigo"),
                            ("Pro", "blue"), ("Max", "orange")]:
            with self.subTest(plan=plan):
                output = run_main(["--usageboard-param", "API_KEY=fake",
                                   "--usageboard-param", f"PLAN={plan}"], fake_response=FAKE_USAGE)
                self.assertEqual(output["badge"], plan)
                self.assertEqual(output["badgeColor"], color)
                self.assertEqual(len(output["items"]), 3)

    def test_invalid_configured_plan_omits_badge(self):
        # 旧版套餐名（Andante/Adagio 等）与未知值均视为无效，直接省略徽标。
        for plan in ["", "unknown", "Andante", "Adagio"]:
            output = run_main(["--usageboard-param", "API_KEY=fake",
                               "--usageboard-param", f"PLAN={plan}"], fake_response=FAKE_USAGE)
            self.assertNotIn("badge", output)
            self.assertNotIn("badgeColor", output)

    def test_plan_metadata_exposes_four_choices_in_scanned_header(self):
        lines = PLUGIN_PATH.read_text().splitlines()[:80]
        start = lines.index("# UsageBoardPlugin:")
        end = lines.index("# /UsageBoardPlugin")
        metadata = json.loads("\n".join(line[2:] for line in lines[start + 1:end]))
        plan = metadata["parameters"][0]
        self.assertEqual(plan["name"], "PLAN")
        self.assertEqual(plan["type"], "choice")
        self.assertEqual(plan["defaultValue"], "Go")
        self.assertEqual([o["value"] for o in plan["options"]],
                         ["Go", "Plus", "Pro", "Max"])
        self.assertEqual(metadata["parameters"][1]["name"], "API_KEY")

    def test_response_membership_level_is_ignored(self):
        # 旧版响应即使携带有效 user.membership.level 也不再产生徽标，套餐仅来自手动配置。
        output = run_main(["--usageboard-param", "API_KEY=fake"], fake_response=FAKE_USAGE)
        self.assertEqual(len(output["items"]), 3)
        self.assertNotIn("badge", output)
        self.assertNotIn("badgeColor", output)

    def test_current_usage_response_without_user_keeps_quotas_without_guessing_plan(self):
        payload = dict(FAKE_USAGE)
        del payload["user"]
        payload["booster_wallet"] = {"balance": {"subscriptionId": "not-a-plan"}}
        output = run_main(["--usageboard-param", "API_KEY=fake"], fake_response=payload)
        self.assertEqual(len(output["items"]), 3)
        self.assertNotIn("badge", output)
        self.assertNotIn("badgeColor", output)


if __name__ == "__main__":
    unittest.main()
