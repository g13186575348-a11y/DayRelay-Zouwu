#!/usr/bin/env python3
"""DayRelay·驺吾 — 快桥 agent CLI 层（百版推进 v1.0.1→v2.0.0）。

在现行 fastbridge（agent-client.sh / keepalive.sh / winssh-fast.sh）之上
新增的 Python 层：探活诊断、超时重试、批量校验、终端解析、请求构造、
响应解析、安全护栏、文件传输规划、保活自愈、CLI 汇总。
不修改现行脚本与隧道配置；status/doctor 只读本地状态，不触发重建。
用法: dayrelay.py --help | status --json | doctor | catalog | batch-validate <file>
"""
import base64, hashlib, json, math, os, re, socket, sys, time

VERSION = "2.0.0"
PORT = 28765
HOME = os.path.expanduser("~")
SOCK = os.path.join(HOME, ".ssh/cm/win")
TOKEN_FILE = os.path.join(HOME, ".ssh/chaiagent_token")
LOG = os.path.join(HOME, "workspace/fastbridge/keepalive.log")

# ── 1-10 隧道探活/诊断 ──────────────────────────────────────────────
def port_listening(port=PORT, host="127.0.0.1", timeout=0.5):  # r1
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False

def master_socket_state(path=SOCK):  # r2
    if not os.path.exists(path):
        return {"exists": False, "is_socket": False, "age_s": None}
    st = os.stat(path)
    import stat as _s
    return {"exists": True, "is_socket": _s.S_ISSOCK(st.st_mode),
            "age_s": round(time.time() - st.st_mtime, 1)}

def classify_ping(rc, body):  # r3 curl rc + body → 状态
    if rc == 28: return "timeout"
    if rc == 7: return "refused"
    if rc != 0: return f"curl_error_{rc}"
    try:
        d = json.loads(body)
    except (ValueError, TypeError):
        return "bad_json"
    if d.get("ok") is True: return "ok"
    if "token" in str(d.get("error", "")).lower(): return "unauth"
    return "agent_error"

def parse_service_state(text):  # r4 systemctl is-active 输出
    t = (text or "").strip()
    return {"active": t == "active", "state": t or "unknown"}

def parse_keepalive_log(text):  # r5 统计重建/恢复/失败
    lines = (text or "").splitlines()
    return {"lines": len(lines),
            "rebuilds": sum("rebuilding tunnel" in l for l in lines),
            "restored": sum("tunnel restored" in l for l in lines),
            "failed": sum("rebuild failed" in l for l in lines),
            "still_down": sum("still down" in l for l in lines),
            "last": lines[-1] if lines else None}

def tunnel_summary(listening, sock, ping_state):  # r6
    if ping_state == "ok": level = "healthy"
    elif listening and sock.get("exists"): level = "degraded"
    elif sock.get("exists"): level = "master_only"
    else: level = "down"
    return {"level": level, "listening": listening,
            "master": bool(sock.get("exists")), "ping": ping_state}

def latency_stats(samples_ms):  # r7
    s = sorted(samples_ms)
    if not s: return {"n": 0, "p50": None, "p95": None, "max": None}
    def pct(p): return s[min(len(s) - 1, math.ceil(p / 100 * len(s)) - 1)]
    return {"n": len(s), "p50": pct(50), "p95": pct(95), "max": s[-1],
            "mean": round(sum(s) / len(s), 1)}

def backoff_schedule(base=5, cap=120, tries=6):  # r8
    return [min(cap, base * 2 ** i) for i in range(tries)]

def rebuild_decision(ping_state, secs_since_last_rebuild, cooldown=30):  # r9
    if ping_state == "ok": return {"rebuild": False, "reason": "healthy"}
    if ping_state == "unauth": return {"rebuild": False, "reason": "token_mismatch_not_tunnel"}
    if secs_since_last_rebuild < cooldown:
        return {"rebuild": False, "reason": "cooldown",
                "wait_s": cooldown - secs_since_last_rebuild}
    return {"rebuild": True, "reason": ping_state}

