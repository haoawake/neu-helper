# -*- coding: utf-8 -*-
"""手机版:同一个后端的第二个入口 —— 只读,外加对话。

## 为什么另起一个应用,而不是把桌面那个服务放出去

桌面那个服务(server.app)有七十来个接口,一多半是写:改设置、删存档、
标已读、在本机打开文件、挪窗口。它只听 127.0.0.1,靠一个每次启动都换的
口令守着,前提是"只有这台电脑上的这个窗口会来敲门"。

手机是从网络另一头来的。与其在七十个接口里挑哪些能放、哪些不能放(漏一个
就是漏洞),不如**另起一个 Flask 应用,里面只写手机要的那十几个**。桌面的
接口在这里根本不存在 —— 白名单是靠构造保证的,不是靠逐条检查。

## 网络

这个服务同样只听 127.0.0.1。手机进来靠 Tailscale:`tailscale serve`
把 https://<本机>.ts.net 转到这个端口。于是

- 只有同一个 tailnet 里的设备(你自己登录过的手机)摸得到它
- HTTPS 是 Tailscale 发的证书 —— iOS 的"添加到主屏幕"、Service Worker
  都要求安全上下文
- 这台电脑不会在任何网卡上多开一个端口

## 配对

每台手机一个长期口令。电脑上点「生成配对码」出一个 6 位数(10 分钟有效、
输错 5 次作废),手机输进去换到口令,存在手机自己的 localStorage 里。
落盘的只有口令的 sha256 —— 存档文件被人看到也冒充不了手机。

iOS 上"Safari 里打开的网页"和"添加到主屏幕的那一个"存储是分开的,
主屏幕那个第一次打开还要再配一次。配对码设计成 6 位数字,就是为了能手敲。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import shutil
import subprocess
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from flask import Flask, Response, abort, g, jsonify, request, send_from_directory

from desktop import NO_WINDOW

DEFAULT_PORT = 47321
CODE_TTL = 600          # 配对码几秒内有效
CODE_TRIES = 5          # 输错几次作废
MAX_DEVICES = 10        # 最多记几台(超了挤掉最久没用的)
SEEN_EVERY = 300        # last_seen 最多几秒落一次盘 —— 每个请求都写盘没必要
MAIL_PER_PAGE = 30
HEADER = "X-NEU-Device"
# 附在手机发来的每个问题后面。模型看不出消息是从哪个窗口来的,
# 而手机屏幕上一张宽表格就得左右拖着看
PHONE_NOTE = "\n\n(这条是在手机上问的:屏幕窄,回答尽量短,别用宽表格。)"

# 不用口令也能访问的两个:打招呼(只回界面语言)和配对本身
OPEN_PATHS = {"/api/hello", "/api/pair"}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ════════════════════════════════════════════════════════════ 配对

class PairError(Exception):
    """配对没成。reason 给前端分辨:no_code / expired / wrong / locked。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class DeviceStore:
    """配过对的手机,外加当前那一个配对码(只在内存里)。"""

    def __init__(self, path: Path, clock=time.time):
        self.path = Path(path)
        self._clock = clock
        self._lock = threading.RLock()
        self._devices: list[dict] = []
        self._code: dict | None = None
        self._load()

    def _load(self) -> None:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8-sig"))
            devs = d.get("devices") if isinstance(d, dict) else None
            if isinstance(devs, list):
                self._devices = [x for x in devs
                                 if isinstance(x, dict) and x.get("hash") and x.get("id")]
        except FileNotFoundError:
            pass
        except Exception:
            # 坏了就当没配过 —— 改名留证据。后果只是手机要重新配一次
            try:
                self.path.replace(self.path.with_suffix(".bad"))
            except Exception:
                pass

    def _save(self) -> None:
        # 下划线开头的是内存里的节流时间戳,不落盘
        keep = [{k: v for k, v in d.items() if not k.startswith("_")} for d in self._devices]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"devices": keep}, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def _public(d: dict) -> dict:
        return {k: d.get(k) for k in ("id", "name", "created", "last_seen")}

    # ------------------------------------------------------------ 配对码

    def issue_code(self) -> dict:
        """出一个新码。旧的立刻作废 —— 同一时刻只有一个码有效。"""
        with self._lock:
            code = f"{secrets.randbelow(10 ** 6):06d}"
            self._code = {"code": code, "expires": self._clock() + CODE_TTL, "tries": 0}
            return self.pending_code()

    def pending_code(self) -> dict | None:
        with self._lock:
            c = self._code
            if not c:
                return None
            left = c["expires"] - self._clock()
            if left <= 0:
                self._code = None
                return None
            return {"code": c["code"], "seconds_left": int(left)}

    def cancel_code(self) -> None:
        with self._lock:
            self._code = None

    def redeem(self, code: str, name: str = "") -> tuple[str, dict]:
        """拿配对码换口令。返回 (口令原文, 设备)。口令原文只在这一刻出现一次。"""
        code = re.sub(r"\D", "", str(code or ""))
        with self._lock:
            c = self._code
            if not c:
                raise PairError("no_code")
            if self._clock() > c["expires"]:
                self._code = None
                raise PairError("expired")
            if not hmac.compare_digest(code, c["code"]):
                c["tries"] += 1
                if c["tries"] >= CODE_TRIES:
                    self._code = None
                    raise PairError("locked")
                raise PairError("wrong")
            self._code = None
            token = secrets.token_urlsafe(32)
            now = _now_iso()
            dev = {"id": secrets.token_hex(4),
                   "name": (" ".join(str(name or "").split()))[:40] or "手机",
                   "hash": _hash(token), "created": now, "last_seen": now}
            self._devices.append(dev)
            if len(self._devices) > MAX_DEVICES:
                self._devices.sort(key=lambda d: d.get("last_seen") or "")
                self._devices = self._devices[-MAX_DEVICES:]
            self._save()
            return token, self._public(dev)

    # ------------------------------------------------------------ 口令

    def check(self, token: str) -> dict | None:
        if not token:
            return None
        h = _hash(token)
        with self._lock:
            for d in self._devices:
                if hmac.compare_digest(d["hash"], h):
                    now = self._clock()
                    if now - d.get("_seen_ts", 0) >= SEEN_EVERY:
                        d["_seen_ts"] = now
                        d["last_seen"] = _now_iso()
                        try:
                            self._save()
                        except OSError:
                            pass
                    return self._public(d)
        return None

    def devices(self) -> list[dict]:
        with self._lock:
            out = [self._public(d) for d in self._devices]
        return sorted(out, key=lambda d: d.get("last_seen") or "", reverse=True)

    def revoke(self, dev_id: str) -> bool:
        with self._lock:
            n = len(self._devices)
            self._devices = [d for d in self._devices if d["id"] != dev_id]
            if len(self._devices) == n:
                return False
            self._save()
            return True

    def revoke_all(self) -> int:
        with self._lock:
            n = len(self._devices)
            self._devices = []
            self._code = None
            self._save()
            return n


