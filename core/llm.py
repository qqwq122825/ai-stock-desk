"""可选：内置大模型（OpenAI 兼容接口：DeepSeek / 通义千问 / Kimi / 本地 Ollama 等）。

用途：盘中规则/策略异动时，程序主动把上下文发给大模型调研并决策（不用等10分钟定时器）。
不配置 key 则完全不启用，只走外部定时 AI。

  DeepSeek:  base_url=https://api.deepseek.com                          model=deepseek-flash（V4.1-Flash）/ deepseek-v4-pro
  通义千问:   base_url=https://dashscope.aliyuncs.com/compatible-mode/v1  model=qwen-plus
"""
import json
import logging
import math
import os
import re
import threading
import time
import urllib.request
import urllib.error
import urllib.parse

from . import agent, market, llm_usage
from .config import BASE_DIR, load_config
from .model_errors import ModelOutputError

log = logging.getLogger("llm")
_lock = threading.Lock()
_last_call = {"ts": 0}
_test_lock = threading.Lock()


def test_connection(*, committee_only=False):
    """只验证已保存的模型凭据，不构造行情上下文、不生成或执行交易决策。"""
    if not _test_lock.acquire(blocking=False):
        return {"ok": False, "message": "已有连接测试在运行，请稍后再试", "results": []}
    try:
        cfg = load_config()["ai"]
        if not cfg.get("llm_api_key"):
            return {"ok": False, "message": "未保存 API Key，请先保存后测试", "results": []}
        url = cfg.get("llm_base_url", "").strip().rstrip("/")
        try:
            parsed = urllib.parse.urlsplit(url)
        except ValueError:
            return {"ok": False, "message": "API Base URL 无效，请检查设置", "results": []}
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            return {"ok": False, "message": "API Base URL 无效，请检查设置", "results": []}

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None  # 不把 API Key 转发给重定向地址

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        results = []
        committee_model = cfg.get("committee_model") or cfg.get("llm_model")
        models = [committee_model] if committee_only else [cfg.get("llm_model"), committee_model]
        for model in dict.fromkeys(models):
            started = time.monotonic()
            result = {"model": llm_usage.model_label(model, cfg.get("llm_api_key")), "ok": False, "code": None}
            usage = None
            try:
                payload = {"model": model, "messages": [{"role": "user", "content": "Reply OK only. Connection test, no trading."}],
                           "max_tokens": 32, "stream": False}
                req = urllib.request.Request(url + "/chat/completions", data=json.dumps(payload).encode(),
                                             headers={"Content-Type": "application/json", "Authorization": "Bearer " + cfg["llm_api_key"]})
                with opener.open(req, timeout=10) as response:
                    result["code"] = response.status
                    data = json.loads(response.read(65536).decode("utf-8"))
                usage = data.get("usage")
                message = data["choices"][0]["message"]
                if not isinstance(message, dict) or not any(isinstance(message.get(k), str) and message[k].strip()
                                                           for k in ("content", "reasoning_content")):
                    raise ValueError("No model response")
                result.update(ok=True, message="已接通，模型已响应")
            except urllib.error.HTTPError as exc:
                result["code"] = exc.code
                result["message"] = ({401: "API Key 无效或已失效", 403: "当前 Key 无权访问此模型",
                                      402: "当前 API 账户余额/额度不足", 404: "接口路径或模型名不存在",
                                      429: "请求限流或额度限制，请稍后重试"}.get(exc.code)
                                     or ("接口重定向已阻止，请填写最终 API 地址" if 300 <= exc.code < 400
                                         else "模型服务返回 HTTP %s" % exc.code))
                exc.close()
            except (TimeoutError, urllib.error.URLError, OSError):
                result["message"] = "连接超时或网络不可达，请检查模型接口"
            except Exception:
                result["message"] = "接口已响应但返回格式异常，请检查模型兼容性"
            result["ms"] = round((time.monotonic() - started) * 1000)
            _record_usage(source="connection_test", model=result["model"], ok=result["ok"], status=result["code"],
                          duration_ms=result["ms"], usage=usage)
            results.append(result)
        ok = all(r["ok"] for r in results)
        return {"ok": ok, "message": ("委员会模型已接通" if committee_only else "全部模型已接通（仅连接测试，未执行交易）") if ok else "连接测试未全部通过，请查看各模型结果",
                "tested_at": market.now().strftime("%Y-%m-%d %H:%M:%S"), "results": results}
    finally:
        _test_lock.release()


def _prompt():
    path = os.path.join(BASE_DIR, "AGENT_PROMPT.md")
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return "你是A股交易决策助手，只输出 JSON 决策。"


def _record_usage(*, api_key=None, **fields):
    try:
        fields["model"] = llm_usage.model_label(fields.get("model"), api_key)
        llm_usage.record(**fields)
    except Exception:
        pass  # Metering must never alter a model result, even if its implementation fails.


