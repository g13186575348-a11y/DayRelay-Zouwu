#!/usr/bin/env python3
"""DayRelay 百版单测：100 轮一轮一测。python3 -m unittest test_dayrelay -v"""
import base64, json, os, socket, tempfile, unittest
import dayrelay as dr

class T(unittest.TestCase):
    def test_01_port(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1)
        p = s.getsockname()[1]
        self.assertTrue(dr.port_listening(p)); s.close()
        self.assertFalse(dr.port_listening(p, timeout=0.2))
    def test_02_sock(self):
        self.assertFalse(dr.master_socket_state("/nonexistent/x")["exists"])
    def test_03_classify(self):
        self.assertEqual(dr.classify_ping(0, '{"ok":true}'), "ok")
        self.assertEqual(dr.classify_ping(28, ""), "timeout")
        self.assertEqual(dr.classify_ping(7, ""), "refused")
        self.assertEqual(dr.classify_ping(0, "nope"), "bad_json")
        self.assertEqual(dr.classify_ping(0, '{"error":"bad token"}'), "unauth")
    def test_04_service(self):
        self.assertTrue(dr.parse_service_state("active\n")["active"])
        self.assertFalse(dr.parse_service_state("inactive")["active"])
    def test_05_log(self):
        t = "x rebuilding tunnel\ny tunnel restored\nz rebuild failed rc=255\nw still down after rebuild"
        d = dr.parse_keepalive_log(t)
        self.assertEqual((d["rebuilds"], d["restored"], d["failed"], d["still_down"]), (1, 1, 1, 1))
    def test_06_summary(self):
        self.assertEqual(dr.tunnel_summary(True, {"exists": True}, "ok")["level"], "healthy")
        self.assertEqual(dr.tunnel_summary(True, {"exists": True}, "timeout")["level"], "degraded")
        self.assertEqual(dr.tunnel_summary(False, {"exists": False}, "refused")["level"], "down")
    def test_07_latency(self):
        d = dr.latency_stats([100, 200, 300, 400, 1000])
        self.assertEqual(d["p50"], 300); self.assertEqual(d["max"], 1000)
    def test_08_backoff(self):
        self.assertEqual(dr.backoff_schedule(5, 60, 5), [5, 10, 20, 40, 60])
    def test_09_rebuild(self):
        self.assertFalse(dr.rebuild_decision("ok", 999)["rebuild"])
        self.assertFalse(dr.rebuild_decision("unauth", 999)["rebuild"])
        self.assertFalse(dr.rebuild_decision("timeout", 5)["rebuild"])
        self.assertTrue(dr.rebuild_decision("timeout", 60)["rebuild"])
    def test_10_health(self):
        self.assertEqual(dr.health_score({"level": "healthy"}, {"failed": 0, "restored": 1}), 100)
        self.assertEqual(dr.health_score({"level": "down"}, {}), 0)
    def test_11_timeout(self):
        self.assertEqual(dr.op_timeout("ping"), 25); self.assertEqual(dr.op_timeout("batch"), 120)
    def test_12_clamp(self):
        self.assertEqual(dr.clamp_timeout(0), 1); self.assertEqual(dr.clamp_timeout(9999), 600)
    def test_13_retryable(self):
        self.assertTrue(dr.retryable("ping")); self.assertFalse(dr.retryable("click"))
    def test_14_jitter(self):
        a, b = dr.backoff_jitter(2, seed=7), dr.backoff_jitter(2, seed=7)
        self.assertEqual(a, b); self.assertTrue(2 <= a <= 4)
    def test_15_deadline(self):
        d = dr.deadline_split(100, {"a": 1, "b": 3})
        self.assertEqual(d, {"a": 25.0, "b": 75.0})
    def test_16_slow(self):
        self.assertEqual(dr.slow_warning("ping", 1000), "ok")
        self.assertEqual(dr.slow_warning("ping", 26000), "over_budget")
    def test_17_curlrc(self):
        self.assertEqual(dr.curl_rc_meaning(28), "timeout")
    def test_18_retrycount(self):
        self.assertEqual(dr.retry_count("windows"), 3); self.assertEqual(dr.retry_count("type"), 0)
    def test_19_breaker(self):
        cb = dr.CircuitBreaker(threshold=2, reset_s=60)
        self.assertEqual(cb.record(False, now=0), "closed")
        self.assertEqual(cb.record(False, now=1), "open")
        self.assertEqual(cb.state(now=100), "half_open")
        self.assertEqual(cb.record(True, now=101), "closed")
    def test_20_halfopen(self):
        self.assertTrue(dr.half_open_probe("half_open", "timeout")["probe"])
        self.assertFalse(dr.half_open_probe("closed", "ok")["probe"])
    def test_21_build(self):
        self.assertEqual(dr.build_batch([{"op": "shot"}])["op"], "batch")
    def test_22_validate(self):
        self.assertEqual(dr.validate_batch([{"op": "click", "x": 1, "y": 2}]), [])
        self.assertTrue(dr.validate_batch([{"op": "nope"}]))
        self.assertTrue(dr.validate_batch([]))
    def test_23_estimate(self):
        self.assertEqual(dr.estimate_batch_ms([{"op": "wait", "ms": 500}, {"op": "shot"}]), 2000)
    def test_24_merge(self):
        m = dr.merge_waits([{"op": "wait", "ms": 100}, {"op": "wait", "ms": 200}, {"op": "shot"}])
        self.assertEqual(m[0]["ms"], 300); self.assertEqual(len(m), 2)
    def test_25_dedupe(self):
        d = dr.dedupe_focus([{"op": "focus", "hwnd": 5}, {"op": "focus", "hwnd": 5}, {"op": "shot"}])
        self.assertEqual(len(d), 2)
    def test_26_endshot(self):
        self.assertTrue(dr.batch_ends_with_shot([{"op": "click", "x": 1, "y": 1}, {"op": "shot"}]))
        self.assertFalse(dr.batch_ends_with_shot([{"op": "shot"}, {"op": "click", "x": 1, "y": 1}]))
    def test_27_propagate(self):
        p = dr.propagate_hwnd([{"op": "click", "x": 1, "y": 2}], 99)
        self.assertEqual(p[0]["hwnd"], 99)
    def test_28_canonical(self):
        a = dr.canonical_batch_json([{"y": 2, "op": "click", "x": 1}])
        b = dr.canonical_batch_json([{"op": "click", "x": 1, "y": 2}])
        self.assertEqual(a, b)
    def test_29_digest(self):
        self.assertEqual(len(dr.batch_digest([{"op": "shot"}])), 16)
    def test_30_dryrun(self):
        d = dr.batch_dry_run([{"op": "shot"}])
        self.assertEqual(d["errors"], []); self.assertTrue(d["ends_with_shot"])
    def test_31_term_payload(self):
        self.assertEqual(dr.term_run_payload("dir", 20000)["timeout_ms"], 20000)
    def test_32_term_timeout(self):
        self.assertEqual(dr.parse_term_timeout("90s"), 90000)
        self.assertEqual(dr.parse_term_timeout("2m"), 120000)
        self.assertEqual(dr.parse_term_timeout("junk"), 20000)
    def test_33_trim(self):
        t = "\n".join(str(i) for i in range(100))
        out = dr.trim_output(t, head=2, tail=2)
        self.assertIn("96 lines cut", out)
    def test_34_term_result(self):
        d = dr.parse_term_result({"done": True, "elapsed_ms": 850, "output": "a\nb"})
        self.assertEqual((d["done"], d["output_lines"]), (True, 2))
    def test_35_decode(self):
        self.assertEqual(dr.decode_output("中文".encode("gbk")), "中文")
        self.assertEqual(dr.decode_output("ok".encode()), "ok")
    def test_36_prompt(self):
        self.assertTrue(dr.looks_like_prompt("PS C:\\Users\\your-user> "))
        self.assertFalse(dr.looks_like_prompt("hello"))
    def test_37_errors(self):
        self.assertEqual(len(dr.extract_error_lines("ok\nError happened\nfine")), 1)
    def test_38_marker_wrap(self):
        self.assertIn("__DR_EXIT__", dr.wrap_exit_marker("dir"))
    def test_39_marker_parse(self):
        self.assertEqual(dr.parse_exit_marker("out\n__DR_EXIT__:0"), 0)
        self.assertIsNone(dr.parse_exit_marker("out"))
    def test_40_digest(self):
        d = dr.output_digest("a\nerror b")
        self.assertEqual((d["lines"], d["errors"]), (2, 1))
    def test_41_ping_windows(self):
        self.assertEqual(dr.payload_ping(), {"op": "ping"})
        self.assertEqual(dr.payload_windows(), {"op": "windows"})
    def test_42_shot(self):
        d = dr.payload_shot(scale=5, quality=200)
        self.assertEqual((d["scale"], d["quality"]), (1.0, 95))
    def test_43_click(self):
        self.assertEqual(dr.payload_click(10, 20)["x"], 10)
        with self.assertRaises(ValueError): dr.payload_click(-1, 0)
    def test_44_type(self):
        self.assertEqual(dr.payload_type("你好", mode="clipboard")["mode"], "clipboard")
        with self.assertRaises(ValueError): dr.payload_type("x", mode="bad")
    def test_45_uia(self):
        self.assertEqual(dr.payload_uia(123)["hwnd"], 123)
    def test_46_ps(self):
        self.assertEqual(dr.payload_ps("Get-Date")["op"], "ps")
        with self.assertRaises(ValueError): dr.payload_ps("  ")
    def test_47_hwnd(self):
        self.assertTrue(dr.valid_hwnd(12345)); self.assertFalse(dr.valid_hwnd(0))
        self.assertFalse(dr.valid_hwnd("123"))
    def test_48_size(self):
        self.assertTrue(dr.request_size_guard({"op": "ping"})["ok"])
        self.assertFalse(dr.request_size_guard({"x": "a" * 100}, max_bytes=10)["ok"])
    def test_49_reqid(self):
        self.assertEqual(dr.request_id({"op": "ping"}, ts=1), dr.request_id({"op": "ping"}, ts=1))
    def test_50_headers(self):
        self.assertEqual(dr.auth_headers("secret", redact=True)["X-Chai-Token"], "<redacted>")
    def test_51_ok(self):
        self.assertTrue(dr.response_ok({"ok": True})); self.assertFalse(dr.response_ok({"ok": 1}))
    def test_52_error(self):
        self.assertIsNone(dr.response_error({"ok": True}))
        self.assertEqual(dr.response_error({"error": "boom"}), "boom")
    def test_53_windows(self):
        d = {"windows": [{"hwnd": 1, "title": "聊天", "foreground": True,
                          "rect": {"left": 0, "top": 0, "right": 1500, "bottom": 1000}}]}
        w = dr.parse_windows(d)[0]
        self.assertEqual((w["width"], w["area"]), (1500, 1500000))
    def test_54_sort(self):
        wins = [{"area": 10}, {"area": 99}]
        self.assertEqual(dr.sort_windows_by_area(wins)[0]["area"], 99)
    def test_55_findwin(self):
        wins = [{"title": "ChatApp 聊天"}, {"title": "Edge"}]
        self.assertEqual(dr.find_window(wins, "聊天")["title"], "ChatApp 聊天")
    def test_56_fg(self):
        self.assertEqual(dr.foreground_window([{"foreground": False}, {"foreground": True, "hwnd": 7}])["hwnd"], 7)
    def test_57_shotinfo(self):
        b64 = base64.b64encode(b"\xff\xd8\xff" + b"x" * 97).decode()
        d = dr.shot_b64_info(b64)
        self.assertTrue(d["jpeg"]); self.assertEqual(d["bytes"], 100)
        self.assertFalse(dr.shot_b64_info("!!!")["valid"])
    def test_58_flatten(self):
        tree = {"name": "root", "children": [{"name": "发送", "kind": "Button", "invoke": True}]}
        flat = dr.flatten_uia(tree)
        self.assertEqual(len(flat), 2); self.assertEqual(flat[1]["depth"], 1)
    def test_59_findelem(self):
        self.assertIsNotNone(dr.find_element([{"label": "发送"}], "发送"))
    def test_60_invokable(self):
        self.assertEqual(len(dr.invokable([{"invoke": True}, {"invoke": False}])), 1)
    def test_61_tokenfile(self):
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b"x" * 32); p = f.name
        os.chmod(p, 0o600)
        d = dr.token_file_check(p)
        self.assertTrue(d["perms_ok"]); os.unlink(p)
    def test_62_redact(self):
        out = dr.redact_secrets("X-Chai-Token: abc123 proxyauth=u:pw@h", secrets=["abc123"])
        self.assertNotIn("abc123", out); self.assertNotIn("pw", out)
    def test_63_idle(self):
        self.assertFalse(dr.idle_gate(10)["allowed"])
        self.assertEqual(dr.idle_gate(10)["wait_s"], 20)
        self.assertTrue(dr.idle_gate(45)["allowed"])
    def test_64_pasteguard(self):
        self.assertFalse(dr.paste_guard("wechat", False)["allowed"])
        self.assertTrue(dr.paste_guard("wechat", True)["allowed"])
    def test_65_typemode(self):
        self.assertEqual(dr.type_mode_for("wechat"), "clipboard")
        self.assertEqual(dr.type_mode_for("notepad"), "unicode")
    def test_66_destructive(self):
        self.assertTrue(dr.destructive_scan("Remove-Item C:\\x -Recurse -Force"))
        self.assertEqual(dr.destructive_scan("Get-ChildItem"), [])
    def test_67_coord(self):
        self.assertTrue(dr.coord_in_screen(100, 100, 1920, 1080))
        self.assertFalse(dr.coord_in_screen(1920, 0, 1920, 1080))
    def test_68_clickrate(self):
        steps = [{"op": "click", "x": 1, "y": 1}] * 21
        self.assertFalse(dr.batch_click_rate(steps)["ok"])
    def test_69_audit(self):
        line = dr.audit_line("ping", True, 120, ts="2026-12-15 15:20:00")
        self.assertIn("op=ping ok=true ms=120", line)
    def test_70_secretscan(self):
        self.assertTrue(dr.secret_scan_batch([{"op": "type", "text": "a" * 32}]))
        self.assertEqual(dr.secret_scan_batch([{"op": "shot"}]), [])
    def test_71_chunks(self):
        plan = dr.chunk_plan(600000, 262144)
        self.assertEqual([c["length"] for c in plan], [262144, 262144, 75712])
    def test_72_chunksize(self):
        self.assertEqual(dr.chunk_size_for(100000), 65536)
        self.assertEqual(dr.chunk_size_for(5000000), 1048576)
    def test_73_resume(self):
        self.assertEqual(dr.resume_offset(400, 1000), 400)
        self.assertIsNone(dr.resume_offset(1000, 1000))
    def test_74_hashplan(self):
        self.assertIn("Get-FileHash", dr.hash_plan("C:\\x.zip")["remote"])
    def test_75_b64(self):
        self.assertEqual(dr.b64_overhead(300)["b64"], 400)
    def test_76_estimate(self):
        self.assertEqual(dr.transfer_estimate(1000000, 500000)["seconds"], 2.0)
    def test_77_singleshot(self):
        self.assertTrue(dr.single_shot_ok(1000)); self.assertFalse(dr.single_shot_ok(9000000))
    def test_78_winpath(self):
        self.assertEqual(dr.windows_path("/c/Users/your-user/x.txt"), "C:\\Users\\your-user\\x.txt")
    def test_79_remotepath(self):
        self.assertTrue(dr.remote_path_valid("C:\\Users\\your-user\\a.zip"))
        self.assertFalse(dr.remote_path_valid("C:\\bad<name>"))
    def test_80_progress(self):
        self.assertEqual(dr.progress_percent(250, 1000), 25.0)
        self.assertIsNone(dr.progress_percent(1, 0))
    def test_81_rotate(self):
        self.assertTrue(dr.log_rotate_decision(2000000)["rotate"])
        self.assertFalse(dr.log_rotate_decision(100)["rotate"])
    def test_82_stamp(self):
        self.assertTrue(dr.stamp_throttle(None)["check_now"])
        self.assertFalse(dr.stamp_throttle(100)["check_now"])
    def test_83_unit(self):
        self.assertIn("keepalive.sh", dr.render_unit("$HOME"))
    def test_84_recovery(self):
        self.assertEqual(dr.recovery_decision(True, 0)["action"], "none")
        self.assertEqual(dr.recovery_decision(False, 9999)["action"], "reinstall_unit")
    def test_85_cooldown(self):
        self.assertFalse(dr.rebuild_cooldown(100, 110)["allowed"])
        self.assertTrue(dr.rebuild_cooldown(100, 200)["allowed"])
    def test_86_flap(self):
        self.assertTrue(dr.flap_detect([900, 910, 920, 930, 940], now=1000)["flapping"])
        self.assertFalse(dr.flap_detect([100], now=1000)["flapping"])
    def test_87_uptime(self):
        t = "2026-12-15 07:00:00 keepalive started\n2026-12-15 07:10:00 tunnel restored"
        self.assertEqual(dr.uptime_from_log(t), 600)
    def test_88_lastok(self):
        import time as _t
        t = "2026-12-15 07:10:00 tunnel restored"
        now = _t.mktime(_t.strptime("2026-12-15 07:15:00", "%Y-%m-%d %H:%M:%S"))
        self.assertEqual(dr.last_ok_age(t, now), 300)
    def test_89_alert(self):
        self.assertEqual(dr.alert_level({"level": "down"}, {"flapping": True}), "high")
        self.assertEqual(dr.alert_level({"level": "healthy"}, {"flapping": False}), "none")
    def test_90_plan(self):
        plan = dr.self_heal_plan({"level": "down"}, True, 0)
        self.assertEqual(plan, ["wait_keepalive_rebuild"])
    def test_91_help(self):
        self.assertIn("--help", dr.help_text()); self.assertIn("2.0.0", dr.help_text())
    def test_92_status(self):
        s = dr.status_local()
        self.assertEqual(s["version"], "2.0.0"); self.assertIn("listening", s)
    def test_93_doctor(self):
        fake = {"version": "2.0.0", "listening": False, "master": {"exists": True},
                "keepalive_log": {"rebuilds": 3, "restored": 0, "failed": 3, "last": "x"},
                "token": {"exists": True}, "health": 15}
        self.assertIn("健康分", dr.doctor_report(fake))
    def test_94_catalog(self):
        c = dr.catalog()
        self.assertEqual(sum(g["count"] for g in c), 100)
    def test_95_config(self):
        cfg = dr.load_config({"DAYRELAY_PORT": "28765"})
        self.assertEqual(cfg["ping_timeout"], 25)
    def test_96_validatecfg(self):
        self.assertEqual(dr.validate_config(dr.load_config({})), [])
        bad = dr.load_config({"DAYRELAY_PING_TIMEOUT": "5", "DAYRELAY_IDLE_NEED": "5"})
        self.assertEqual(len(dr.validate_config(bad)), 2)
    def test_97_exitcode(self):
        self.assertEqual(dr.exit_code("ok"), 0); self.assertEqual(dr.exit_code("timeout"), 4)
    def test_98_versionround(self):
        self.assertEqual(dr.version_of_round(1), "1.0.1")
        self.assertEqual(dr.version_of_round(10), "1.1.0")
        self.assertEqual(dr.version_of_round(100), "2.0.0")
    def test_99_card(self):
        fake = {"version": "2.0.0", "listening": True, "master": {"exists": True},
                "health": 85, "keepalive_log": {"failed": 1}}
        self.assertIn("DayRelay·驺吾 v2.0.0", dr.summary_card(fake))
    def test_100_skillcheck(self):
        self.assertEqual(dr.skill_doc_check("--help --json status doctor batch-validate")["missing"], [])
        self.assertTrue(dr.skill_doc_check("nothing")["missing"])

if __name__ == "__main__":
    unittest.main()
