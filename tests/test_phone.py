"""手机版(phone.py)的测试。

不 import server —— 那会按真实的 data/ 目录造一个 Backend。这里用一个假 backend
把 phone.create_app 单独跑起来,桌面那一侧只做源码层面的检查。
"""
import ast
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import phone  # noqa: E402
from chats import ChatStore  # noqa: E402


class FakeSession:
    """ChatSession 的替身:只有手机那几个接口用到的东西。"""

    def __init__(self):
        self.last_text = ""
        self.busy = False
        self.events = deque()
        self.sent = []
        self.session_id = None
        self.total_cost = 0.0
        self.cancelled = 0

    def drain(self):
        out = list(self.events)
        self.events.clear()
        return out

    def is_busy(self):
        return self.busy

    def send_async(self, message, fallback_context=""):
        self.sent.append((message, fallback_context))

    def reset(self):
        self.session_id = None

    def cancel(self):
        self.cancelled += 1


def make_backend(folder: Path):
    b = MagicMock()
    b.phone_devices = phone.DeviceStore(folder / "devices.json")
    b.phone_chats = ChatStore(folder / "phone_chats.json")
    b.phone_chat = FakeSession()
    b.briefing_store.index.return_value = []
    b.mail_brief_store.index.return_value = []
    return b


def make_host(stopping=None):
    return SimpleNamespace(
        gui_dir=ROOT / "gui",
        read_prefs=lambda: {"lang": "zh", "mailSort": "date_desc"},
        context_prefix=lambda ctx: ("<关联对象>\n" if ctx else ""),
        reply_note=lambda lang=None: f"<reply:{lang}>",
        mail_body=lambda mid: ({"ok": True, "id": mid, "text": "body", "links": [],
                                "files": [{"name": "a.pdf", "size": 3,
                                           "path": "C:/secret/a.pdf"}]}, 200),
        accounts=lambda: [{"id": "a1", "label": "NEU", "password": "x"}],
        set_lang=lambda lang: (CALLS.append(("lang", lang)), {"lang": lang})[1],
        regen_brief=lambda kind: (CALLS.append(("brief", kind)), {"started": True})[1],
        version="0.0.0",
        stopping=stopping or threading.Event(),
    )


CALLS = []


class DeviceStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="phone-test-", dir=ROOT)
        self.path = Path(self.tmp.name) / "devices.json"
        self.now = [1000.0]
        self.store = phone.DeviceStore(self.path, clock=lambda: self.now[0])

    def tearDown(self):
        self.tmp.cleanup()

    def test_pair_check_and_revoke(self):
        code = self.store.issue_code()["code"]
        self.assertRegex(code, r"^\d{6}$")
        token, dev = self.store.redeem(code, "iPhone · 主屏幕")
        self.assertEqual(dev["name"], "iPhone · 主屏幕")
        self.assertEqual(self.store.check(token)["id"], dev["id"])
        self.assertIsNone(self.store.check("nope"))
        # 码用一次就没了
        with self.assertRaises(phone.PairError) as cm:
            self.store.redeem(code)
        self.assertEqual(cm.exception.reason, "no_code")
        # 落盘的只有哈希,没有口令原文,也没有内存里的节流字段
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn(token, raw)
        self.assertNotIn("_seen_ts", raw)
        # 重新读一遍还认得
        again = phone.DeviceStore(self.path, clock=lambda: self.now[0])
        self.assertIsNotNone(again.check(token))
        self.assertTrue(again.revoke(dev["id"]))
        self.assertIsNone(again.check(token))

    def test_code_accepts_spaces(self):
        code = self.store.issue_code()["code"]
        token, _ = self.store.redeem(f"{code[:3]} {code[3:]}")
        self.assertTrue(token)

    def test_wrong_code_locks_after_five_tries(self):
        code = self.store.issue_code()["code"]
        bad = "000000" if code != "000000" else "111111"
        for _ in range(phone.CODE_TRIES - 1):
            with self.assertRaises(phone.PairError) as cm:
                self.store.redeem(bad)
            self.assertEqual(cm.exception.reason, "wrong")
        with self.assertRaises(phone.PairError) as cm:
            self.store.redeem(bad)
        self.assertEqual(cm.exception.reason, "locked")
        # 作废之后,连对的码也不认了
        with self.assertRaises(phone.PairError):
            self.store.redeem(code)

    def test_code_expires(self):
        code = self.store.issue_code()["code"]
        self.now[0] += phone.CODE_TTL + 1
        self.assertIsNone(self.store.pending_code())
        with self.assertRaises(phone.PairError):
            self.store.redeem(code)

    def test_new_code_voids_old_one(self):
        old = self.store.issue_code()["code"]
        new = self.store.issue_code()["code"]
        if old != new:
            with self.assertRaises(phone.PairError):
                self.store.redeem(old)
        self.store.redeem(new)

    def test_corrupt_file_is_set_aside(self):
        self.path.write_text("{broken", encoding="utf-8")
        s = phone.DeviceStore(self.path)
        self.assertEqual(s.devices(), [])
        self.assertTrue(self.path.with_suffix(".bad").exists())

    def test_revoke_all_also_cancels_code(self):
        self.store.redeem(self.store.issue_code()["code"])
        self.store.issue_code()
        self.assertEqual(self.store.revoke_all(), 1)
        self.assertIsNone(self.store.pending_code())