# ════════════════════════════════════════════════════════════ 对话事件分发

class Hub:
    """把一条 ChatSession 的事件分给每一台连着的手机。

    ChatSession.drain() 是"取走就没了"。两台设备(手机 + iPad)各自去 drain,
    一段回答会被撕成两半,一边一截。所以这里统一取、再抄给每个订阅者。
    """

    def __init__(self, source):
        self.source = source
        self._subs: list[deque] = []
        self._lock = threading.Lock()

    def subscribe(self) -> deque:
        q: deque = deque()
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: deque) -> None:
        with self._lock:
            self._subs = [x for x in self._subs if x is not q]

    def take(self, q: deque) -> list[dict]:
        with self._lock:
            evs = self.source.drain()
            if evs:
                for s in self._subs:
                    s.extend(evs)
            out = list(q)
            q.clear()
        return out


# ════════════════════════════════════════════════════════════ Tailscale

_TS_CANDIDATES = (
    r"C:\Program Files\Tailscale\tailscale.exe",
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    "/usr/local/bin/tailscale",
    "/opt/homebrew/bin/tailscale",
)


def tailscale_exe() -> str | None:
    exe = shutil.which("tailscale")
    if exe:
        return exe
    for cand in _TS_CANDIDATES:
        if Path(cand).exists():
            return cand
    return None


def _run(argv: list[str], timeout: float) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, timeout=timeout,
                           creationflags=NO_WINDOW)
        out = (p.stdout or b"") + (p.stderr or b"")
        return p.returncode, out.decode("utf-8", "replace")
    except subprocess.TimeoutExpired as exc:
        # 超时时拿到的永远是 bytes(和 text= 无关),也可能是 None
        out = (exc.stdout or b"") + (exc.stderr or b"")
        if isinstance(out, str):
            return -1, out
        return -1, out.decode("utf-8", "replace")
    except OSError as exc:
        return -2, str(exc)