def health_score(summary, log_stats):  # r10 0-100
    score = {"healthy": 100, "degraded": 55, "master_only": 30, "down": 0}[summary["level"]]
    if log_stats.get("failed", 0) > log_stats.get("restored", 0) and score > 0:
        score -= 15
    return max(0, score)

# ── 11-20 超时/重试 ─────────────────────────────────────────────────
OP_TIMEOUTS = {"ping": 25, "windows": 30, "shot": 60, "click": 30, "type": 30,
               "uia": 60, "batch": 120, "ps": 120, "term_run": 90}  # r11
def op_timeout(op): return OP_TIMEOUTS.get(op, 60)

def clamp_timeout(v, lo=1, hi=600):  # r12
    return max(lo, min(hi, int(v)))

IDEMPOTENT = {"ping", "windows", "shot", "uia", "term_state", "term_read"}  # r13
def retryable(op): return op in IDEMPOTENT

def backoff_jitter(attempt, base=1.0, cap=30.0, seed=0):  # r14 确定性抖动
    raw = min(cap, base * 2 ** attempt)
    frac = ((seed * 2654435761 + attempt * 40503) % 1000) / 1000.0
    return round(raw * (0.5 + 0.5 * frac), 3)

def deadline_split(total_s, phases):  # r15 按权重分预算
    w = sum(phases.values()) or 1
    return {k: round(total_s * v / w, 2) for k, v in phases.items()}

def slow_warning(op, elapsed_ms):  # r16
    budget = op_timeout(op) * 1000
    if elapsed_ms > budget: return "over_budget"
    if elapsed_ms > budget * 0.7: return "slow"
    return "ok"

def curl_rc_meaning(rc):  # r17
    return {0: "ok", 6: "dns", 7: "refused", 28: "timeout",
            52: "empty_reply", 56: "recv_error"}.get(rc, f"rc_{rc}")

def retry_count(op):  # r18
    return 3 if retryable(op) else 0

class CircuitBreaker:  # r19
    def __init__(self, threshold=5, reset_s=60):
        self.threshold, self.reset_s = threshold, reset_s
        self.fails, self.opened_at = 0, None
    def record(self, ok, now=None):
        now = time.time() if now is None else now
        if ok:
            self.fails, self.opened_at = 0, None
        else:
            self.fails += 1
            if self.fails >= self.threshold: self.opened_at = now
        return self.state(now)
    def state(self, now=None):
        now = time.time() if now is None else now
        if self.opened_at is None: return "closed"
        return "half_open" if now - self.opened_at >= self.reset_s else "open"

def half_open_probe(state, ping_state):  # r20
    if state != "half_open": return {"probe": False, "reason": state}
    return {"probe": True, "close_if": "ok", "last": ping_state}

# ── 21-30 批量 batch ────────────────────────────────────────────────
BATCH_OPS = {"focus", "click", "type", "paste", "wait", "shot", "key", "uia_click"}  # r21
def build_batch(steps): return {"op": "batch", "steps": list(steps)}

def validate_batch(steps, max_steps=50):  # r22
    errs = []
    if not steps: errs.append("empty")
    if len(steps) > max_steps: errs.append(f"too_many:{len(steps)}>{max_steps}")
    for i, s in enumerate(steps):
        if s.get("op") not in BATCH_OPS: errs.append(f"step{i}:bad_op:{s.get('op')}")
        if s.get("op") == "click" and not all(isinstance(s.get(k), (int, float)) for k in ("x", "y")):
            errs.append(f"step{i}:click_xy")
        if s.get("op") == "wait" and not (0 <= s.get("ms", -1) <= 30000):
            errs.append(f"step{i}:wait_ms")
    return errs

STEP_MS = {"focus": 300, "click": 200, "type": 500, "paste": 400,
           "key": 150, "uia_click": 600, "shot": 1500}  # r23
def estimate_batch_ms(steps):
    return sum(s.get("ms", 0) if s.get("op") == "wait" else STEP_MS.get(s.get("op"), 300)
               for s in steps)

def merge_waits(steps):  # r24 相邻 wait 合并
    out = []
    for s in steps:
        if s.get("op") == "wait" and out and out[-1].get("op") == "wait":
            out[-1] = {"op": "wait", "ms": out[-1]["ms"] + s["ms"]}
        else:
            out.append(dict(s))
    return out

