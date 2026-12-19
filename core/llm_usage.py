"""模型调用用量账本：仅追加元数据，不存提示词、响应正文、密钥或接口地址。

供应商未返回的 usage 记为 None，不能当成 0 费用。写入失败只影响统计，
绝不改变模型返回值、交易判断或重试行为。
"""
import json
import logging
import math
import os
import re
import threading
import time

from .config import DATA_DIR

log = logging.getLogger("llm_usage")
PATH = os.path.join(DATA_DIR, "llm_usage.jsonl")
_lock = threading.Lock()
TOKEN_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens", "cache_hit_tokens",
              "cache_miss_tokens", "reasoning_tokens")
_roles = ("technical", "capital", "news", "fundamental", "sentiment", "bull", "bear",
          "research_manager", "trader", "risk", "pm")
_sources = {"decision", "wechat", "connection_test", "unclassified", "committee",
            "observation:technical", "observation:bear"} | {
    "committee:" + role for role in _roles}


def _number(value):
    return value if type(value) is int and 0 <= value <= (1 << 53) - 1 else None


def _usage(usage):
    u = usage if isinstance(usage, dict) else {}
    pd = u.get("prompt_tokens_details") or {}
    cd = u.get("completion_tokens_details") or {}
    pd = pd if isinstance(pd, dict) else {}
    cd = cd if isinstance(cd, dict) else {}
    hit = u.get("prompt_cache_hit_tokens")
    if hit is None:
        hit = pd.get("cached_tokens")
    return {"prompt_tokens": _number(u.get("prompt_tokens")),
            "completion_tokens": _number(u.get("completion_tokens")),
            "total_tokens": _number(u.get("total_tokens")),
            "cache_hit_tokens": _number(hit),
            "cache_miss_tokens": _number(u.get("prompt_cache_miss_tokens")),
            "reasoning_tokens": _number(cd.get("reasoning_tokens"))}


def model_label(value, api_key=None):
    """Clean the display label before logging or returning it, never modify the request."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,96}(?:/[A-Za-z0-9_.-]{1,96})?", value):
        return "unknown"
    key = api_key.strip() if isinstance(api_key, str) else ""
    if key and (value == key or (len(key) >= 8 and key in value)):
        return "unknown"
    # Covers common provider key formats, even if a *different* key was pasted as the model ID.
    for part in value.lower().split("/"):
        if part.startswith(("sk-", "sk_", "hf_", "aiza", "ghp_", "github_pat_", "akia")):
            return "unknown"
    return value


def record(*, source, model, ok, status=None, duration_ms=0, usage=None):
    """Best-effort append; callers must not depend on metering to complete their work."""
    try:
        row = {"ts": time.time(), "source": source if source in _sources else "unclassified",
               "model": model_label(model), "ok": bool(ok),
               "status": status if type(status) is int and 100 <= status <= 599 else None,
               "duration_ms": max(0, round(duration_ms)) if type(duration_ms) in (int, float) and math.isfinite(duration_ms) else None,
               "usage": _usage(usage)}
        line = (json.dumps(row, ensure_ascii=True, separators=(",", ":")) + "\n").encode()
        with _lock:
            os.makedirs(os.path.dirname(PATH), exist_ok=True)
            fd = os.open(PATH, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.fchmod(fd, 0o600)
                if os.write(fd, line) != len(line):
                    raise OSError("partial metering write")
            finally:
                os.close(fd)
    except Exception as exc:
        # Exception text can contain a path or request; log only its class.
        log.warning("模型用量记录失败（%s），不影响原调用", type(exc).__name__)


def _bucket():
    return {"calls": 0, "successes": 0, "failures": 0, "known_usage_calls": 0,
            "unknown_usage_calls": 0, "token_totals": {k: None for k in TOKEN_KEYS},
            "known_token_calls": {k: 0 for k in TOKEN_KEYS}}


def _add(bucket, row):
    bucket["calls"] += 1
    bucket["successes" if row.get("ok") else "failures"] += 1
    usage = row.get("usage") if isinstance(row.get("usage"), dict) else {}
    known = False
    for key in TOKEN_KEYS:
        n = _number(usage.get(key))
        if n is not None:
            known = True
            bucket["token_totals"][key] = (bucket["token_totals"][key] or 0) + n
            bucket["known_token_calls"][key] += 1
    bucket["known_usage_calls" if known else "unknown_usage_calls"] += 1


def _tail(max_bytes):
    """同一上限和截行处理用于模型用量及收盘复查。"""
    with _lock, open(PATH, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        truncated = size > max_bytes
        start = max(0, size - max_bytes)
        handle.seek(max(0, start - 1))
        cut_first = start > 0 and handle.read(1) != b"\n"
        raw = handle.read(size - start)  # stable upper bound even during concurrent appends
        if cut_first:
            raw = raw.partition(b"\n")[2]
    return raw, truncated


def close_402(days, now):
    """全系统收盘窗口的 402 旁证，不按账户或标的归因，不推算余额。"""
    from .market import CN_TZ, datetime
    observed = {day: set() for day in days}
    if not observed:
        return observed, "unused"
    try:
        raw, partial = _tail(4_000_000)
    except OSError:
        return observed, "unavailable"
    if not raw:
        return observed, "unavailable"
    for line in raw.splitlines():
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or type(row.get("ts")) not in (int, float):
                raise ValueError
            ts = row["ts"]
            if (not 0 <= ts <= now or row.get("status") != 402 or row.get("ok") is not False):
                continue
            source = row.get("source")
            if source != "connection_test" and not (source in _sources and source.startswith("committee")):
                continue
            local = datetime.fromtimestamp(ts, CN_TZ)
            day = local.strftime("%Y%m%d")
            if day in observed and 1505 <= local.hour * 100 + local.minute < 1700:
                observed[day].add("probe" if source == "connection_test" else "committee")
        except (ValueError, TypeError, OverflowError, OSError, RecursionError):
            partial = True
    return observed, "partial" if partial else "read"


def summary(hours=24, max_bytes=8_000_000):
    """Read-only, bounded tail summary; truncation/malformed rows are explicit."""
    hours = min(8760, max(1, float(hours)))
    max_bytes = min(32_000_000, max(1024, int(max_bytes)))
    now = time.time()
    out = dict(_bucket(), hours=hours, generated_at=now, by_source={}, by_model={},
               truncated=False, malformed_lines=0, error=None, metering_available=False,
               note="仅统计已记录且供应商返回的 token；缺失为未知，不估算金额；连接成功不代表交易成功")
    try:
        raw, out["truncated"] = _tail(max_bytes)
        out["metering_available"] = True
    except FileNotFoundError:
        return out
    except Exception:
        out["error"] = "读取用量账本失败，统计不可用"
        return out
    for line in raw.splitlines():
        try:
            row = json.loads(line)
            ts = row.get("ts") if isinstance(row, dict) else None
            if type(ts) not in (int, float) or not 0 <= ts < (1 << 53):
                raise ValueError("invalid timestamp")
            if type(row.get("ok")) is not bool or not isinstance(row.get("usage", {}), dict):
                raise ValueError("invalid metering record")
            if not now - hours * 3600 <= ts <= now:
                continue
            source = row.get("source")
            source = source if source in _sources else "unclassified"
            model = model_label(row.get("model"))
            _add(out, row)
            _add(out["by_source"].setdefault(source, _bucket()), row)
            _add(out["by_model"].setdefault(model, _bucket()), row)
        except (ValueError, TypeError, OverflowError, RecursionError):
            out["malformed_lines"] += 1
    return out