def parse_tailscale(status: dict | None, serve: dict | None, port: int) -> dict:
    """从 `tailscale status --json` 和 `tailscale serve status --json` 里读出
    界面要的那几样。纯函数,好测。"""
    st = status if isinstance(status, dict) else {}
    me = st.get("Self") if isinstance(st.get("Self"), dict) else {}
    out = {"installed": True, "state": str(st.get("BackendState") or ""),
           "dns": str(me.get("DNSName") or "").rstrip("."),
           "serving": False, "url": ""}
    web = (serve or {}).get("Web") if isinstance(serve, dict) else None
    want = re.compile(rf"^(?:https?://)?(?:127\.0\.0\.1|localhost):{int(port)}/?$")
    for hostport, cfg in (web or {}).items():
        handlers = (cfg or {}).get("Handlers") if isinstance(cfg, dict) else None
        for path, h in (handlers or {}).items():
            proxy = str((h or {}).get("Proxy") or "") if isinstance(h, dict) else ""
            if want.match(proxy) or proxy == str(port):
                host, _, p = str(hostport).rpartition(":")
                host = host or str(hostport)
                out["serving"] = True
                out["url"] = ("https://" + host + ("" if p in ("", "443") else ":" + p)
                              + (path if path.startswith("/") else "/" + path))
    return out


def tailscale_status(port: int) -> dict:
    exe = tailscale_exe()
    if not exe:
        return {"installed": False, "state": "", "dns": "", "serving": False, "url": ""}
    code, out = _run([exe, "status", "--json"], 6)
    try:
        st = json.loads(out)
    except ValueError:
        st = None
    if st is None:
        return {"installed": True, "state": "NotRunning", "dns": "", "serving": False,
                "url": "", "error": out.strip()[:300]}
    serve = None
    if st.get("BackendState") == "Running":
        _, out2 = _run([exe, "serve", "status", "--json"], 6)
        try:
            serve = json.loads(out2) if out2.strip() else {}
        except ValueError:
            serve = {}
    return parse_tailscale(st, serve, port)


_ENABLE_LINK = re.compile(r"https://login\.tailscale\.com/\S+")


def tailscale_publish(port: int) -> dict:
    """`tailscale serve --bg`:把 https://<本机>.ts.net 转到手机服务的端口。

    tailnet 没开 HTTPS 的话,CLI 会打出一个让你去后台开的链接然后一直等 ——
    等到超时就把那个链接交给界面。
    """
    exe = tailscale_exe()
    if not exe:
        return {"ok": False, "output": "没装 Tailscale", "enable_url": ""}
    code, out = _run([exe, "serve", "--bg", f"http://127.0.0.1:{int(port)}"], 25)
    link = _ENABLE_LINK.search(out)
    return {"ok": code == 0 and not link, "output": out.strip()[-800:],
            "enable_url": link.group(0) if link else ""}


def tailscale_unpublish() -> dict:
    exe = tailscale_exe()
    if not exe:
        return {"ok": False, "output": "没装 Tailscale"}
    code, out = _run([exe, "serve", "--https=443", "off"], 15)
    return {"ok": code == 0, "output": out.strip()[-800:]}


# ════════════════════════════════════════════════════════════ 二维码

def qr_svg(text: str) -> str | None:
    """配对链接画成二维码。`qrcode` 没装就返回 None,界面退回只显示链接。

    只拿它的矩阵、自己拼 SVG:不碰它的图片工厂,也就不牵扯 PIL
    (打包时 PIL 是刻意排掉的)。
    """
    try:
        import qrcode
        from qrcode.constants import ERROR_CORRECT_M
    except Exception:
        return None
    q = qrcode.QRCode(border=2, error_correction=ERROR_CORRECT_M)
    q.add_data(text)
    q.make(fit=True)
    m = q.get_matrix()
    n = len(m)
    path = "".join(f"M{x} {y}h1v1h-1z"
                   for y, row in enumerate(m) for x, v in enumerate(row) if v)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" '
            f'shape-rendering="crispEdges"><rect width="{n}" height="{n}" fill="#fff"/>'
            f'<path d="{path}" fill="#000"/></svg>')


