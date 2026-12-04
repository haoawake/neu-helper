# -*- coding: utf-8 -*-
"""标注界面:本机起一个小网页,一封一封标级别、类别、日程。

三条刻意的设计:

- **看不到模型的结论。** 先看过模型怎么判再标,金标会往模型那边偏
  (锚定效应),量出来的准确率就虚高了。裁决模式下也只给看两个人的标注
- **看到的正文和模型看到的一样长**(mailai.snippet_chars 截的那一段)。
  金标问的是"凭这些信息该怎么判",不是"打开整封信之后该怎么判" ——
  模型看不到的那段里写着的日程,不该算它漏抽
- **按信的主人判重要程度。** 页面顶上摆着主人的「我的情况」;对方标你的
  信时,判的是"这封对你重不重要",不是对标注的人自己

只监听 127.0.0.1。
"""
from __future__ import annotations

import time
from pathlib import Path

from .store import ADJUDICATED, CATEGORIES, CATEGORY_EN, EvalDir, label_diff, same_events
import mailai

HTML = Path(__file__).with_name("label.html")
LEVEL_DEFS = [
    (3, "要紧", "Urgent", "必须亲自处理,而且有期限"),
    (2, "留意", "Attention", "需要知道,或者要回一句"),
    (1, "普通", "FYI", "知道就行"),
    (0, "噪音", "Noise", "营销、自动通知、社交推送"),
]
TZ_CHOICES = ["", "ET", "CT", "MT", "PT", "UTC", "GMT", "北京时间"]


def queue(ed: EvalDir, annotator: str, mode: str = "label", which: str = "auto") -> list[str]:
    """标注的顺序。

    label 模式默认:先是两人都要标的(shared)—— proposal 里说的是先各自标
    完共同的那 100 封、量完一致性,再分剩下的;然后是**自己的信**(剩下的按
    主人分,各标各的,隐私上也最自然)。annotator 不是任何一个主人的话,
    就是全部。

    adjudicate 模式:两个人都标了、而且有字段对不上的共享信。
    """
    emails = ed.emails()
    if mode == "adjudicate":
        labels = ed.all_labels("human")        # 模型标注员不参加裁决
        out = []
        for e in emails:
            recs = [labels[a][e["id"]] for a in sorted(labels) if e["id"] in labels[a]]
            if len(recs) < 2:
                continue
            a, b = recs[0], recs[1]
            if (a.get("skip") != b.get("skip") or a.get("level") != b.get("level")
                    or a.get("category") != b.get("category")
                    or not same_events(a.get("events"), b.get("events"))):
                out.append(e["id"])
        return out
    # 合成邮件的主人是虚构的学生(synth.py),不是任何一个标注人 —— 生成时用
    # assignee 指定了归谁标
    mine = lambda e: e["owner"] == annotator or e.get("assignee") == annotator
    people = {e["owner"] for e in emails} | {e.get("assignee") for e in emails}
    if which == "all" or (which == "auto" and annotator not in people):
        rest = [e for e in emails if not e.get("shared")]
    elif which == "shared":
        rest = []
    else:
        rest = [e for e in emails if not e.get("shared") and mine(e)]
    return [e["id"] for e in emails if e.get("shared")] + [e["id"] for e in rest]


def clean_label(d: dict) -> tuple[dict | None, str]:
    """前端交上来的 -> 存档的形状。不合格的返回 (None, 原因)。"""
    rec = {"id": str(d.get("id") or ""), "note": str(d.get("note") or "")[:500]}
    try:
        rec["secs"] = round(float(d.get("secs") or 0), 1)
    except (TypeError, ValueError):
        rec["secs"] = 0.0
    if d.get("skip"):
        rec["skip"] = str(d["skip"])[:80]
        return rec, ""
    try:
        lv = int(d.get("level"))
    except (TypeError, ValueError):
        return None, "还没选重要程度"
    if lv not in (0, 1, 2, 3):
        return None, "重要程度只能是 0~3"
    cat = d.get("category")
    if cat not in CATEGORIES:
        return None, "还没选类别"
    events = []
    for ev in d.get("events") or []:
        day = mailai._as_day(ev.get("date"))
        if day is None:
            return None, "有一条日程没填日期(用不上就删掉那一行)"
        start = mailai._as_clock(ev.get("start"))
        end = mailai._as_clock(ev.get("end")) if start else ""
        events.append({"date": day.isoformat(), "start": start, "end": end,
                       "tz": str(ev.get("tz") or "").strip()[:16] if start else "",
                       "kind": ev.get("kind") if ev.get("kind") in ("meet", "due", "other")
                       else "other",
                       "title": str(ev.get("title") or "").strip()[:60]})
    rec.update({"level": lv, "category": cat, "events": events})
    return rec, ""


