# -*- coding: utf-8 -*-
"""让另一家的模型(GPT)当标注员:打包给它,再把它的输出导回来。

**这不是人工金标。** 导回来的标注记在单独的标注人名下(默认 `gpt`),不和两个人
的混在一起;报告里要写明标注来自哪个模型,最好再拿一部分人工标注量一下它和人的
一致性。用另一家的模型、不用 Claude 自己,是为了不变成"Claude 考 Claude"。

包里每封信和标注页上看到的完全一样(label.view):正文截到被测模型看到的长度,
链接去掉查询串,生成合成邮件时的预设答案不带。规则就是 GUIDELINES.md,原样放进包里。

    python -m triage_eval llm-pack --out gpt-labeling.zip
    python -m triage_eval llm-import gpt_labels.jsonl --annotator gpt

下面的 PROMPT 是贴给 GPT 的那段话,论文附录的 AI prompt 也要列它。
"""
from __future__ import annotations

import json
import re
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .label import clean_label, view
from .store import ADJUDICATED, CATEGORIES, CATEGORY_EN, EvalDir, append_jsonl, mailai, now

PER_BATCH = 30
DEFAULT_ANNOTATOR = "gpt"
GUIDELINES = Path(__file__).with_name("GUIDELINES.md")

# 「我的情况」的键是中文的,给个英文注释,GPT 读得更稳
FACT_EN = {"我的专业": "program", "我的学校": "school", "我的住址": "address",
           "我常用的软件": "apps I use", "我在用的服务": "services I use",
           "我在找什么": "looking for", "我的手机卡": "phone carrier",
           "我使用的购物软件": "shopping apps"}
_WEEK = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

PROMPT = """\
You are acting as an independent annotator for a research evaluation of an email-triage system. Your labels will be compared with the system's output, so they must reflect your own careful judgment of each email.

The attached zip contains:
- GUIDELINES.md: the annotation rules. Read all of it before you start. Where it mentions "the labeling page", the batch files take its place.
- batches/batch_01.md … batch_{last}.md: {n_emails} emails in {n_batches} batches. Each batch belongs to one inbox owner and starts with that owner's profile.
- manifest.json: which email ids are in which batch.

For every email, decide:
1. level: importance 0–3 for the owner, per GUIDELINES §1 (use the counterfactual test and the table of recurring cases).
2. category: exactly one tag from GUIDELINES §2, written as the Chinese tag exactly as in the table (for example 学业, 求职, 广告).
3. events: per GUIDELINES §3, or [] if there are none.
4. note: one short sentence when you were unsure or the excerpt was cut off; otherwise "".
Skip an email only if it cannot be judged at all.

Hard rules:
- Read and label every email yourself. You may use code only to open the files and to save your output. Do not write keyword rules, regular expressions, classifiers or any script that assigns labels.
- Judge only from the text shown. Do not browse the web or look anything up.
- Judge as of the email's own "Received" date, not today's date. A deadline that was still ahead on the day the email arrived is not "past".
- Judge for the owner named at the top of the batch, using their profile, not for yourself. Owners named synthetic-… are fictional students. Some emails appear in two different inboxes on purpose; label each copy for its own owner.
- Event times and time zones: copy them as written. Never convert time zones.
- Copy every id exactly.

Output format: JSON Lines, one object per email, in the batch's order:
{{"id": "zihao-0a1b2c3d4e", "level": 3, "category": "学业", "events": [{{"date": "2026-10-09", "start": "14:00", "end": "15:00", "tz": "ET", "kind": "meet", "title": "Project check-in"}}], "note": ""}}
For a skipped email: {{"id": "…", "skip": "reason"}}
Event fields: date is YYYY-MM-DD; start and end are 24-hour HH:MM, or "" when not stated; tz is "" when not stated; kind is due (submit, register or pay by), meet (attend) or other.

Workflow:
- Do exactly one batch per reply, starting with batch_01. In each reply, put that batch's JSON lines in a single ```jsonl code block, followed by one line: "batch_XX done: N emails".
- Also append the same lines to /mnt/data/gpt_labels.jsonl.
- Then stop and wait until I say "continue" before doing the next batch.
- After the last batch, check that gpt_labels.jsonl has exactly {n_emails} lines with distinct ids, then give me the download link.
"""


