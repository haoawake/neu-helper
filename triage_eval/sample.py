# -*- coding: utf-8 -*-
"""抽样:从邮箱里按「发件人类别 × 周」分层抽一批信,作为评测的样本。

**为什么分层而不是随机抽。** 收件箱里领英和商家的推送能占一半以上,随机抽
600 封,学校和课程平台的信可能只有几十封 —— 而那恰恰是最要紧、最需要量准的
那一块。所以按类别轮流抽(每轮每类各拿一封),小类抽干、大类封顶;同一类里
再按周轮流,不让某一周的群发把一个类占满。

代价是样本的分布**不等于**收件箱的真实分布,报告里的指标是"在这个分层样本上"
的。这一点在报告的数据一节里写明。

只读:IMAP 一律 readonly 选收件箱,抓整封也用的是不落盘的那条路
(mailbox.imap_fetch 的 data_root=None),不碰应用自己的存档,也不改已读状态。
"""
from __future__ import annotations

import email
import email.utils
import hashlib
import imaplib
import json
import random
import re
from collections import defaultdict
from datetime import date, datetime, timedelta

from .store import ROOT, EvalDir, append_jsonl, now
import mailbox as mailmod                   # 项目里的 mailbox.py,不是标准库那个
import mailai

# 发件人类别,按发件域判断。**从上往下试,先中先得** —— 所以具体的放前面
# (accountprotection.microsoft.com 要先于 microsoft 落进「账号」)。
# 这张表只用来分层和做失败分析,不影响模型看到什么;漏判的落进 other。
SENDER_GROUPS = [
    ("course", ("instructure.com", "piazza.com", "gradescope.com",
                "edstem.org", "zybooks.com")),
    ("university", ("northeastern.edu", "neu.edu")),
    ("account", ("accountprotection.", "accounts.google.", "appleid.",
                 "id.apple.com", "account.", "security.", "verify.")),
    ("career", ("linkedin.com", "myworkday", "workday.com", "greenhouse",
                "lever.co", "ashbyhq.com", "gem.com", "symplicity.com",
                "handshake", "jobvite", "icims", "smartrecruiters",
                "clinchtalent", "jobvipmail", "lietou", "indeed.com",
                "glassdoor", "hackerrank", "codesignal", "leetcode.com")),
    ("finance", ("bank", "chase.com", "bofa", "discover.com", "citi.com",
                 "americanexpress", "capitalone", "paypal", "venmo",
                 "xfinity", "conservice", "getflex", "mintmobile",
                 "usps.com", "irs.gov", "zelle")),
    ("commerce", ("walmart", "amazon", "sayweee", "uber", "doordash",
                  "instacart", "target.com", "costco", "homedepot", "kfc",
                  "nike", "ebay", "temu", "shein", "bestbuy", "apple.com")),
    ("social", ("instagram", "facebook", "meta.com", "twitter", "x.com",
                "reddit", "discord", "slack", "luma-mail", "meetup", "tiktok",
                "wechat", "xiaohongshu", "linkedin.email")),
]
OTHER_GROUP = "other"

_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def sender_domain(from_: str) -> str:
    m = re.search(r"@([\w.-]+)", from_ or "")
    return m.group(1).lower().rstrip(".") if m else ""


def sender_group(domain: str) -> str:
    d = (domain or "").lower()
    for name, keys in SENDER_GROUPS:
        if any(k in d for k in keys):
            return name
    return OTHER_GROUP


def imap_day(d: date) -> str:
    """IMAP 的 SEARCH 日期。**不能用 strftime('%b')** —— 中文系统上那是「10月」,
    服务器直接回 BAD。"""
    return f"{d.day:02d}-{_MONTHS[d.month - 1]}-{d.year}"


def opaque_id(owner: str, src_id: str) -> str:
    """样本里的 id。原始 id 带着邮箱地址(imap:xxx@qq.com#123),交换给另一个
    标注人的时候没必要带出去,所以哈希一下。"""
    return f"{owner}-{hashlib.sha1(src_id.encode('utf-8')).hexdigest()[:10]}"


# ── 候选:日期范围里所有信的头