class HubTests(unittest.TestCase):
    def test_every_subscriber_gets_every_event(self):
        src = FakeSession()
        hub = phone.Hub(src)
        a, b = hub.subscribe(), hub.subscribe()
        src.events.extend([{"kind": "start"}, {"kind": "done"}])
        self.assertEqual([e["kind"] for e in hub.take(a)], ["start", "done"])
        self.assertEqual([e["kind"] for e in hub.take(b)], ["start", "done"])
        hub.unsubscribe(a)
        src.events.append({"kind": "tool"})
        self.assertEqual(len(hub.take(b)), 1)


class TailscaleParseTests(unittest.TestCase):
    STATUS = {"BackendState": "Running", "Self": {"DNSName": "laptop.tail1234.ts.net."}}

    def test_serving_our_port(self):
        serve = {"TCP": {"443": {"HTTPS": True}},
                 "Web": {"laptop.tail1234.ts.net:443": {
                     "Handlers": {"/": {"Proxy": "http://127.0.0.1:47321"}}}}}
        d = phone.parse_tailscale(self.STATUS, serve, 47321)
        self.assertTrue(d["serving"])
        self.assertEqual(d["url"], "https://laptop.tail1234.ts.net/")
        self.assertEqual(d["dns"], "laptop.tail1234.ts.net")

    def test_other_port_is_not_ours(self):
        serve = {"Web": {"laptop.tail1234.ts.net:443": {
            "Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}
        self.assertFalse(phone.parse_tailscale(self.STATUS, serve, 47321)["serving"])
        # 端口前缀相同也不能算(473210 不是 47321)
        serve2 = {"Web": {"h:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:473210"}}}}}
        self.assertFalse(phone.parse_tailscale(self.STATUS, serve2, 47321)["serving"])

    def test_non_default_https_port(self):
        serve = {"Web": {"h.ts.net:8443": {"Handlers": {"/": {"Proxy": "http://localhost:47321"}}}}}
        self.assertEqual(phone.parse_tailscale(self.STATUS, serve, 47321)["url"], "https://h.ts.net:8443/")

    def test_garbage_in(self):
        d = phone.parse_tailscale(None, None, 47321)
        self.assertFalse(d["serving"])
        self.assertEqual(d["state"], "")
        d = phone.parse_tailscale({"Self": "x"}, {"Web": {"h:443": {"Handlers": {"/": "x"}}}}, 1)
        self.assertFalse(d["serving"])


class QrTests(unittest.TestCase):
    def test_svg_or_none(self):
        svg = phone.qr_svg("https://laptop.tail1234.ts.net/#pair=123456")
        if svg is None:
            self.skipTest("qrcode 没装")
        self.assertTrue(svg.startswith("<svg"))
        self.assertNotIn("<script", svg)


class PhoneAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="phone-test-", dir=ROOT)
        self.backend = make_backend(Path(self.tmp.name))
        self.stopping = threading.Event()
        self.app = phone.create_app(self.backend, make_host(self.stopping))
        self.client = self.app.test_client()
        code = self.backend.phone_devices.issue_code()["code"]
        r = self.client.post("/api/pair", json={"code": code, "name": "iPhone"})
        self.token = r.get_json()["token"]
        self.h = {phone.HEADER: self.token}

    def tearDown(self):
        self.stopping.set()
        self.tmp.cleanup()

    def test_every_api_route_needs_the_device_token(self):
        checked = 0
        for rule in self.app.url_map.iter_rules():
            path = rule.rule
            if not path.startswith("/api/") or path in phone.OPEN_PATHS:
                continue
            url = path.replace("<int:course_id>", "1").replace("<int:assignment_id>", "2")
            for method in rule.methods - {"HEAD", "OPTIONS"}:
                r = self.client.open(url, method=method, json={} if method == "POST" else None)
                self.assertEqual(r.status_code, 401, f"{method} {url}")
                r = self.client.open(url, method=method, json={} if method == "POST" else None,
                                     headers={phone.HEADER: "wrong"})
                self.assertEqual(r.status_code, 401, f"{method} {url} (bad token)")
                checked += 1
        self.assertGreater(checked, 12)

    def test_desktop_routes_do_not_exist_here(self):
        # 白名单靠构造:桌面那些会写东西、会动本机的接口在这个应用里根本没有
        for method, path in [("POST", "/api/prefs"), ("POST", "/api/mail/seen"),
                             ("POST", "/api/files/open"), ("POST", "/api/open"),
                             ("POST", "/api/memos"), ("POST", "/api/today/action"),
                             ("POST", "/api/schedule/item"), ("POST", "/api/phone/pair"),
                             ("GET", "/api/prefs"), ("GET", "/api/phone")]:
            r = self.client.open(path, method=method, json={}, headers=self.h)
            self.assertIn(r.status_code, (404, 405), f"{method} {path}")

    def test_static_files_and_no_traversal(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"NEU Helper", r.data)
        self.assertEqual(self.client.get("/m.js").status_code, 200)
        self.assertEqual(self.client.get("/manifest.webmanifest").headers["Content-Type"],
                         "application/manifest+json")
        for bad in ("/../app.js", "/..%2Fapp.js", "/../../server.py", "/%2e%2e/index.html"):
            self.assertEqual(self.client.get(bad).status_code, 404, bad)
        self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"])

    def test_pair_errors(self):
        r = self.client.post("/api/pair", json={"code": "123456"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["error"], "no_code")
        self.assertEqual(self.client.post("/api/pair", json=["x"]).status_code, 400)
        self.assertEqual(self.client.get("/api/hello").get_json()["lang"], "zh")

    def test_me(self):
        d = self.client.get("/api/me", headers=self.h).get_json()
        self.assertEqual(d["device"]["name"], "iPhone")

    def test_today_payload(self):
        b = self.backend
        b.today_view.return_value = {
            "date": "2026-12-03",
            "items": [
                {"id": "canvas:assignment:9", "title": "HW", "source": "canvas",
                 "due": "2026-12-05T07:59:00+00:00", "reason": "canvas_pending",
                 "group": "upcoming", "status": "open", "allday": False,
                 "target": {"type": "url", "url": "https://x"}},
                {"id": "memo:1", "title": "done", "source": "memo", "due": "", "reason": "memo",
                 "group": "handled", "status": "done", "allday": False, "target": {}},
                {"id": "mail:a#1", "title": "Mail", "source": "mail", "due": "", "reason": "watched",
                 "group": "unscheduled", "status": "open", "allday": False,
                 "target": {"type": "mail", "id": "a#1"}},
            ],
            "counts": {},
            "sources": {"canvas": {"state": "success", "last_success": "x"}},
        }
        b.canvas_snapshot.return_value = {
            "hero": {"title": "HW", "course": "DS5110", "days": 1.5, "hours": 36, "due": "x"},
            "todo": [{"key": "assignment:9", "title": "HW ", "course_short": "DS5110",
                      "points": 50, "url": "https://x", "course_id": 7, "type": "assignment",
                      "plannable_id": 9, "due_utc": "2026-12-05T07:59:00Z"}],
        }
        d = self.client.get("/api/today", headers=self.h).get_json()
        ids = [x["id"] for x in d["items"]]
        self.assertNotIn("memo:1", ids)                      # 处理过的不发给手机
        hw = d["items"][0]
        self.assertEqual((hw["course"], hw["assignment_id"], hw["course_id"]), ("DS5110", 9, 7))
        self.assertEqual(d["items"][1]["mail_id"], "a#1")
        self.assertEqual(d["hero"]["due_iso"], "2026-12-05T07:59:00Z")
        self.assertNotIn("target", hw)

    def test_deadlines_lists_every_todo_sorted(self):
        self.backend.canvas_snapshot.return_value = {"todo": [
            {"key": "b", "title": "Later ", "due_utc": "2026-12-20T00:00:00Z", "type": "assignment",
             "plannable_id": 2, "course_id": 7, "submitted": False, "course_short": "CS5800"},
            {"key": "a", "title": "Soon", "due_utc": "2026-12-04T00:00:00Z", "type": "quiz",
             "plannable_id": 3, "course_id": 7, "submitted": True},
        ], "fetched_at_iso": "x"}
        d = self.client.get("/api/deadlines", headers=self.h).get_json()
        self.assertEqual([x["key"] for x in d["items"]], ["a", "b"])
        self.assertEqual(d["items"][1]["title"], "Later")
        self.assertEqual(d["items"][1]["assignment_id"], 2)
        self.assertIsNone(d["items"][0]["assignment_id"])         # 测验不是 assignment,没有详情可点

    def test_deadlines_add_missing_and_skip_duplicates(self):
        self.backend.canvas_snapshot.return_value = {"todo": [
            {"key": "assignment:2", "title": "HW", "due_utc": "2026-12-20T00:00:00Z", "type": "assignment",
             "plannable_id": 2, "course_id": 7}]}
        self.backend.missing_assignments.return_value = [
            {"key": "assignment:9", "title": "Discussion 1", "due_utc": "2026-12-02T07:59:00Z",
             "type": "assignment", "plannable_id": 9, "course_id": 7, "missing": True},
            {"key": "assignment:2", "title": "HW", "due_utc": "2026-12-20T00:00:00Z",
             "type": "assignment", "plannable_id": 2, "course_id": 7, "missing": True},
        ]
        d = self.client.get("/api/deadlines", headers=self.h).get_json()
        self.assertEqual([(x["title"], x["missing"]) for x in d["items"]],
                         [("Discussion 1", True), ("HW", False)])

    def test_canvas_missing_keeps_recent_past_due_only(self):
        from datetime import datetime, timedelta, timezone
        from canvas_api import CanvasClient
        now = datetime.now(timezone.utc)
        iso = lambda d: (now + timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")
        c = CanvasClient.__new__(CanvasClient)
        c.get_all = lambda *a, **k: [
            {"id": 1, "name": "yesterday", "due_at": iso(-1), "course_id": 7},
            {"id": 2, "name": "last spring", "due_at": iso(-250), "course_id": 7},   # 旧学期带过来的
            {"id": 3, "name": "other course", "due_at": iso(-2), "course_id": 99},
            {"id": 4, "name": "no due", "due_at": None, "course_id": 7},
        ]
        rows = c.missing({7})
        self.assertEqual([r["title"] for r in rows], ["yesterday"])
        self.assertEqual(rows[0]["key"], "assignment:1")

    def test_language_change_goes_to_the_computer(self):
        CALLS.clear()
        self.assertEqual(self.client.post("/api/lang", headers=self.h, json={"lang": "fr"}).status_code, 400)
        d = self.client.post("/api/lang", headers=self.h, json={"lang": "en"}).get_json()
        self.assertEqual(d, {"ok": True, "lang": "en"})
        self.assertEqual(CALLS, [("lang", "en")])

    def test_regenerate_brief(self):
        CALLS.clear()
        self.assertEqual(self.client.post("/api/briefings/regenerate", headers=self.h,
                                          json={"kind": "x"}).status_code, 400)
        self.assertTrue(self.client.post("/api/briefings/regenerate", headers=self.h,
                                         json={"kind": "mail"}).get_json()["started"])
        self.assertEqual(CALLS, [("brief", "mail")])

    def test_mail_filters_are_passed_through(self):
        b = self.backend
        b.list_messages.return_value = ([], 0)
        b.mail_fetcher.snapshot.return_value = {"unread": 3}
        b.mail_flags.watching.return_value = []
        b.box_counts.return_value = {"inbox": 10, "trash": 2, "person": {}}
        d = self.client.get("/api/mail?q=%20exam%20%20two%20&box=trash&tag=学业&level=9"
                            "&account=a1&person=必看&sort=level&unread=1&page=1",
                            headers=self.h).get_json()
        kw = b.list_messages.call_args.kwargs
        self.assertEqual(kw["query"], "exam two")
        self.assertEqual((kw["box"], kw["tag"], kw["min_level"], kw["account"], kw["person"],
                          kw["sort"], kw["unread_only"]),
                         ("trash", "学业", 3, "a1", "必看", "level", True))
        self.assertEqual(d["accounts"], [{"id": "a1", "label": "NEU"}])   # 不带密码
        self.assertEqual(d["boxes"], {"inbox": 10, "trash": 2})
        # 认不出的排序 / 箱子回到默认
        self.client.get("/api/mail?sort=evil&box=../x", headers=self.h)
        kw = b.list_messages.call_args.kwargs
        self.assertEqual((kw["sort"], kw["box"]), ("date_desc", "in"))

    def test_mail_body_drops_local_paths(self):
        d = self.client.get("/api/mail/body?id=a%231", headers=self.h).get_json()
        self.assertEqual(d["files"], [{"name": "a.pdf", "size": 3}])
        self.assertNotIn("secret", json.dumps(d))

    def test_schedule_rejects_bad_week(self):
        self.assertEqual(self.client.get("/api/schedule?week=../x", headers=self.h).status_code, 400)

    def test_chat_send_and_busy(self):
        sess = self.backend.phone_chat
        r = self.client.post("/api/chat", headers=self.h,
                             json={"message": "这周有什么要交的", "context": [{"kind": "mail", "title": "x"}, "bad"]})
        self.assertTrue(r.get_json()["ok"])
        msg, fallback = sess.sent[-1]
        self.assertTrue(msg.startswith("<关联对象>"))
        self.assertIn("这周有什么要交的" + phone.PHONE_NOTE, msg)
        # 存档里只有用户原话,不带给模型的那句提示
        self.assertNotIn("手机上问的", self.client.get("/api/chat", headers=self.h).get_json()["messages"][-1]["text"])
        st = self.client.get("/api/chat", headers=self.h).get_json()
        self.assertEqual(st["messages"][-1]["text"], "这周有什么要交的")
        sess.busy = True
        r = self.client.post("/api/chat", headers=self.h, json={"message": "again"})
        self.assertFalse(r.get_json()["ok"])
        self.assertEqual(self.client.post("/api/chat", headers=self.h, json={"message": "  "}).get_json()["ok"], False)

    def test_chat_language_follows_the_phone(self):
        sess = self.backend.phone_chat
        self.client.post("/api/chat", headers=self.h, json={"message": "hi", "lang": "en"})
        self.assertTrue(sess.sent[-1][0].endswith("<reply:en>"))
        # 认不出的语言就按电脑的(reply_note 不带参数)
        self.client.post("/api/chat", headers=self.h, json={"message": "hi", "lang": "fr"})
        self.assertTrue(sess.sent[-1][0].endswith("<reply:None>"))

    def test_me_reports_desktop_theme_and_unpair_revokes_only_itself(self):
        other_code = self.backend.phone_devices.issue_code()["code"]
        other = self.client.post("/api/pair", json={"code": other_code, "name": "iPad"}).get_json()["token"]
        d = self.client.get("/api/me", headers=self.h).get_json()
        self.assertIn("theme", d)
        self.assertTrue(self.client.post("/api/me/unpair", headers=self.h, json={}).get_json()["ok"])
        self.assertEqual(self.client.get("/api/me", headers=self.h).status_code, 401)
        self.assertEqual(self.client.get("/api/me", headers={phone.HEADER: other}).status_code, 200)

    def test_new_chat_and_open_history(self):
        store = self.backend.phone_chats
        first = store.active_id()
        store.add(first, "user", "hi")
        store.set_session(first, "sess-1")
        d = self.client.post("/api/chat/new", headers=self.h, json={}).get_json()
        self.assertNotEqual(d["chat_id"], first)
        d = self.client.post("/api/chats/open", headers=self.h, json={"id": first}).get_json()
        self.assertEqual(d["chat_id"], first)
        self.assertEqual(self.backend.phone_chat.session_id, "sess-1")
        self.assertEqual(self.client.post("/api/chats/open", headers=self.h,
                                          json={"id": "nope"}).status_code, 404)

    def _events(self, chunks, n):
        out = []
        deadline = time.time() + 5
        while len(out) < n and time.time() < deadline:
            c = next(chunks)
            c = c.decode() if isinstance(c, bytes) else c
            for line in c.split("\n"):
                if line.startswith("data: "):
                    out.append(json.loads(line[6:]))
        return out

    def test_stream_sends_text_by_offset(self):
        sess = self.backend.phone_chat
        sess.busy = True
        sess.last_text = "你好"
        # 连上之前攒下的旧事件(上一轮的 delta / done)不该发给新连接
        sess.events.extend([{"kind": "delta", "text": "旧"}, {"kind": "done"}])
        r = self.client.get("/api/chat/stream", headers=self.h, buffered=False)
        chunks = iter(r.response)
        first = next(chunks)
        self.assertIn(": open", first.decode() if isinstance(first, bytes) else first)
        ev = self._events(chunks, 1)
        self.assertEqual(ev[0], {"kind": "text", "at": 0, "text": "你好", "channel": "phone"})
        sess.last_text = "你好,世界"
        sess.events.append({"kind": "delta", "text": ",世界"})   # delta 不转发
        sess.events.append({"kind": "done"})
        ev = self._events(chunks, 2)
        self.assertEqual(ev[0]["at"], 2)
        self.assertEqual(ev[0]["text"], ",世界")
        self.assertEqual(ev[1]["kind"], "done")                  # 正文在 done 前面
        # 新一轮:last_text 清零重长
        sess.last_text = "再"
        sess.events.append({"kind": "start"})
        ev = self._events(chunks, 2)
        self.assertEqual(ev[0], {"kind": "text", "at": 0, "text": "再", "channel": "phone"})
        self.assertEqual(ev[1]["kind"], "start")
        self.stopping.set()
        r.close()


class PhoneServerTests(unittest.TestCase):
    def test_start_serve_stop(self):
        with tempfile.TemporaryDirectory(prefix="phone-test-", dir=ROOT) as folder:
            backend = make_backend(Path(folder))
            srv = phone.PhoneServer(lambda stopping: phone.create_app(backend, make_host(stopping)))
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            self.assertTrue(srv.start(port))
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/hello", timeout=5) as r:
                    self.assertEqual(json.loads(r.read())["app"], "NEU Helper")
                self.assertEqual(srv.state(), {"running": True, "port": port, "error": ""})
            finally:
                srv.stop()
            self.assertFalse(srv.state()["running"])
            # 端口被占用时报错而不是抛异常
            with socket.socket() as busy:
                busy.bind(("127.0.0.1", 0))
                busy.listen(1)
                taken = busy.getsockname()[1]
                self.assertFalse(srv.start(taken))
                self.assertIn(str(taken), srv.error)


class DesktopSideTests(unittest.TestCase):
    """server.py 不 import,只看源码。"""

    @classmethod
    def setUpClass(cls):
        cls.src = (ROOT / "server.py").read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.src)

    def _func(self, name):
        for n in self.tree.body:
            if isinstance(n, ast.FunctionDef) and n.name == name:
                return ast.get_source_segment(self.src, n)
        self.fail(f"server.py 里没有 {name}")

    def test_desktop_stream_does_not_drain_phone_session(self):
        # 桌面那条 SSE 要是也去 drain 手机那条会话,两边会互相抢事件
        self.assertNotIn("phone_chat", self._func("api_chat_stream"))

    def test_phone_is_off_by_default(self):
        for n in self.tree.body:
            if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "DEFAULT_PREFS" for t in n.targets):
                keys = {k.value: v for k, v in zip(n.value.keys, n.value.values)
                        if isinstance(k, ast.Constant)}
                self.assertIs(keys["phoneOn"].value, False)
                return
        self.fail("没找到 DEFAULT_PREFS")

    def test_pair_code_goes_in_the_fragment(self):
        # 配对码放在 # 后面,不会出现在任何请求行或日志里
        self.assertIn('"/#pair="', self._func("phone_state"))


if __name__ == "__main__":
    unittest.main()
