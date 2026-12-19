"""离线验证健康报告：只用隔离消息表和模拟的本机绑定状态。"""
import copy
import json
import time
from unittest.mock import patch

from test_core import Base, config, db
from core import health, wechat_bot


class TestNotifyHealth(Base):
    def setUp(self):
        super().setUp()
        self.cfg = copy.deepcopy(config.DEFAULTS)
        self.state = {"bound": True, "session_left_hours": 10, "last_error": "PRIVATE",
                      "login": {"message": "PRIVATE"}, "pushes_used": 1, "max_push": 9}

    def record(self, channels, ok):
        db.run("INSERT INTO messages(ts,title,content,channels,ok) VALUES(?,?,?,?,?)",
               (time.time(), "PRIVATE", "PRIVATE", channels, ok))

    def report(self):
        with patch.object(health, "load_config", return_value=self.cfg), \
             patch.object(wechat_bot, "status", return_value=self.state), \
             patch.object(wechat_bot, "push") as push:
            report = health.report()
            push.assert_not_called()
        result = report["notify"], "；".join(report["issues"])
        self.assertNotIn("PRIVATE", json.dumps(result, ensure_ascii=False))
        return result

    def test_opted_out_and_bound_bot_only(self):
        self.record("按设置不推送（模拟盘·收盘总结）", 0)
        self.record("clawbot:该分类未勾选机器人推送", 0)
        self.record("clawbot:ok(1/9)", 1)
        stats, issues = self.report()
        self.assertTrue(stats["configured"])
        self.assertEqual([stats[k] for k in ("sent", "delivered", "skipped", "failed")], [3, 1, 2, 0])
        self.assertNotIn("推送失败", issues)
        self.assertNotIn("未配置", issues)

    def test_expired_fallback_is_not_primary_success_or_total_failure(self):
        self.state["session_left_hours"] = 0
        self.cfg["notify"]["pushplus_token"] = "PRIVATE"
        self.record("clawbot:会话过期（24 小时没说话）; pushplus:ok", 1)
        self.record("clawbot:ok(1/9); pushplus:ok", 1)
        self.record("clawbot:该分类未勾选机器人推送; pushplus:ok", 1)
        stats, issues = self.report()
        self.assertEqual(stats["clawbot"], {"state": "expired", "failed": 1, "expired": 1, "fallback": 1})
        self.assertEqual((stats["delivered"], stats["failed"]), (3, 0))
        self.assertIn("ClawBot 会话过期", issues)
        self.assertIn("备用通道成功 1 次", issues)
        self.assertNotIn("推送失败", issues)

    def test_real_failure_and_successful_backup_are_separate(self):
        self.cfg["notify"]["serverchan_key"] = "PRIVATE"
        self.record("clawbot:发送失败 PRIVATE; serverchan:err PRIVATE", 0)
        self.record("clawbot:主动消息额度用完（9 条）; serverchan:ok", 1)
        self.record("未配置推送渠道（仅记录）", 0)
        stats, issues = self.report()
        self.assertEqual(stats["clawbot"]["failed"], 2)
        self.assertEqual(stats["clawbot"]["fallback"], 1)
        self.assertEqual((stats["record_only"], stats["failed"]), (1, 1))
        self.assertIn("推送失败 1 次", issues)

    def test_disabled_bot_not_a_configured_channel(self):
        self.cfg["wechat_bot"]["enabled"] = False
        stats, issues = self.report()
        self.assertFalse(stats["configured"])
        self.assertIn("微信推送未配置", issues)