# ════════════════════════════════════════════════════════════ 数据整形

def _mail_row(m: dict) -> dict:
    r = m.get("rank") or {}
    return {
        "id": m.get("id"), "from": m.get("from") or "", "subject": m.get("subject") or "",
        "date_local": m.get("date_local") or "", "ts": m.get("ts") or "",
        "unread": bool(m.get("unread")), "star": bool(m.get("star")),
        "done": bool(m.get("done")), "star_days": m.get("star_days"),
        "person": m.get("person") or "", "account": m.get("account_label") or "",
        "files": len(m.get("files") or []), "dated": bool(m.get("dated")),
        "web_url": m.get("web_url") or "",
        "rank": {k: r.get(k) for k in ("level", "label", "icon", "summary", "tags",
                                       "pending", "why")},
    }


def _latest_briefing(store) -> dict | None:
    try:
        idx = store.index()
    except Exception:
        return None
    if not idx:
        return None
    day = idx[0]["date"]
    b = store.get(day) or {}
    if not b.get("text"):
        return None
    return {"date": day, "text": b.get("text", ""), "generated_at": b.get("generated_at", "")}


def today_payload(backend, read_prefs) -> dict:
    v = backend.today_view()
    snap = backend.canvas_snapshot() or {}
    todo = {"canvas:" + str(t.get("key")): t for t in snap.get("todo") or []}
    items = []
    for r in v.get("items") or []:
        if r.get("group") == "handled":
            continue
        x = {k: r.get(k) for k in ("id", "title", "source", "due", "reason", "group",
                                   "status", "allday")}
        tgt = r.get("target") or {}
        t = todo.get(r.get("id"))
        if t:
            x.update(course=t.get("course_short"), points=t.get("points"),
                     url=t.get("url"), course_id=t.get("course_id"),
                     assignment_id=(t.get("plannable_id")
                                    if t.get("type") == "assignment" else None))
        if tgt.get("type") == "mail":
            x["mail_id"] = tgt.get("id")
        elif tgt.get("type") == "url" and not x.get("url"):
            x["url"] = tgt.get("url")
        items.append(x)
    canvas = (v.get("sources") or {}).get("canvas") or {}
    hero = dict(snap["hero"]) if isinstance(snap.get("hero"), dict) else None
    if hero:
        # 仪表盘里的 due 是给桌面看的本地字符串(Windows 上还带一长串时区名),
        # 手机自己按 ISO 时间排版
        hit = next((t for t in snap.get("todo") or []
                    if str(t.get("title") or "").strip() == hero.get("title")
                    and t.get("course_short") == hero.get("course")), None)
        hero["due_iso"] = (hit or {}).get("due_utc") or ""
    return {
        "date": v.get("date"),
        "items": items,
        "counts": v.get("counts") or {},
        "hero": hero,
        "canvas": {"state": canvas.get("state"), "last_success": canvas.get("last_success"),
                   "message": canvas.get("message") or ""},
        "briefing": _latest_briefing(backend.briefing_store),
        "mail_briefing": _latest_briefing(backend.mail_brief_store),
        # 正在重新生成吗 —— 手机上点了「重新生成」之后靠它转圈、等结果
        "briefing_busy": bool(backend.brief_session.is_busy()),
        "mail_briefing_busy": bool(backend.mail_brief_session.is_busy()),
    }


def deadlines_payload(backend) -> dict:
    """作业 DDL:仪表盘那份待办(Canvas planner,往后看 upcomingDays 天)。

    和今日清单的区别:今日清单只看 7 天、混着邮件和日程;这里只有作业,
    看得更远,交过的也列出来(标成已交),一眼看全这一阵子要交什么。
    """
    snap = backend.canvas_snapshot() or {}
    if snap.get("error"):
        return {"error": snap.get("message") or snap.get("error"), "items": []}
    keep = ("key", "title", "course_short", "course_id", "due_utc", "points", "submitted",
            "graded", "dismissed", "url", "type")
    items = []
    seen = set()
    # 待办只从今天往后看;过了截止还没交的另外补上(Canvas 判的 missing,最近 30 天)
    for t in list(snap.get("todo") or []) + list(backend.missing_assignments() or []):
        title = str(t.get("title") or "").strip()
        sig = (t.get("course_id"), title.lower())
        if t.get("key") in seen or sig in seen:
            continue
        seen.update({t.get("key"), sig})
        x = {k: t.get(k) for k in keep}
        x["title"] = title
        x["missing"] = bool(t.get("missing"))
        x["assignment_id"] = t.get("plannable_id") if t.get("type") == "assignment" else None
        items.append(x)
    items.sort(key=lambda x: x.get("due_utc") or "9999")
    return {"error": None, "items": items, "fetched_at": snap.get("fetched_at_iso")}