def dedupe_focus(steps):  # r25 去掉重复聚焦同一 hwnd
    out, last = [], None
    for s in steps:
        if s.get("op") == "focus" and s.get("hwnd") == last: continue
        if s.get("op") == "focus": last = s.get("hwnd")
        out.append(s)
    return out

def batch_ends_with_shot(steps):  # r26 发送类 batch 应以截图核对收尾
    return bool(steps) and steps[-1].get("op") == "shot"

def propagate_hwnd(steps, hwnd):  # r27 给缺 hwnd 的 click/type 补
    return [{**s, "hwnd": s.get("hwnd", hwnd)} if s.get("op") in ("click", "type", "paste")
            else dict(s) for s in steps]

def canonical_batch_json(steps):  # r28 稳定序列化（可哈希对账）
    return json.dumps(build_batch(steps), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))

def batch_digest(steps):  # r29
    return hashlib.sha256(canonical_batch_json(steps).encode()).hexdigest()[:16]

def batch_dry_run(steps):  # r30
    return {"steps": len(steps), "errors": validate_batch(steps),
            "est_ms": estimate_batch_ms(steps),
            "ends_with_shot": batch_ends_with_shot(steps),
            "digest": batch_digest(steps)}

# ── 31-40 终端 term ─────────────────────────────────────────────────
def term_run_payload(cmd, timeout_ms=20000):  # r31
    return {"op": "term_run", "cmd": cmd,
            "timeout_ms": clamp_timeout(timeout_ms // 1000, 1, 300) * 1000}

def parse_term_timeout(text, default_ms=20000):  # r32 "90s"/"2m"/纯数字秒
    if not text: return default_ms
    m = re.fullmatch(r"(\d+)(s|m)?", str(text).strip())
    if not m: return default_ms
    n = int(m.group(1))
    return n * 60000 if m.group(2) == "m" else n * 1000

def trim_output(text, head=40, tail=40):  # r33
    lines = (text or "").splitlines()
    if len(lines) <= head + tail: return text or ""
    cut = len(lines) - head - tail
    return "\n".join(lines[:head] + [f"…[{cut} lines cut]…"] + lines[-tail:])

def parse_term_result(d):  # r34
    return {"done": bool(d.get("done")), "elapsed_ms": d.get("elapsed_ms"),
            "output_lines": len((d.get("output") or "").splitlines()),
            "output_bytes": len((d.get("output") or "").encode())}

def decode_output(raw):  # r35 UTF-8 优先，GBK 兜底（Windows 输出）
    if isinstance(raw, str): return raw
    for enc in ("utf-8", "gbk"):
        try: return raw.decode(enc)
        except UnicodeDecodeError: pass
    return raw.decode("utf-8", "replace")

def looks_like_prompt(line):  # r36 PS/cmd 提示符
    return bool(re.match(r"^(PS [A-Z]:\\.*>| [A-Z]:\\.*>|\$ |>>> )", line or ""))

def extract_error_lines(text):  # r37
    pat = re.compile(r"(error|exception|failed|not recognized|无法|错误|失败)", re.I)
    return [l for l in (text or "").splitlines() if pat.search(l)]

def wrap_exit_marker(cmd, marker="__DR_EXIT__"):  # r38 给命令挂退出码标记
    return f"{cmd}; Write-Output \"{marker}:$LASTEXITCODE\""

def parse_exit_marker(text, marker="__DR_EXIT__"):  # r39
    m = re.search(rf"{marker}:(-?\d+)", text or "")
    return int(m.group(1)) if m else None

def output_digest(text):  # r40
    t = text or ""
    return {"bytes": len(t.encode()), "lines": len(t.splitlines()),
            "errors": len(extract_error_lines(t)),
            "sha256": hashlib.sha256(t.encode()).hexdigest()[:16]}

# ── 41-50 请求构造 ──────────────────────────────────────────────────
def payload_ping(): return {"op": "ping"}  # r41
def payload_windows(): return {"op": "windows"}

def payload_shot(hwnd=None, scale=0.6, quality=70):  # r42 参数钳制
    d = {"op": "shot", "scale": max(0.1, min(1.0, float(scale))),
         "quality": max(10, min(95, int(quality)))}
    if hwnd: d["hwnd"] = int(hwnd)
    return d

def payload_click(x, y, hwnd=None):  # r43
    if not (0 <= x <= 20000 and 0 <= y <= 20000):
        raise ValueError(f"click out of bounds: {x},{y}")
    d = {"op": "click", "x": int(x), "y": int(y)}
    if hwnd: d["hwnd"] = int(hwnd)
    return d

def payload_type(text, hwnd=None, mode="unicode"):  # r44 聊天应用须 clipboard
    if mode not in ("unicode", "clipboard"): raise ValueError(mode)
    d = {"op": "type", "text": text, "mode": mode}
    if hwnd: d["hwnd"] = int(hwnd)
    return d

def payload_uia(hwnd): return {"op": "uia", "hwnd": int(hwnd)}  # r45

def payload_ps(script):  # r46
    if not script or not script.strip(): raise ValueError("empty script")
    return {"op": "ps", "script": script}

def valid_hwnd(v):  # r47
    return isinstance(v, int) and 0 < v < 2 ** 63

def request_size_guard(payload, max_bytes=2_000_000):  # r48
    n = len(json.dumps(payload, ensure_ascii=False).encode())
    return {"bytes": n, "ok": n <= max_bytes}

def request_id(payload, ts=None):  # r49 内容+时间确定性 id
    base = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(f"{base}|{ts or ''}".encode()).hexdigest()[:12]

def auth_headers(token, redact=False):  # r50 日志里永不落明文令牌
    return {"Content-Type": "application/json",
            "X-Chai-Token": "<redacted>" if redact else token}

# ── 51-60 响应解析 ──────────────────────────────────────────────────
def response_ok(d): return isinstance(d, dict) and d.get("ok") is True  # r51

def response_error(d):  # r52
    if response_ok(d): return None
    return str((d or {}).get("error") or "unknown_error")

def parse_windows(d):  # r53 归一化窗口表
    out = []
    for w in (d or {}).get("windows", []):
        r = w.get("rect") or {}
        width = r.get("right", 0) - r.get("left", 0)
        height = r.get("bottom", 0) - r.get("top", 0)
        out.append({"hwnd": w.get("hwnd"), "title": w.get("title", ""),
                    "width": width, "height": height, "area": width * height,
                    "foreground": bool(w.get("foreground"))})
    return out

def sort_windows_by_area(wins):  # r54
    return sorted(wins, key=lambda w: -w["area"])

def find_window(wins, title_part):  # r55
    return next((w for w in wins if title_part.lower() in w["title"].lower()), None)

def foreground_window(wins):  # r56
    return next((w for w in wins if w["foreground"]), None)

def shot_b64_info(b64):  # r57 估字节+JPEG 魔数校验
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:
        return {"valid": False, "bytes": 0, "jpeg": False}
    return {"valid": True, "bytes": len(raw),
            "jpeg": raw[:3] == b"\xff\xd8\xff"}

def flatten_uia(node, depth=0):  # r58 UIA 树拍平
    out = [{"name": node.get("name", ""), "kind": node.get("kind", ""),
            "depth": depth, "invoke": bool(node.get("invoke"))}]
    for c in node.get("children", []):
        out.extend(flatten_uia(c, depth + 1))
    return out

def find_element(elems, label_part):  # r59
    return next((e for e in elems
                 if label_part.lower() in (e.get("label") or e.get("name") or "").lower()), None)

def invokable(elems):  # r60
    return [e for e in elems if e.get("invoke")]

# ── 61-70 安全/护栏 ─────────────────────────────────────────────────
def token_file_check(path=TOKEN_FILE):  # r61 存在+权限(600)+长度，不读值入日志
    if not os.path.exists(path): return {"exists": False}
    mode = os.stat(path).st_mode & 0o777
    return {"exists": True, "mode": oct(mode), "perms_ok": mode in (0o600, 0o400),
            "bytes": os.path.getsize(path)}

def redact_secrets(text, secrets=()):  # r62
    out = text or ""
    for s in secrets:
        if s: out = out.replace(s, "<redacted>")
    out = re.sub(r"(X-Chai-Token:\s*)\S+", r"\1<redacted>", out)
    out = re.sub(r"(proxyauth=[^:\s]+:)[^@\s,]+", r"\1<redacted>", out)
    return out

def idle_gate(idle_s, need=30):  # r63 粘贴/点击前键鼠空闲门
    return {"allowed": idle_s >= need, "idle_s": idle_s,
            "wait_s": max(0, need - idle_s)}

def paste_guard(app, header_checked):  # r64 聊天应用粘贴须先核抬头
    if app == "wechat" and not header_checked:
        return {"allowed": False, "reason": "header_not_checked"}
    return {"allowed": True, "reason": "ok"}

def type_mode_for(app):  # r65 聊天应用吞字→剪贴板，其余 Unicode
    return "clipboard" if app == "wechat" else "unicode"

DESTRUCTIVE = [r"Remove-Item\s+.*-Recurse", r"Format-Volume", r"Stop-Computer",
               r"Restart-Computer", r"del\s+/[sq]", r"rmdir\s+/s"]  # r66
def destructive_scan(script):
    return [p for p in DESTRUCTIVE if re.search(p, script or "", re.I)]

def coord_in_screen(x, y, screen_w, screen_h):  # r67
    return 0 <= x < screen_w and 0 <= y < screen_h

def batch_click_rate(steps, max_clicks=20):  # r68
    n = sum(1 for s in steps if s.get("op") in ("click", "uia_click"))
    return {"clicks": n, "ok": n <= max_clicks}

def audit_line(op, ok, elapsed_ms, ts=None):  # r69 不含令牌/正文
    ts = ts or time.strftime("%F %T")
    return f"{ts} op={op} ok={str(ok).lower()} ms={elapsed_ms}"

def secret_scan_batch(steps):  # r70 batch 里不许埋令牌样式串
    blob = canonical_batch_json(steps)
    hits = []
    if re.search(r"[0-9a-f]{32,}", blob): hits.append("hex_secret_like")
    if "X-Chai-Token" in blob: hits.append("token_header")
    return hits

# ── 71-80 文件传输规划 ──────────────────────────────────────────────
def chunk_plan(size, chunk=262144):  # r71
    if size <= 0: return []
    return [{"offset": o, "length": min(chunk, size - o)}
            for o in range(0, size, chunk)]

def chunk_size_for(speed_bps):  # r72 慢链小块、快链大块
    if speed_bps < 200_000: return 65536
    if speed_bps < 2_000_000: return 262144
    return 1048576

def resume_offset(remote_size, local_size):  # r73
    if remote_size >= local_size: return None  # 已齐/异常，不续
    return remote_size

def hash_plan(path):  # r74 两端对账命令（只生成不执行）
    return {"local": f"sha256sum {path}",
            "remote": f"Get-FileHash '{path}' -Algorithm SHA256"}

def b64_overhead(size):  # r75
    return {"raw": size, "b64": math.ceil(size / 3) * 4,
            "ratio": round(math.ceil(size / 3) * 4 / size, 3) if size else 0}

def transfer_estimate(size, speed_bps):  # r76
    return {"seconds": round(size / speed_bps, 1) if speed_bps else None,
            "chunks": len(chunk_plan(size, chunk_size_for(speed_bps or 1)))}

def single_shot_ok(size, limit=5_000_000):  # r77 小文件一次 scp 不分片
    return size <= limit

def windows_path(p):  # r78 /c/Users/x → C:\Users\x
    m = re.match(r"^/([a-zA-Z])/(.*)$", p or "")
    if m: return m.group(1).upper() + ":\\" + m.group(2).replace("/", "\\")
    return (p or "").replace("/", "\\")

def remote_path_valid(p):  # r79
    return bool(re.match(r"^[A-Za-z]:\\[^<>:\"|?*]+$", p or ""))

def progress_percent(done, total):  # r80 真分母才给百分比
    if not total or total <= 0: return None
    return round(min(100.0, done / total * 100), 1)

# ── 81-90 保活/自愈 ─────────────────────────────────────────────────
def log_rotate_decision(size, limit=1048576):  # r81 与 keepalive.sh 同阈值
    return {"rotate": size > limit, "keep_lines": 200}

def stamp_throttle(age_s, window=600):  # r82 自愈检查节流戳
    return {"check_now": age_s is None or age_s > window}

def render_unit(home=HOME):  # r83 chai-keepalive unit 正本渲染
    return ("[Unit]\nDescription=Chai fast bridge keepalive (SSH master + tunnel)\n"
            "After=network-online.target\n\n[Service]\n"
            f"ExecStart=/bin/bash {home}/workspace/fastbridge/keepalive.sh\n"
            "Restart=always\nRestartSec=5\n\n[Install]\nWantedBy=multi-user.target\n")

def recovery_decision(unit_active, stamp_age_s):  # r84
    if unit_active: return {"action": "none", "reason": "active"}
    if not stamp_throttle(stamp_age_s)["check_now"]:
        return {"action": "wait", "reason": "throttled"}
    return {"action": "reinstall_unit", "reason": "unit_missing_or_inactive"}

def rebuild_cooldown(last_rebuild_ts, now, cooldown=30):  # r85
    wait = cooldown - (now - last_rebuild_ts)
    return {"allowed": wait <= 0, "wait_s": max(0, round(wait, 1))}

def flap_detect(fail_timestamps, now, window=600, threshold=5):  # r86
    n = sum(1 for t in fail_timestamps if now - t <= window)
    return {"fails_in_window": n, "flapping": n >= threshold}

def uptime_from_log(text):  # r87 首末时间戳跨度（秒）
    stamps = re.findall(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", text or "", re.M)
    if len(stamps) < 2: return None
    fmt = "%Y-%m-%d %H:%M:%S"
    return int(time.mktime(time.strptime(stamps[-1], fmt))
               - time.mktime(time.strptime(stamps[0], fmt)))

def last_ok_age(log_text, now_ts):  # r88 距最近 tunnel restored
    stamps = [l[:19] for l in (log_text or "").splitlines() if "tunnel restored" in l]
    if not stamps: return None
    t = time.mktime(time.strptime(stamps[-1], "%Y-%m-%d %H:%M:%S"))
    return int(now_ts - t)

def alert_level(summary, flap):  # r89
    if summary["level"] == "healthy" and not flap["flapping"]: return "none"
    if summary["level"] in ("down", "master_only"): return "high"
    return "medium"

def self_heal_plan(summary, unit_active, stamp_age_s):  # r90 只出计划不擅动现行配置
    plan = []
    rec = recovery_decision(unit_active, stamp_age_s)
    if rec["action"] == "reinstall_unit": plan.append("reinstall_keepalive_unit")
    if summary["level"] in ("down", "master_only"):
        plan.append("wait_keepalive_rebuild")  # 让 keepalive 独占重建，不抢
    if summary["level"] == "degraded": plan.append("check_agent_process_on_jy")
    return plan or ["none"]

# ── 91-100 CLI/汇总 ─────────────────────────────────────────────────
HELP = """DayRelay·驺吾 v{version} — 快桥 agent CLI
Usage:
  dayrelay.py --help              本帮助
  dayrelay.py status --json       本地只读状态（监听/主连接/日志/令牌权限）
  dayrelay.py doctor              人读诊断（不触发隧道重建）
  dayrelay.py catalog             能力目录（100 轮）
  dayrelay.py batch-validate <f>  校验 batch JSON 并估时
现行操作仍走 agent-client.sh / winssh-fast.sh / elems.sh，本层不改其配置。"""  # r91
def help_text(): return HELP.format(version=VERSION)

def status_local():  # r92 只读：不 ping jy、不重建
    listening = port_listening()
    sock = master_socket_state()
    log_text = ""
    if os.path.exists(LOG):
        with open(LOG, errors="replace") as f:
            log_text = f.read()[-65536:]
    stats = parse_keepalive_log(log_text)
    summary = tunnel_summary(listening, sock, "unknown")
    return {"version": VERSION, "listening": listening, "master": sock,
            "keepalive_log": stats, "summary": summary,
            "health": health_score(summary, stats),
            "token": token_file_check(),
            "note": "ping not attempted by status (read-only)"}

def doctor_report(status=None):  # r93
    s = status or status_local()
    lines = [f"DayRelay v{s['version']} doctor",
             f"  本地监听 28765: {'有' if s['listening'] else '无'}",
             f"  SSH 主连接 socket: {'有' if s['master']['exists'] else '无'}",
             f"  keepalive 日志: 重建{s['keepalive_log']['rebuilds']} "
             f"恢复{s['keepalive_log']['restored']} 失败{s['keepalive_log']['failed']}",
             f"  最近日志: {s['keepalive_log']['last']}",
             f"  令牌文件: {s['token']}",
             f"  健康分(未 ping): {s['health']}/100"]
    return "\n".join(lines)

CATALOG_GROUPS = [("隧道探活/诊断", 1, 10), ("超时/重试", 11, 20),
                  ("批量 batch", 21, 30), ("终端 term", 31, 40),
                  ("请求构造", 41, 50), ("响应解析", 51, 60),
                  ("安全/护栏", 61, 70), ("文件传输规划", 71, 80),
                  ("保活/自愈", 81, 90), ("CLI/汇总", 91, 100)]  # r94
def catalog():
    return [{"group": g, "rounds": f"{a}-{b}", "count": b - a + 1}
            for g, a, b in CATALOG_GROUPS]

def load_config(env=None):  # r95 环境覆盖，默认值=现行配置
    env = env if env is not None else os.environ
    return {"port": int(env.get("DAYRELAY_PORT", PORT)),
            "idle_need": int(env.get("DAYRELAY_IDLE_NEED", 30)),
            "ping_timeout": int(env.get("DAYRELAY_PING_TIMEOUT", 25))}

def validate_config(cfg):  # r96 探活超时下限 25s（2026-12-11 实测教训）
    errs = []
    if not (1 <= cfg["port"] <= 65535): errs.append("port")
    if cfg["ping_timeout"] < 25: errs.append("ping_timeout<25 risks false rebuild")
    if cfg["idle_need"] < 30: errs.append("idle_need<30 breaks paste guard")
    return errs

EXIT_CODES = {"ok": 0, "tunnel_down": 1, "bad_args": 2, "unauth": 3,
              "timeout": 4, "agent_error": 5}  # r97
def exit_code(state): return EXIT_CODES.get(state, 5)

def version_of_round(r):  # r98 轮号→版本号 1.0.1…2.0.0
    return f"{1 + r // 100}.{(r // 10) % 10}.{r % 10}" if r < 100 else "2.0.0"

def summary_card(status=None):  # r99
    s = status or status_local()
    return (f"DayRelay·驺吾 v{s['version']} | 监听:{s['listening']} "
            f"主连接:{s['master']['exists']} 健康:{s['health']}/100 "
            f"日志失败:{s['keepalive_log']['failed']}")

def skill_doc_check(text):  # r100 SKILL.md 必备节
    need = ["--help", "--json", "status", "doctor", "batch-validate"]
    return {"missing": [n for n in need if n not in (text or "")]}

def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("--help", "-h", "help"):
        print(help_text()); return 0
    cmd = argv[0]
    if cmd == "status":
        print(json.dumps(status_local(), ensure_ascii=False, indent=1)); return 0
    if cmd == "doctor":
        print(doctor_report()); return 0
    if cmd == "catalog":
        print(json.dumps(catalog(), ensure_ascii=False, indent=1)); return 0
    if cmd == "batch-validate":
        if len(argv) < 2: print("usage: batch-validate <file>"); return 2
        with open(argv[1]) as f: data = json.load(f)
        steps = data.get("steps", data) if isinstance(data, dict) else data
        print(json.dumps(batch_dry_run(steps), ensure_ascii=False, indent=1))
        return 0 if not validate_batch(steps) else 2
    print(f"unknown command {cmd}\n{help_text()}"); return 2

if __name__ == "__main__":
    sys.exit(main())
