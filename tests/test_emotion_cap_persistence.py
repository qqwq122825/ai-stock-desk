"""情绪仓位上限跨日/重启回归测试；数据库和行情全部 mock。"""
import importlib.util
import json
import unittest
from unittest.mock import patch

import isolated_data  # Bind a private root before importing any core module.
from core import emotion


class EmotionCapPersistenceTest(unittest.TestCase):
    @staticmethod
    def rows(n=50):
        return [{"lbc": 1, "pct": 4, "industry": "fixture", "symbol": "sz000001",
                 "name": "fixture", "first_seal": 93000} for _ in range(n)]

    @staticmethod
    def record(stage="修复", dt=30, **extra):
        return dict(stage=stage, dt=dt, final=True, rule=emotion.RULE_V,
                    zt=50, zb=0, zb_rate=0, max_lb=1, yzt_avg_pct=2, themes=[], **extra)

    def read_saved(self, val, module=emotion):
        with patch.object(module.db, "one", return_value={"data": json.dumps(val)}), \
                patch.object(module.db, "run") as write, \
                patch.object(module, "sentiment", side_effect=AssertionError("不得刷新历史行情")):
            loaded = module._closing("20261127")
        write.assert_not_called()
        return loaded

    def intraday(self, base, dt=0, yzt_pct=2, module=emotion, unavailable=False):
        values = {"zt": self.rows(), "zb": [], "dt": [{}] * dt, "yzt": [{"pct": yzt_pct}]}
        side_effect = OSError("fixture unavailable") if unavailable else lambda kind, date: values[kind]
        with patch.object(module, "_prev_trade_date", return_value="20261127"), \
                patch.object(module, "_closing", return_value=base), \
                patch.object(module, "pool", side_effect=side_effect):
            return module._intraday("20261130", 1030)

    def test_computed_cap_is_saved_and_survives_restart_and_next_day(self):
        with patch.object(emotion.db, "one", return_value=None):
            value = emotion._compute("20261127", self.rows(), [], [{}] * 30, [{"pct": 2}])
        self.assertEqual((value["stage"], value["position_cap"]), ("修复", 0.15))
        with patch.object(emotion.db, "run") as write:
            emotion._save_day("20261127", value)
        saved = json.loads(write.call_args.args[1][1])
        self.assertEqual(saved["position_cap"], 0.15)
        # 独立加载模块代表进程重启；不能靠原进程的内存字段保住上限。
        spec = importlib.util.spec_from_file_location("core._emotion_restart_fixture", emotion.__file__)
        restarted = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(restarted)
        loaded = self.read_saved(saved, module=restarted)
        result = self.intraday(loaded, module=restarted)
        self.assertEqual((result["stage"], result["position_cap"]), ("修复", 0.15))

    def test_legacy_rows_restore_original_loss_limit_for_every_stage(self):
        for stage, stage_cap in emotion.STAGE_CAPS.items():
            for dt in (0, emotion.LOSS_DT - 1, emotion.LOSS_DT, emotion.FREEZE_DT - 1, emotion.FREEZE_DT):
                with self.subTest(stage=stage, dt=dt):
                    val = self.read_saved(self.record(stage, dt))
                    expected = min(stage_cap, emotion.STAGE_CAPS["冰点"]) if dt >= emotion.LOSS_DT else stage_cap
                    self.assertEqual(val["stage"], stage)
                    self.assertEqual(val["position_cap"], expected)

    def test_existing_stricter_cap_is_never_relaxed(self):
        for stage, stage_cap in emotion.STAGE_CAPS.items():
            for saved in (0.0, 0.05, stage_cap, 1.0):
                for dt in (0, 30):
                    with self.subTest(stage=stage, saved=saved, dt=dt):
                        val = self.read_saved(self.record(stage, dt, position_cap=saved))
                        expected = min(stage_cap, saved, 0.15 if dt >= emotion.LOSS_DT else 1.0)
                        self.assertEqual(val["position_cap"], expected)

    def test_legacy_cap_is_kept_when_today_has_no_limit_down(self):
        for stage, stage_cap in emotion.STAGE_CAPS.items():
            with self.subTest(stage=stage):
                result = self.intraday(self.record(stage, dt=30))
                self.assertEqual(result["position_cap"], min(stage_cap, 0.15))

    def test_live_stage_downgrade_cannot_raise_a_stricter_saved_cap(self):
        for stage in ("修复", "升温", "高潮"):
            with self.subTest(stage=stage):
                result = self.intraday(self.record(stage, dt=0, position_cap=0.05), dt=emotion.FREEZE_DT)
                self.assertEqual(result["stage"], "冰点")
                self.assertEqual(result["position_cap"], 0.05)

    def test_retreat_still_reduces_cap_to_zero(self):
        result = self.intraday(self.record("升温", dt=30, position_cap=0.15), yzt_pct=-1)
        self.assertEqual((result["stage"], result["position_cap"]), ("退潮", 0.0))

    def test_live_data_failure_keeps_previous_loss_cap(self):
        result = self.intraday(self.record("升温", dt=30), unavailable=True)
        self.assertEqual((result["stage"], result["position_cap"]), ("升温", 0.15))

    def test_existing_stage_thresholds_are_unchanged(self):
        self.assertEqual(emotion.RULE_V, 4)
        self.assertEqual((emotion.LOSS_DT, emotion.FREEZE_DT), (20, 50))
        self.assertEqual(emotion.STAGE_CAPS, {"冰点": 0.15, "退潮": 0.0, "修复": 0.5, "升温": 0.8, "高潮": 0.5})


if __name__ == "__main__":
    unittest.main()