def list_headers(acc: dict, since: date, until: date) -> list[dict]:
    """[since, until) 里每封信的 UID、发件人、主题、日期。只取头,很便宜。"""
    out = []
    with mailmod._connect(acc) as M:        # 带超时,网络卡住不会一直挂着
        M.login(acc["email"], acc["password"])
        M.select("INBOX", readonly=True)
        typ, data = M.uid("search", None, "SINCE", imap_day(since),
                          "BEFORE", imap_day(until))
        if typ != "OK":
            raise RuntimeError("IMAP search 失败")
        uids = (data[0] or b"").split()
        for i in range(0, len(uids), 200):
            chunk = uids[i:i + 200]
            typ, items = M.uid("fetch", b",".join(chunk),
                               "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
            if typ != "OK":
                continue
            for it in items:
                if not isinstance(it, tuple) or len(it) < 2:
                    continue
                mu = re.search(rb"UID (\d+)", it[0] or b"")
                if not mu:
                    continue
                h = email.message_from_bytes(it[1] or b"")
                ts = ""
                try:
                    dt = email.utils.parsedate_to_datetime(h.get("Date"))
                    ts = dt.astimezone().isoformat(timespec="seconds")
                except Exception:
                    pass
                out.append({"uid": mu.group(1).decode(),
                            "from": mailmod._decode_header(h.get("From")),
                            "subject": mailmod._decode_header(h.get("Subject")),
                            "ts": ts})
    return out


def app_candidates() -> list[dict]:
    """不走 IMAP,直接用应用本地存的那几百封(data/mail.json)。

    快、不联网,适合先把整条流程跑通;正式的样本还是该从邮箱里抽 ——
    本地只留最近 300 封,覆盖不了整个学期。
    """
    try:
        d = json.loads((ROOT / "data" / "mail.json").read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    msgs = d.get("messages") if isinstance(d, dict) else d
    if isinstance(msgs, dict):
        msgs = list(msgs.values())
    return list(msgs or [])


EML_ACCOUNT = "eml"


def _eml_blobs(path) -> list[bytes]:
    """一个 .zip 或一个目录里的全部 .eml 原文。

    zip 不解压到磁盘,直接在内存里读。Mac 打的包里每封信都有一个
    `__MACOSX/._xxx.eml` 的附属文件(资源分支,不是信),跳过。
    """
    from pathlib import Path
    import zipfile
    p = Path(path)
    if p.is_dir():
        return [f.read_bytes() for f in sorted(p.rglob("*.eml"))
                if not f.name.startswith("._")]
    out = []
    with zipfile.ZipFile(p) as z:
        for i in z.infolist():
            name = i.filename.replace("\\", "/")
            base = name.rsplit("/", 1)[-1]
            if (i.is_dir() or name.startswith("__MACOSX/") or base.startswith("._")
                    or not base.lower().endswith(".eml")):
                continue
            out.append(z.read(i))
    return out


def eml_candidates(path) -> list[dict]:
    """导出的 .eml(Outlook / Apple Mail 把邮件拖出来就是这种)-> 应用的邮件记录。

    给**不在这台机器上的邮箱**用:另一个人把信导出来发给你。解析走的是收信时
    同一个函数(mailbox._build_full),所以正文截取、链接排序和 IMAP 抽出来的
    那批完全一样 —— 两个人的信必须经过同一道处理,不然比的就不只是收件箱了。

    id 用 Message-ID(没有的话用原文的哈希):同一份导出再导一次,id 不变,
    不会重复进样本。
    """
    acc = {"id": EML_ACCOUNT, "label": EML_ACCOUNT}
    out, seen = [], set()
    for raw in _eml_blobs(path):
        head = email.message_from_bytes(raw.split(b"\r\n\r\n", 1)[0].split(b"\n\n", 1)[0])
        key = (head.get("Message-ID") or "").strip() or hashlib.sha1(raw).hexdigest()
        uid = hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:16]
        # Outlook 导出时同一封信可能出两个文件(主题后面带个 " 4")。必须在抽样
        # 之前去重,不然两份都可能被挑进「两人都标」,共享的就少了一封
        if uid in seen:
            continue
        seen.add(uid)
        out.append(mailmod._build_full(acc, uid, "\\Seen", raw, None, 0))
    return out


# ── 分层

def stratified_order(cands: list[dict], seed: int) -> list[dict]:
    """把候选排成「轮流抽」的顺序:取前 n 个就是一份分层样本。

    外层按发件人类别轮流,内层(同一类里)按周轮流,最里面随机。
    给定 seed 结果是确定的 —— 两个人各自跑,拿到的顺序一样。
    """
    rng = random.Random(seed)
    by_group: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for c in cands:
        g = sender_group(sender_domain(c.get("from")))
        try:
            wk = datetime.fromisoformat(c["ts"]).strftime("%G-W%V")
        except (KeyError, ValueError):
            wk = "?"
        by_group[g][wk].append(c)
    queues = {}
    for g, weeks in sorted(by_group.items()):
        for lst in weeks.values():
            rng.shuffle(lst)
        order, names = [], sorted(weeks)
        rng.shuffle(names)
        while any(weeks[w] for w in names):
            for w in names:
                if weeks[w]:
                    order.append(weeks[w].pop())
        queues[g] = order
    out = []
    while any(queues.values()):
        for g in sorted(queues):
            if queues[g]:
                out.append(queues[g].pop(0))
    return out


def to_record(owner: str, m: dict) -> dict:
    """应用的邮件记录 -> 样本记录。留的就是 proposal 里说的那几样:发件域、
    主题、时间、链接数、截断的正文 —— 再加上 build_prompt 要用的发件人和
    前几条链接,不然喂给模型的就不是应用里那份 prompt 了。"""
    links = [l for l in (m.get("links") or []) if l.get("url")]
    dom = sender_domain(m.get("from"))
    return {
        "id": opaque_id(owner, m["id"]),
        "owner": owner,
        "ts": m.get("ts") or "",
        "from": m.get("from") or "",
        "domain": dom,
        "subject": m.get("subject") or "",
        "snippet": (m.get("snippet") or "")[:mailai.SNIP_CHARS_DATED],
        "links": [{"text": (l.get("text") or "")[:80], "url": l["url"]}
                  for l in links[:mailai.LINKS_PER_MAIL]],
        "n_links": len(links),
        "has_body": bool(m.get("has_body", True)),
        "shared": False,
        "added": now(),
    }


def sample(ed: EvalDir, owner: str, n: int, since: date, until: date,
           shared: int = 0, seed: int = 5110, source: str = "imap",
           account: str = "", path: str = "", log=print) -> dict:
    """往样本里**追加** n 封(已经在样本里的不重抽)。

    shared>0 时,从这次新抽的里面再随机挑 shared 封标成「两人都标」——
    算标注一致性用的。随机挑而不是取轮流序列的前几个:前几个偏向小类,
    在那上面量出来的一致性不代表整个样本。

    source="eml" 读 path 指向的导出(.zip 或目录)。候选不到 n 封就全收,
    分层只决定顺序。
    """
    have = {e["id"] for e in ed.emails()}
    if source in ("app", "eml"):
        if source == "eml":
            if not path:
                raise RuntimeError("--source eml 要给 --path(导出的 .zip 或 .eml 目录)")
            pool = eml_candidates(path)
            log(f"{path} 里有 {len(pool)} 封")
        else:
            pool = app_candidates()
        cands = [m for m in pool
                 if since.isoformat() <= (m.get("ts") or "")[:10] < until.isoformat()]
        if source == "eml":
            log(f"  {since} ~ {until} 之间的 {len(cands)} 封")
        cands = [c for c in cands if opaque_id(owner, c["id"]) not in have]
        picked = stratified_order(cands, seed)[:n]
        recs = [to_record(owner, m) for m in picked]
    else:
        accs = [a for a in mailmod._read_creds().get("accounts", [])
                if a.get("password") and (not account or a.get("id") == account)]
        if not accs:
            raise RuntimeError("应用里还没配邮箱账号(设置 → 邮箱),或者 --account 对不上")
        acc = accs[0]
        log(f"列出 {acc.get('email')} 在 {since} ~ {until} 的信 …")
        heads = list_headers(acc, since, until)
        for h in heads:
            h["id"] = f"{acc['id']}#{h['uid']}"
        cands = [h for h in heads if opaque_id(owner, h["id"]) not in have]
        log(f"  共 {len(heads)} 封,不在样本里的 {len(cands)} 封")
        picked = stratified_order(cands, seed)[:n]
        recs = []
        for i in range(0, len(picked), 20):
            uids = [p["uid"] for p in picked[i:i + 20]]
            got, err = mailmod.imap_fetch(acc, known=set(), data_root=None,
                                          only_uids=uids)
            if err:
                raise RuntimeError(err)
            # 正文里的链接 mailparts 已经排过序(有锚文本的在前),直接收
            recs += [to_record(owner, m) for m in got if not m.get("_flags_only")]
            log(f"  抓了 {min(i + 20, len(picked))}/{len(picked)}")
    if shared and recs:
        rng = random.Random(seed + 1)
        for r in rng.sample(recs, min(shared, len(recs))):
            r["shared"] = True
    added = ed.add_emails(recs)
    if not ed.profiles().get(owner):
        # 应用设置里的「我的情况」是**这台机器的主人**的。导入的是别人导出的信
        # (eml)时绝不能抄 —— 那会把 Zihao 的情况安到 Chenxi 头上
        facts = _app_facts() if source != "eml" else []
        if facts:
            ed.set_profile(owner, facts)
            log(f"  「我的情况」{len(facts)} 条从应用设置里抄进了 profiles.json")
        else:
            log(f"  profiles.json 里还没有 {owner} 的「我的情况」,标注和带个性化的"
                "那组模型都要用,记得补上")
    groups = defaultdict(int)
    for r in recs:
        groups[sender_group(r["domain"])] += 1
    return {"added": added, "shared": sum(1 for r in recs if r["shared"]),
            "groups": dict(sorted(groups.items()))}


def _app_facts() -> list:
    try:
        p = json.loads((ROOT / "data" / "prefs.json").read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    return [f for f in (p.get("mailFacts") or [])
            if isinstance(f, dict) and str(f.get("v") or "").strip()]


# ── 和另一个标注人交换

def export_bundle(ed: EvalDir, shared_only: bool = True,
                  annotator: str = "", for_owner: str = "") -> dict:
    """打一个包给另一个人:样本(默认只有两人都要标的那部分)、个人情况、
    以及自己的标注(给了 annotator 的话)。

    对方要按「这封信的主人」的情况判重要程度,所以 profiles 要一起带过去。
    合成邮件(synth.py)一律带上:不是谁的隐私,而且有一半是分给对方标的。

    for_owner:再加上这个人**自己的**全部信。她的信是导出成 .eml 交过来、在这台
    机器上进的样本时用 —— 包里正好是她要标的全部,而另一个人不共享的信一封不带。
    """
    emails = [e for e in ed.emails()
              if e.get("shared") or e.get("synthetic") or not shared_only
              or (for_owner and e.get("owner") == for_owner)]
    owners = {e["owner"] for e in emails}
    labels = []
    if annotator:
        ids = {e["id"] for e in emails}
        labels = [r for r in ed.labels(annotator).values() if r["id"] in ids]
    return {"kind": "triage_eval-bundle", "at": now(), "emails": emails,
            "profiles": {o: f for o, f in ed.profiles().items() if o in owners},
            "labels": {annotator: labels} if annotator else {}}


def import_bundle(ed: EvalDir, bundle: dict) -> dict:
    if bundle.get("kind") != "triage_eval-bundle":
        raise ValueError("这不是 triage_eval export 出来的包")
    added = ed.add_emails(bundle.get("emails") or [])
    # 包里标成 shared 的,本地也要标上 —— 本地已经有这封但没标 shared 的情况
    ed.set_shared([e["id"] for e in bundle.get("emails") or [] if e.get("shared")])
    for owner, facts in (bundle.get("profiles") or {}).items():
        if facts and not ed.profiles().get(owner):
            ed.set_profile(owner, facts)
    n_labels = 0
    for ann, rows in (bundle.get("labels") or {}).items():
        mine = ed.labels(ann)
        fresh = [r for r in rows if mine.get(r["id"]) != r]
        if fresh:
            append_jsonl(ed.labels_dir / f"{ann}.jsonl", fresh)
            n_labels += len(fresh)
    return {"emails": added, "labels": n_labels}


def default_range() -> tuple[date, date]:
    """默认的抽样区间:这学期开学到今天(含)。proposal 里定的是 9~11 月。"""
    today = date.today()
    return date(today.year, 9, 1), today + timedelta(days=1)
