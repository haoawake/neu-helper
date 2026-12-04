# -*- coding: utf-8 -*-
"""Canvas 截止时间当自动金标。

Canvas 发来的通知信(notifications@instructure.com)里带着作业链接
`/courses/<课>/assignments/<作业>`,作业的 due_at 能从 Canvas API 直接查到 ——
这一小块的日程金标**不用人标**,而且是准的。

只收两样都有的信:正文里**恰好一个**作业链接,而且提到了 due。
「Submission Posted」(成绩出了)也带作业链接,但那封信里没有截止时间,
模型本来就不该抽日程,所以靠「提到 due」把它筛掉。周报那种一封里好几个
作业的也不收 —— 模型一封最多抽两条,那种信量出来的是上限而不是准确率。
"""
from __future__ import annotations

import re

from .store import EvalDir, write_jsonl

_ASSIGN = re.compile(r"/courses/(\d+)/assignments/(\d+)")
_DUE = re.compile(r"\bdue\b|截止", re.I)


def assignment_refs(e: dict) -> set[tuple[int, int]]:
    text = " ".join([e.get("snippet") or ""] +
                    [l.get("url") or "" for l in e.get("links") or []])
    return {(int(c), int(a)) for c, a in _ASSIGN.findall(text)}


def build(ed: EvalDir, client=None, log=print) -> list[dict]:
    if client is None:
        from canvas_api import CanvasClient
        client = CanvasClient()
    cands = []
    for e in ed.emails():
        if not (e.get("domain") or "").endswith("instructure.com"):
            continue
        refs = assignment_refs(e)
        if len(refs) == 1 and _DUE.search(f"{e.get('subject')} {e.get('snippet')}"):
            cands.append((e, next(iter(refs))))
    due: dict[tuple[int, int], dict] = {}
    for cid in sorted({c for _, (c, _) in cands}):
        try:
            for a in client.assignments(cid, keep_past_days=400):
                due[(cid, int(a["id"]))] = a
        except Exception as exc:
            log(f"  课程 {cid} 的作业查不到:{exc}")
    rows = []
    for e, ref in cands:
        a = due.get(ref)
        if not a or not a.get("due_utc"):
            continue
        rows.append({"id": e["id"], "course_id": ref[0], "assignment_id": ref[1],
                     "assignment": a.get("name") or "", "due_utc": a["due_utc"]})
    write_jsonl(ed.canvas_path, rows)
    return rows