def schedule_payload(backend, read_prefs, week: str) -> dict:
    v = backend.schedule_view(week)
    p = read_prefs()
    items = v.get("items") or []
    if p.get("schedMemos") is False:
        items = [x for x in items if x.get("kind") != "memo"]
    if p.get("schedMail") is False:
        items = [x for x in items if x.get("kind") != "mail"]
    keep = ("id", "kind", "title", "course", "who", "weekday", "date", "start", "end",
            "place", "url", "note", "mid")
    # 课表按仪表盘那份课程列表把 id 换成课号;刚启动、仪表盘还没拉的时候那份是空的,
    # 格子里就成了 "261105"。手机这边拿上次落盘的课程列表补上
    short = {str(c.get("id")): c.get("short") or c.get("code")
             for c in (backend.canvas_snapshot() or {}).get("courses") or []}

    def fix(x: dict) -> dict:
        y = {k: x.get(k) for k in keep}
        if str(y.get("course") or "") in short:
            y["course"] = short[str(y["course"])]
        return y

    notes = []
    for n in v.get("notes") or []:
        n = dict(n)
        if str(n.get("course") or "") in short:
            n["course"] = short[str(n["course"])]
        notes.append(n)
    return {
        "items": [fix(x) for x in items],
        "allday": [fix(x) for x in (v.get("allday") or [])]
        if p.get("schedMail") is not False else [],
        "notes": notes,
        "courses": v.get("courses") or [],
    }


def grades_payload(backend) -> dict:
    snap = backend.canvas_snapshot() or {}
    if not snap.get("courses"):
        snap = backend.dashboard() or {}
    if snap.get("error"):
        return {"error": snap.get("message") or snap.get("error"), "courses": []}
    out = []
    for c in snap.get("courses") or []:
        out.append({"id": c.get("id"), "short": c.get("short") or c.get("code"),
                    "name": c.get("name"), "score": c.get("current_score"),
                    "letter": c.get("current_grade")})
    # 学分课排前面(和桌面"课程速查"的口径一样:CS/DS 开头的)
    out.sort(key=lambda c: (0 if str(c["short"] or "").startswith(("CS", "DS")) else 1))
    return {"error": None, "courses": out, "fetched_at": snap.get("fetched_at_iso")}


def course_grades_payload(backend, course_id: int) -> dict:
    d = backend.course(course_id)
    if d.get("error"):
        return {"error": d.get("message") or d.get("error")}
    keep = ("id", "name", "due_local", "due_utc", "days_left", "points", "score", "state",
            "submitted", "late", "missing", "url")
    return {"error": None, "id": d.get("id"), "short": d.get("short"), "name": d.get("name"),
            "url": d.get("url"), "score": d.get("score"),
            "assignments": [{k: a.get(k) for k in keep} for a in d.get("assignments") or []]}


# ════════════════════════════════════════════════════════════ 手机那个应用