def chat(messages, cfg, json_mode=True):
    body = {"model": cfg["llm_model"], "messages": messages, "temperature": 0.3}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    req = urllib.request.Request(cfg["llm_base_url"].rstrip("/") + "/chat/completions",
                                 data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + cfg["llm_api_key"]})
    started = time.monotonic()
    ok, status, usage = False, None, None
    try:
        with urllib.request.urlopen(req, timeout=cfg.get("llm_timeout_sec", 120)) as r:
            status = getattr(r, "status", None)
            raw = r.read()  # I/O errors retain their original category.
        try:
            data = json.loads(raw.decode("utf-8"))
            usage = data.get("usage") if isinstance(data, dict) else None
            choices = data["choices"]
            if not isinstance(choices, list):
                raise ValueError
            content = choices[0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError
        except (ValueError, KeyError, IndexError, TypeError, RecursionError):
            raise ModelOutputError("模型接口响应不是有效的文本消息") from None
        ok = True
        return content
    except urllib.error.HTTPError as exc:
        status = exc.code
        raise
    finally:
        _record_usage(source=cfg.get("_usage_source", "unclassified"),
                      model=cfg.get("llm_model"), api_key=cfg.get("llm_api_key"),
                      ok=ok, status=status, duration_ms=(time.monotonic()-started)*1000, usage=usage)


def parse_json(text):
    """只接受一个完整 JSON 对象，不从正文、数组或截断的回复中提取指令。"""
    if not isinstance(text, str):
        raise ModelOutputError("模型输出必须是 JSON 对象文本")
    text = text.strip().removeprefix("\ufeff").strip()
    m = re.fullmatch(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S | re.I)
    if m:
        text = m.group(1)

    def unique(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError
            out[key] = value
        return out

    def finite(s):
        number = float(s)
        if not math.isfinite(number):
            raise ValueError
        return number

    try:
        obj = json.loads(text, object_pairs_hook=unique, parse_float=finite, parse_constant=finite)
        if not isinstance(obj, dict):
            raise ValueError
        return obj
    except (ValueError, RecursionError, OverflowError):
        raise ModelOutputError("模型回复不是唯一、完整且有效的 JSON 对象") from None


def enabled():
    c = load_config()["ai"]
    return bool(c.get("llm_enabled") and c.get("llm_api_key"))


def decide(trigger="manual", focus=None):
    """同步调用一次大模型并执行决策。返回 results。"""
    with _lock:
        return _decide_locked(trigger, focus)


def last_decision_started():
    """最近一次实际开始构造完整决策的时间；不含未派发的定时检查。"""
    return _last_call.get("ts", 0)


def _decide_locked(trigger, focus):
    cfg = dict(load_config()["ai"], _usage_source="decision")
    if not enabled():
        raise RuntimeError("内置大模型未启用（设置里填 llm_api_key 并打开 llm_enabled）")
    _last_call["ts"] = time.time()
    timed = isinstance(trigger, str) and re.fullmatch(r"内置定时\(\d+分钟\)", trigger)
    ctx = agent.build_context(session_recheck=True) if timed else agent.build_context()
    extra = {k: ctx[k] for k in ("session_recheck", "balance_recheck", "observation_recheck") if timed and ctx.get(k)}
    user = ("【你是程序内置模型：不能运行命令，所有数据都在下面的上下文里。买入未经委员会的股票时，"
            "系统会自动为它召开内置投研委员会，通过后才可能执行；观察池复核本轮仅送审，不成交。】\n"
            "大盘状态、情绪阶段、仓位上限一律以本次上下文里的 market_regime / emotion 为准，"
            "不要沿用 recent_decisions 里你以前写的结论（行情会变）。\n"
            "触发原因：%s\n%s\n\n当前上下文 JSON：\n%s\n\n请只输出一个决策 JSON 对象。"
            % (trigger, ("重点关注：%s" % focus) if focus else "",
               json.dumps(ctx, ensure_ascii=False, default=str)))
    from . import operations
    try:
        text = chat([{"role": "system", "content": _prompt()}, {"role": "user", "content": user}], cfg)
        dec = parse_json(text)
        result = agent.apply_decision(dec, agent="llm:" + cfg["llm_model"], trigger=trigger, **extra)
    except Exception as exc:
        operations.failure("decision", exc)
        raise
    operations.success("decision")
    return result


def decide_async(trigger, focus=None, force=False):
    """先占用唯一决策槽位，再开线程；定时任务只跳过异动冷却，不排队。"""
    if not enabled() or not _lock.acquire(blocking=False):
        return False

    def _run():
        try:
            res = _decide_locked(trigger, focus)
            log.info("大模型决策完成 #%s", res.get("decision_id"))
        except Exception as e:
            log.error("大模型决策失败: %s", e)
            from . import operations
            operations.failure("decision", e)
        finally:
            _lock.release()

    try:
        if not force:
            cooldown = load_config()["ai"].get("llm_alert_cooldown_min", 10) * 60
            if time.time() - last_decision_started() < cooldown:
                _lock.release()
                return False
        threading.Thread(target=_run, daemon=True).start()
        return True
    except Exception:
        _lock.release()
        raise
