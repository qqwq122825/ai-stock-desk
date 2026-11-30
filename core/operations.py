"""运行故障状态和微信告警；不参与交易判断，不包含密钥/请求地址。"""
import threading
import time

from .model_errors import ModelOutputError

_lock = threading.Lock()
_state = {}
_sent = {}
COOLDOWN = 1800


def failure(source, error):
    code = getattr(error, "code", None)
    reason = ("模型接口已返回内容，但格式无效（JSON 或字段类型不符合约定）；请检查模型输出格式"
              if isinstance(error, ModelOutputError) and source in ("decision", "committee") else
              "模型接口返回 402：余额/额度不足，请检查当前 API 账户" if code == 402 else
              "模型认证失败，请检查 API Key" if code in (401, 403) else
              "请求失败（%s），请检查服务日志或行情源" % type(error).__name__)
    now = time.time()
    kind = "market_error" if source == "market" else "system" if source == "monitor" else "llm_error"
    with _lock:
        _state[source] = {"ok": False, "at": now, "code": code, "message": reason}
        key = (source, code, type(error).__name__)
        if now - _sent.get(key, 0) < COOLDOWN:
            return
        _sent[key] = now

    def send():
        from . import notify
        try:
            label = {"market": "行情数据", "monitor": "监控循环"}.get(source, "AI/委员会")
            ok, _ = notify.send("系统故障：%s" % label,
                                reason + "。监控进程存活不代表 AI 已成功决策；相同故障每 30 分钟最多提醒一次。",
                                kind=kind)
            if not ok:
                with _lock:
                    _sent.pop(key, None)
        except Exception:
            with _lock:
                _sent.pop(key, None)
    threading.Thread(target=send, daemon=True, name="fault-notify").start()


def success(source):
    with _lock:
        _state[source] = {"ok": True, "at": time.time(), "code": None, "message": "最近一次调用成功"}


def status():
    with _lock:
        return {k: dict(v) for k, v in _state.items()}