def _owner_order(owner: str) -> tuple:
    return (owner.startswith("synthetic-"), owner)


def batches(ed: EvalDir, per: int = PER_BATCH) -> list[tuple[str, list[dict]]]:
    """[(主人, [信…]), …]。一批只有一个主人的信 —— 批头放那个人的资料,
    GPT 不用在几份资料之间来回对。真实邮件在前,合成的在后。"""
    by_owner: dict[str, list[dict]] = {}
    for e in ed.emails():
        by_owner.setdefault(e["owner"], []).append(e)
    out = []
    for owner in sorted(by_owner, key=_owner_order):
        rows = by_owner[owner]
        # 批数按 per 定,每批一样大(212 封切成 8 批 27/23,而不是 7×30 + 2)
        k = -(-len(rows) // per)
        size = -(-len(rows) // k)
        for i in range(0, len(rows), size):
            out.append((owner, rows[i:i + size]))
    return out


def _when(e: dict) -> str:
    """收信时间,按美国太平洋时间写 —— 批次说明里写明了是 US Pacific。

    原来用的是 mailai.mail_dt,也就是**跑这个命令的机器**的时区:在太平洋时区的
    机器上两者一致,换一台机器(CI 是 UTC)就差几个小时,说明和数字对不上。
    不用 zoneinfo 的理由同 mailai(Windows 没有时区库);夏令时用 mailai._us_dst,
    切换当天那几个小时不管。
    """
    try:
        dt = datetime.fromisoformat(str(e.get("ts") or ""))
    except ValueError:
        return e.get("ts") or "(unknown)"
    if dt.tzinfo:
        utc = dt.astimezone(timezone.utc)
        hours = -7 if mailai._us_dst((utc - timedelta(hours=8)).date()) else -8
        dt = utc.astimezone(timezone(timedelta(hours=hours)))
    return f"{dt:%Y-%m-%d} {_WEEK[dt.weekday()]} {dt:%H:%M}"


def _fence(text: str) -> str:
    return (text or "").replace("```", "'''")


def render_batch(no: int, total: int, owner: str, facts: list, emails: list[dict]) -> str:
    p = [f"# Batch {no:02d} of {total:02d} — owner: {owner}", "",
         "## Owner profile (judge every email below for this person)", ""]
    rows = []
    for f in facts or []:
        k, v = str(f.get("k") or "").strip(), str(f.get("v") or "").strip()
        if v:
            rows.append(f"- {k} ({FACT_EN[k]}): {v}" if k in FACT_EN
                        else f"- {k}: {v}" if k else f"- {v}")
    p += rows or ["- (no profile given)"]
    p += ["", f"## Emails ({len(emails)})", "",
          "Received times are local time (US Pacific). The body is an excerpt: exactly "
          "what the triage system saw.", ""]
    for i, e in enumerate(emails, 1):
        v = view(e)
        one = lambda s: re.sub(r"\s*[\r\n]+\s*", " ", s or "").strip()   # 折行的头字段
        p += [f"### {i}. id: {v['id']}", "",
              f"- Received: {_when(e)}",
              f"- From: {one(v['from'])}",
              f"- Subject: {one(v['subject'])}", "",
              "Body excerpt" + (" (cut off here)" if v["body_cut"] else "") + ":", "",
              "```text", _fence(v["body"]).strip() or "(empty)", "```", ""]
        if v["links"]:
            p.append("Links:")
            for n, l in enumerate(v["links"], 1):
                txt = (l["text"] or "").strip().replace("\n", " ")[:60]
                p.append(f"{n}. {txt + ' — ' if txt else ''}{l['url']}")
            if v["n_links"] > len(v["links"]):
                p.append(f"(+{v['n_links'] - len(v['links'])} more links not shown)")
            p.append("")
    return "\n".join(p)


def pack(ed: EvalDir, out: str | Path, per: int = PER_BATCH) -> dict:
    groups = batches(ed, per)
    if not groups:
        raise RuntimeError("样本是空的,先 sample")
    profiles = ed.profiles()
    total = len(groups)
    n_emails = sum(len(g) for _, g in groups)
    manifest = {}
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for no, (owner, rows) in enumerate(groups, 1):
            name = f"batch_{no:02d}"
            z.writestr(f"batches/{name}.md",
                       render_batch(no, total, owner, profiles.get(owner), rows))
            manifest[name] = {"owner": owner, "ids": [e["id"] for e in rows]}
        z.writestr("GUIDELINES.md", GUIDELINES.read_text(encoding="utf-8"))
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
        z.writestr("PROMPT.md", prompt_text(total, n_emails))
    return {"batches": total, "emails": n_emails, "path": str(out)}


def prompt_text(n_batches: int, n_emails: int) -> str:
    return PROMPT.format(last=f"{n_batches:02d}", n_batches=n_batches, n_emails=n_emails)


# ── 导回来

_EN_TO_TAG = {v.lower(): k for k, v in CATEGORY_EN.items()}
_KIND = {"due": "due", "截止": "due", "deadline": "due",
         "meet": "meet", "到场": "meet", "attend": "meet",
         "other": "other", "其他": "other"}


def parse_output(text: str) -> list[dict]:
    """GPT 的输出 -> 一条条的 dict。宽松:代码围栏、前后的说明文字、
    一行一个对象或者一个 JSON 数组都认,不是 JSON 的行跳过。"""
    out = []
    for line in (text or "").splitlines():
        s = line.strip().rstrip(",")
        if not s.startswith(("{", "[")):
            continue
        try:
            got = json.loads(s)
        except ValueError:
            continue
        for d in got if isinstance(got, list) else [got]:
            if isinstance(d, dict) and d.get("id"):
                out.append(d)
    return out


def normalize(d: dict) -> dict:
    d = dict(d)
    cat = str(d.get("category") or "").strip()
    if cat not in CATEGORIES:
        d["category"] = _EN_TO_TAG.get(cat.lower(), cat)
    evs = []
    for ev in d.get("events") or []:
        if isinstance(ev, dict):
            ev = dict(ev)
            ev["kind"] = _KIND.get(str(ev.get("kind") or "").strip().lower(), "other")
            evs.append(ev)
    d["events"] = evs
    return d


def import_labels(ed: EvalDir, text: str, annotator: str = DEFAULT_ANNOTATOR) -> dict:
    """校验后追加进 labels/<annotator>.jsonl。

    **不往人的文件里写**:标注人名字和样本里任何一个真实主人重名就拒绝 ——
    模型的标注记到 zihao 名下,报告里就成了人工标注。
    """
    owners = {e["owner"] for e in ed.emails() if not e.get("synthetic")}
    if annotator in owners or annotator == ADJUDICATED:
        raise ValueError(f"{annotator} 是人的标注文件,模型的标注要用别的名字(比如 gpt)")
    known = {e["id"] for e in ed.emails()}
    rows, bad, unknown = {}, [], []
    for d in parse_output(text):
        if d["id"] not in known:
            unknown.append(d["id"])
            continue
        rec, err = clean_label(normalize(d))
        if rec is None:
            bad.append((d["id"], err))
            continue
        rows[rec["id"]] = {**rec, "annotator": annotator, "at": now(), "source": "llm"}
    if rows:
        append_jsonl(ed.labels_dir / f"{annotator}.jsonl", list(rows.values()))
    return {"imported": len(rows), "bad": bad, "unknown": unknown,
            "missing": len(known - set(ed.labels(annotator)))}