def create_app(backend, host) -> Flask:
    """host 是 server 那边交过来的几样东西(避免反向 import server):

    gui_dir · read_prefs() · context_prefix(ctx) · reply_note(lang) ·
    mail_body(mid) -> (dict, status) · accounts() · set_lang(lang) ·
    regen_brief(kind) · version · stopping(threading.Event)
    """
    app = Flask("neu_helper_phone", static_folder=None)
    mdir = Path(host.gui_dir) / "m"
    hub = Hub(backend.phone_chat)

    @app.before_request
    def _guard():
        if not request.path.startswith("/api/") or request.path in OPEN_PATHS:
            return None
        dev = backend.phone_devices.check(request.headers.get(HEADER, ""))
        if not dev:
            abort(401)
        g.device = dev
        return None

    @app.after_request
    def _headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.errorhandler(401)
    def _unauth(_e):
        return jsonify({"ok": False, "error": "unpaired"}), 401

    # ------------------------------------------------------------ 静态

    @app.get("/")
    def index():
        resp = send_from_directory(mdir, "index.html")
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/manifest.webmanifest")
    def manifest():
        resp = send_from_directory(mdir, "manifest.webmanifest")
        resp.headers["Content-Type"] = "application/manifest+json"
        return resp

    @app.get("/sw.js")
    def sw():
        resp = send_from_directory(mdir, "sw.js")
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/<path:name>")
    def static_file(name: str):
        return send_from_directory(mdir, name)

    # ------------------------------------------------------------ 不用口令的两个

    @app.get("/api/hello")
    def hello():
        return jsonify({"app": "NEU Helper", "lang": host.read_prefs().get("lang") or "zh"})

    @app.post("/api/pair")
    def pair():
        d = request.get_json(silent=True) or {}
        if not isinstance(d, dict):
            return jsonify({"ok": False, "error": "bad_request"}), 400
        try:
            token, dev = backend.phone_devices.redeem(d.get("code"), d.get("name") or "")
        except PairError as exc:
            return jsonify({"ok": False, "error": exc.reason}), 429 if exc.reason == "locked" else 400
        return jsonify({"ok": True, "token": token, "device": dev})

    # ------------------------------------------------------------ 看

    @app.get("/api/me")
    def me():
        # 语言和主题报的是**电脑上的**设置 —— 手机选「跟随电脑」时照它来
        p = host.read_prefs()
        return jsonify({"device": g.device, "lang": p.get("lang") or "zh",
                        "theme": p.get("theme") or "auto",
                        "version": host.version, "now": _now_iso()})

    @app.post("/api/me/unpair")
    def me_unpair():
        """手机上点「退出配对」:作废的只是它自己的口令。"""
        backend.phone_devices.revoke(g.device["id"])
        return jsonify({"ok": True})

    # ------------------------------------------------------------ 会改电脑的两个
    #
    # 手机原则上只读。这两个是例外,而且是用户要的:
    # - 语言只有一份,手机和电脑同步 —— 在手机上切,电脑也跟着切
    # - 简报按生成那一刻的语言写死,换了语言想看新的,只能重新生成一份

    @app.post("/api/lang")
    def set_lang():
        d = request.get_json(silent=True) or {}
        lang = d.get("lang") if isinstance(d, dict) else None
        if lang not in ("zh", "en"):
            return jsonify({"ok": False, "error": "bad lang"}), 400
        p = host.set_lang(lang)
        return jsonify({"ok": True, "lang": p.get("lang")})

    @app.post("/api/briefings/regenerate")
    def regen_brief():
        d = request.get_json(silent=True) or {}
        kind = d.get("kind") if isinstance(d, dict) else None
        if kind not in ("study", "mail"):
            return jsonify({"started": False, "reason": "bad kind"}), 400
        return jsonify(host.regen_brief(kind))

    @app.get("/api/today")
    def api_today():
        return jsonify(today_payload(backend, host.read_prefs))

    @app.post("/api/refresh")
    def api_refresh():
        """下拉刷新:重拉 Canvas、收一轮邮件。和桌面上点刷新是同一件事。"""
        return jsonify({"started": bool(backend.refresh_today())})

    @app.get("/api/schedule")
    def api_schedule():
        week = request.args.get("week", "")
        if week and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", week):
            return jsonify({"error": "bad week"}), 400
        return jsonify(schedule_payload(backend, host.read_prefs, week))

    @app.get("/api/grades")
    def api_grades():
        return jsonify(grades_payload(backend))

    @app.get("/api/deadlines")
    def api_deadlines():
        return jsonify(deadlines_payload(backend))

    @app.get("/api/grades/<int:course_id>")
    def api_course_grades(course_id: int):
        d = course_grades_payload(backend, course_id)
        return jsonify(d), (502 if d.get("error") else 200)

    @app.get("/api/assignment/<int:course_id>/<int:assignment_id>")
    def api_assignment(course_id: int, assignment_id: int):
        d = backend.assignment(course_id, assignment_id)
        return jsonify(d), (502 if d.get("error") else 200)

    @app.get("/api/mail")
    def api_mail():
        """邮件列表,带搜索和筛选。参数和桌面那一套对应:

        q 关键词(空格分开、都要出现)· box in|trash · unread · star ·
        tag 标签 · level 最低级别 · account 账号 · person 发件人分组 ·
        sort date_desc|date_asc|level
        """
        a = request.args
        try:
            page = max(1, int(a.get("page") or 1))
        except ValueError:
            page = 1
        try:
            level = max(0, min(3, int(a.get("level") or 0)))
        except ValueError:
            level = 0
        prefs = host.read_prefs()
        sort = a.get("sort") if a.get("sort") in ("date_desc", "date_asc", "level") \
            else (prefs.get("mailSort") or "date_desc")
        msgs, total = backend.list_messages(
            per=MAIL_PER_PAGE, page=page,
            box="trash" if a.get("box") == "trash" else "in",
            sort=sort,
            unread_only=a.get("unread") == "1",
            star_only=a.get("star") == "1",
            tag=str(a.get("tag") or "")[:40],
            min_level=level,
            account=str(a.get("account") or "") or None,
            person=str(a.get("person") or "")[:40],
            query=" ".join(str(a.get("q") or "").split())[:100])
        pages = max(1, (total + MAIL_PER_PAGE - 1) // MAIL_PER_PAGE)
        st = backend.mail_fetcher.snapshot()
        out = {"messages": [_mail_row(m) for m in msgs], "total": total,
               "page": min(page, pages), "pages": pages, "sort": sort,
               "watching": len(backend.mail_flags.watching()),
               "unread": st.get("unread"), "updated": st.get("updated")}
        if page == 1:
            # 筛选面板要的选项:账号、标签目录、分组、两个箱子各多少封
            out["accounts"] = [{"id": x.get("id"), "label": x.get("label")}
                               for x in host.accounts()]
            out["tags"] = list(prefs.get("mailTags") or [])
            out["groups"] = list(prefs.get("mailGroups") or [])
            try:
                b = backend.box_counts()
                out["boxes"] = {"inbox": b.get("inbox"), "trash": b.get("trash")}
            except Exception:
                out["boxes"] = {}
        return jsonify(out)

    @app.get("/api/mail/one")
    def api_mail_one():
        m = backend.mail.get(request.args.get("id") or "")
        if not m:
            return jsonify({"ok": False, "error": "gone"}), 404
        return jsonify({"ok": True, "message": _mail_row(backend.rate_messages([m])[0])})

    @app.get("/api/mail/body")
    def api_mail_body():
        # 只取正文,**不标已读**:标已读是桌面上点开一封信时前端另发的请求,
        # 手机这边是只读的
        d, status = host.mail_body(request.args.get("id") or "")
        keep = {k: d.get(k) for k in ("ok", "error", "id", "text", "links")}
        keep["files"] = [{"name": f.get("name"), "size": f.get("size")}
                         for f in d.get("files") or [] if isinstance(f, dict)]
        return jsonify(keep), status

    # ------------------------------------------------------------ 对话

    store = backend.phone_chats
    sess = backend.phone_chat

    def _chat_state():
        cid = store.active_id()
        c = store.get(cid) or {}
        busy = sess.is_busy()
        return {"chat_id": cid, "title": c.get("title") or "新对话",
                "messages": [{"role": m.get("role"), "text": m.get("text"),
                              "at": m.get("at"), "ctx": m.get("ctx") or []}
                             for m in c.get("messages") or []],
                "busy": busy, "partial": sess.last_text if busy else "",
                "cost": round(float(c.get("cost") or 0.0), 4)}

    @app.get("/api/chat")
    def chat_get():
        return jsonify(_chat_state())

    @app.post("/api/chat")
    def chat_send():
        d = request.get_json(silent=True) or {}
        if not isinstance(d, dict):
            return jsonify({"ok": False, "message": "bad_request"}), 400
        msg = str(d.get("message") or "")
        # 手机可以单独选语言(设置 → 语言),和电脑上的不一样;没给就按电脑的
        lang = d.get("lang") if d.get("lang") in ("zh", "en") else None
        ctx = d.get("context") or []
        if not isinstance(ctx, list):
            ctx = []
        ctx = [x for x in ctx if isinstance(x, dict)][:6]
        if not msg.strip():
            return jsonify({"ok": False, "message": "空消息"})
        if sess.is_busy():
            return jsonify({"ok": False, "message": "上一个问题还在回答"})
        cid = store.active_id()
        store.add(cid, "user", msg, ctx=ctx)
        backend.mark_hot()
        # 手机那句提示放在语言提示前面 —— reply_note 必须是最后一句(它要压过
        # CLAUDE.md 开头的"全程用中文",见 applang)
        sess.send_async(host.context_prefix(ctx) + msg + PHONE_NOTE + host.reply_note(lang),
                        fallback_context=store.context_block(cid))
        return jsonify({"ok": True, "chat_id": cid})

    @app.post("/api/chat/new")
    def chat_new():
        sess.reset()
        store.new()
        return jsonify(_chat_state())

    @app.post("/api/chat/cancel")
    def chat_cancel():
        sess.cancel()
        return jsonify({"ok": True})

    @app.get("/api/chats")
    def chats_index():
        return jsonify({"chats": store.index(), "active": store.active_id()})

    @app.post("/api/chats/open")
    def chats_open():
        d = request.get_json(silent=True) or {}
        cid = str((d or {}).get("id") or "") if isinstance(d, dict) else ""
        c = store.get(cid)
        if c is None:
            return jsonify({"ok": False}), 404
        sess.cancel()
        store.set_active(cid)
        sess.session_id = c.get("session_id")
        sess.total_cost = float(c.get("cost") or 0.0)
        return jsonify(_chat_state())

    @app.get("/api/chat/stream")
    def chat_stream():
        """对话的流式推送。

        **正文不转发 delta,而是按偏移量发。** 手机切到后台连接就断,回来再连;
        断开那段时间里攒在队列里的 delta,和重连后 GET /api/chat 拿到的
        partial 是同一段字 —— 照搬 delta 就会重复一遍。所以每条连接自己记着
        "已经发到第几个字",每一轮只补 last_text 后面新长出来的那截,带上起点
        `at`。手机按 at 拼接,重连、重试(last_text 清零)都对得上。
        其余事件(开始 / 用工具 / 出错 / 结束)照常转发。
        """
        q = hub.subscribe()
        hub.take(q)                 # 连上之前攒下的旧事件不要 —— 手机会自己 GET 一次

        def gen():
            sent = 0 if sess.is_busy() else len(sess.last_text or "")
            try:
                yield ": open\n\n"
                last_ping = time.time()
                while not host.stopping.is_set():
                    evs = [e for e in hub.take(q) if e.get("kind") != "delta"]
                    text = sess.last_text or ""
                    out = []
                    # 新一轮(或重试)从头开始了。看到 start 也算 —— 新一轮在两次
                    # 轮询之间就长得比上一轮还长的话,光比长度是看不出来的
                    if len(text) < sent or any(e.get("kind") == "start" for e in evs):
                        sent = 0
                    if len(text) > sent:
                        out.append({"kind": "text", "at": sent, "text": text[sent:],
                                    "channel": "phone"})
                        sent = len(text)
                    # 正文先发、事件后发:done 到的时候最后那截字已经在手机上了
                    for ev in out + evs:
                        yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    now = time.time()
                    if now - last_ping >= 15:
                        last_ping = now
                        yield ": ping\n\n"
                    time.sleep(0.08 if (out or evs or sess.is_busy()) else 0.5)
            finally:
                hub.unsubscribe(q)

        return Response(gen(), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return app


# ════════════════════════════════════════════════════════════ 起停

class PhoneServer:
    """手机服务的起停。设置里那个开关拨一下就是 start / stop。"""

    def __init__(self, factory):
        self._factory = factory
        self._lock = threading.Lock()
        self._srv = None
        self._thread: threading.Thread | None = None
        self.stopping = threading.Event()
        self.port = 0
        self.error = ""

    def start(self, port: int) -> bool:
        from werkzeug.serving import make_server
        with self._lock:
            if self._srv is not None and self.port == port:
                return True
            self._stop_locked()
            self.stopping = threading.Event()
            try:
                srv = make_server("127.0.0.1", int(port), self._factory(self.stopping),
                                  threaded=True)
            except (OSError, SystemExit) as exc:
                self.error = f"端口 {port} 用不了:{exc}"
                return False
            self._srv = srv
            self.port = int(port)
            self.error = ""
            self._thread = threading.Thread(target=srv.serve_forever, daemon=True,
                                            name="phone-http")
            self._thread.start()
            return True

    def _stop_locked(self) -> None:
        srv, self._srv = self._srv, None
        if srv is None:
            return
        self.stopping.set()          # 让 SSE 那几条长连接自己收尾
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
        self._thread = None

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def state(self) -> dict:
        return {"running": self._srv is not None, "port": self.port, "error": self.error}