def view(e: dict) -> dict:
    """给页面看的那封信 —— 正文截到模型看到的长度。"""
    snip = (e.get("snippet") or "")[:mailai.snippet_chars(e)]
    return {"id": e["id"], "owner": e["owner"], "from": e["from"],
            "when": mailai.mail_day(e) or e.get("ts") or "",
            "subject": e["subject"], "body": snip,
            "body_cut": len(e.get("snippet") or "") > len(snip),
            "links": [{"text": l.get("text") or "", "url": mailai._short_url(l["url"])}
                      for l in mailai.links_of(e)],
            "n_links": e.get("n_links", 0), "shared": bool(e.get("shared"))}


def create_app(ed: EvalDir, annotator: str, mode: str = "label", which: str = "auto",
               prefill: str = ""):
    """prefill:复核模式。自己还没标的信,表单里先填好那个模型标注员的结论,
    核对、改完再存。存下来的条目带 `prefill`(从谁那儿预填的)和
    `prefill_changed`(哪几个字段改了) —— 这样的标注被锚定过,报告不拿它
    当独立的人工标注去量模型和人的一致性,只报改动率。"""
    from flask import Flask, jsonify, request

    app = Flask(__name__)
    who = ADJUDICATED if mode == "adjudicate" else annotator
    if who in ed.model_annotators():
        raise ValueError(f"{who} 是模型标注员的文件,人在标注页上标的不能存进去")
    if prefill:
        if prefill not in ed.model_annotators():
            raise ValueError(f"{prefill} 不是模型标注员(llm-import 导进来的才算)")
        if mode == "adjudicate":
            raise ValueError("裁决模式不预填")

    @app.get("/")
    def index():
        return HTML.read_text(encoding="utf-8"), 200, {
            "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}

    @app.get("/api/meta")
    def meta():
        ids = queue(ed, annotator, mode, which)
        mine = ed.labels(who)
        emails = {e["id"]: e for e in ed.emails()}
        return jsonify({
            "annotator": annotator, "mode": mode, "queue": ids,
            "done": [i for i in ids if i in mine],
            "shared": [i for i in ids if emails.get(i, {}).get("shared")],
            "categories": [{"tag": t, "en": CATEGORY_EN.get(t, t),
                            "def": mailai.TAG_DEFS.get(t, "以上都不是")}
                           for t in CATEGORIES],
            "levels": [{"v": v, "name": n, "en": en, "def": d}
                       for v, n, en, d in LEVEL_DEFS],
            "tz": TZ_CHOICES,
        })

    @app.get("/api/item/<path:mid>")
    def item(mid):
        e = next((x for x in ed.emails() if x["id"] == mid), None)
        if not e:
            return jsonify({"ok": False, "error": "样本里没有这封"}), 404
        others = []
        if mode == "adjudicate":
            others = [{"annotator": a, "label": v[mid]}
                      for a, v in ed.all_labels("human").items() if mid in v]
        mine = ed.labels(who).get(mid)
        seed = None
        if prefill:
            got = ed.labels(prefill).get(mid)
            seed = {"annotator": prefill, "label": got} if got else None
        return jsonify({"ok": True, "email": view(e),
                        "profile": ed.profiles().get(e["owner"]) or [],
                        "label": mine, "others": others, "prefill": seed,
                        "opened": time.time()})

    @app.post("/api/label")
    def save():
        raw = request.get_json(silent=True) or {}
        rec, why = clean_label(raw)
        if rec is None:
            return jsonify({"ok": False, "error": why}), 400
        if not any(e["id"] == rec["id"] for e in ed.emails()):
            return jsonify({"ok": False, "error": "样本里没有这封"}), 404
        before = ed.labels(who).get(rec["id"]) or {}
        # 表单是从模型那儿预填的(或者这条之前就是复核出来的)—— 记下出处
        src = before.get("prefill") or (prefill if raw.get("prefilled") else "")
        if src:
            base = ed.labels(src).get(rec["id"])
            rec["prefill"] = src
            if base and not rec.get("skip"):
                rec["prefill_changed"] = [k for k, v in label_diff(base, rec).items() if v]
        ed.save_label(who, rec)
        return jsonify({"ok": True})

    return app


def serve(ed: EvalDir, annotator: str, mode: str = "label", which: str = "auto",
          port: int = 0, open_browser: bool = True, log=print, prefill: str = "") -> None:
    import socket
    import threading
    import webbrowser
    if not port:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}/"
    n = len(queue(ed, annotator, mode, which))
    app = create_app(ed, annotator, mode, which, prefill)      # prefill 不对的话在这儿就报错
    log(f"标注页:{url}({'裁决' if mode == 'adjudicate' else annotator},队列 {n} 封"
        + (f",预填 {prefill} 的标注" if prefill else "") + ") —— Ctrl+C 结束")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)
