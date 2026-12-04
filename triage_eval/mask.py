# -*- coding: utf-8 -*-
"""实体遮蔽:把信里具体的课号、人名、地点换成占位符,看分级靠不靠"认得这个名字"。

样本全来自两个作者的收件箱,模型和基线都可能只是记住了"DS5110 的信都要紧"、
"某位老师发的都是 3 级",而不是学会了判断。遮蔽之后还分得对,说明靠的是
语义(老师在说周五前交表);分不对了,差的那一截就是"认名字"的贡献。

**同一个实体在整个数据集里换成同一个占位符**,信里和「我的情况」里也一样 ——
个人情况写着"在上 [COURSE_1]",[COURSE_1] 发来的信照样对得上。不这么做,
遮蔽就等于顺手把个性化也关了,量出来的是两件事的混合。

实体从三处来:
  - 课号:正则(两到四个大写字母 + 四位数字),"DS 5110" 和 "DS5110" 算一个
  - 人名:发件人显示名里像人名的(「Last, First」或两三个首字母大写的词);
    样本的主人自己的名字也算
  - entities.json:手工补的(公寓、导师、公司 …)。`python -m triage_eval entities`
    先生成一份草稿,自己过一遍、补上漏的再用

另外三样不分实体一律换掉:邮箱地址 @ 前面那一半(域名留着 —— "域名和自称的
机构对不上"是判诈骗的依据)、五位以上的数字(Canvas 课程号、作业号、单号)、
链接的路径(只留域名)。

遮蔽召回率要人工抽查:`entities --preview 20` 打印 20 封遮蔽后的信,数漏掉的,
写进报告。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

KINDS = ("COURSE", "PERSON", "PLACE", "ORG")
FILE = "entities.json"

COURSE_RE = re.compile(r"\b([A-Z]{2,4})[ -]?(\d{4})\b")
ADDR_RE = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
URL_RE = re.compile(r"(https?://[^/\s\"'<>]+)[^\s\"'<>]*")
LONGNUM_RE = re.compile(r"\d{5,}")

# 显示名里出现这些词就不是人名(是机构、系统、群发)
_NOT_NAMES = {
    "team", "office", "services", "service", "support", "notifications",
    "notification", "noreply", "no-reply", "reply", "the", "university",
    "northeastern", "canvas", "student", "students", "center", "centre", "career",
    "careers", "news", "info", "admin", "department", "college", "school",
    "program", "programs", "alerts", "alert", "jobs", "job", "linkedin", "google",
    "microsoft", "apple", "amazon", "account", "accounts", "security", "billing",
    "customer", "members", "member", "community", "club", "group", "newsletter",
    "updates", "update", "digest", "daily", "weekly", "via", "and", "of", "for",
    "at", "in", "on", "from", "your", "my", "recruiting", "hr", "staff", "desk",
    "bank", "card", "mobile", "inc", "llc", "ltd", "co", "corp", "app", "store",
}
# 当人名会把日期一起遮掉的词("May 3 截止")
_NOT_NAME_TOKENS = {
    "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "sept", "oct",
    "nov", "dec", "january", "february", "march", "april", "june", "july",
    "august", "september", "october", "november", "december", "monday", "tuesday",
    "wednesday", "thursday", "friday", "saturday", "sunday", "dear", "hi", "hello",
}


def display_name(from_: str) -> str:
    m = re.match(r'\s*"?([^"<]*?)"?\s*<', from_ or "")
    return (m.group(1) if m else "").strip()


def person_tokens(name: str) -> list[str]:
    """显示名像人名就返回名字的各段(「Bowser, Tori」-> [Tori, Bowser]),否则空。

    宁漏勿错:把「LinkedIn Job Alerts」当人名遮掉,等于把判它是求职推送的线索
    也遮了。漏掉的人名靠 entities.json 手补。
    """
    if not name or "@" in name or any(ch.isdigit() for ch in name):
        return []
    if "," in name:
        parts = [p.strip() for p in name.split(",") if p.strip()]
        words = " ".join(reversed(parts)).split()
    else:
        words = name.split()
    if not 2 <= len(words) <= 3:
        return []
    low = [w.lower().strip(".") for w in words]
    if any(w in _NOT_NAMES or w in _NOT_NAME_TOKENS for w in low):
        return []
    if not all(re.fullmatch(r"[A-Z][a-zA-Z'\-]+\.?", w) for w in words):
        return []
    return [w.strip(".") for w in words if len(w.strip(".")) >= 2]


def course_key(m: re.Match) -> str:
    return m.group(1) + m.group(2)


# ── 实体表

def draft(emails: list[dict], profiles: dict, existing: dict | None = None) -> dict:
    """从样本里自动找课号和人名,并进已有的手工表(手工的一条不丢)。

    返回 {种类: [[别名, 别名, …], …], "IGNORE": [...]},同一个内层列表 = 同一个实体。
    自动认错的(比如把某个机构的显示名当成了人名)从列表里删掉之后,再把它写进
    IGNORE —— 不然下次生成草稿又会自动加回来。
    """
    existing = existing or {}
    out = {k: [list(g) for g in existing.get(k, [])] for k in KINDS}
    out["IGNORE"] = list(existing.get("IGNORE") or [])
    ignore = {str(a).lower() for a in out["IGNORE"]}
    have = {k: {a.lower() for g in out[k] for a in g} for k in KINDS}

    def add(kind, aliases):
        aliases = [a for a in aliases if a and a.lower() not in have[kind]
                   and a.lower() not in ignore]
        if aliases:
            out[kind].append(aliases)
            have[kind].update(a.lower() for a in aliases)

    texts = []
    for e in emails:
        texts += [e.get("subject") or "", e.get("snippet") or "", e.get("from") or ""]
    for f in (f for facts in (profiles or {}).values() for f in facts or []):
        texts.append(str(f.get("v") or ""))
    for code in sorted({course_key(m) for t in texts for m in COURSE_RE.finditer(t)}):
        add("COURSE", [code])
    for e in emails:
        toks = person_tokens(display_name(e.get("from") or ""))
        if toks:
            add("PERSON", [" ".join(toks)] + toks)
    for owner in sorted({e.get("owner") or "" for e in emails} | set(profiles or {})):
        if owner and not owner.startswith("synthetic"):
            add("PERSON", [owner.capitalize()])
    return out


def load(root: Path, emails: list[dict], profiles: dict) -> "Masker":
    """有 entities.json 就用它(加上自动找到的新课号、新人名);没有就全自动。"""
    path = Path(root) / FILE
    manual = {}
    if path.exists():
        try:
            manual = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            manual = {}
    return Masker(draft(emails, profiles, manual))


class Masker:
    def __init__(self, table: dict):
        self.placeholder: dict[tuple[str, str], str] = {}   # (种类, 别名小写) -> [KIND_n]
        self.courses: dict[str, str] = {}
        self.counts = {k: len(table.get(k) or []) for k in KINDS}
        cs, ci = [], []                      # 人名区分大小写("Will" ≠ "will"),别的不分
        for kind in KINDS:
            for n, aliases in enumerate(table.get(kind) or [], 1):
                tag = f"[{kind}_{n}]"
                for a in aliases:
                    a = str(a).strip()
                    if not a:
                        continue
                    if kind == "COURSE":
                        m = COURSE_RE.fullmatch(a.upper())
                        self.courses[course_key(m) if m else a.upper()] = tag
                        continue
                    self.placeholder[(kind, a if kind == "PERSON" else a.lower())] = tag
                    (cs if kind == "PERSON" else ci).append(a)
        self._cs = _alternation(cs, 0)
        self._ci = _alternation(ci, re.I)

    def text(self, s: str) -> str:
        if not s:
            return s or ""
        s = URL_RE.sub(r"\1", s)
        s = ADDR_RE.sub(r"[ADDR]@\1", s)
        s = COURSE_RE.sub(lambda m: self.courses.get(course_key(m), "[COURSE]"), s)
        if self._ci:
            s = self._ci.sub(lambda m: self._tag(m.group(0), False), s)
        if self._cs:
            s = self._cs.sub(lambda m: self._tag(m.group(0), True), s)
        return LONGNUM_RE.sub("[NUM]", s)

    def _tag(self, hit: str, person: bool) -> str:
        if person:
            return self.placeholder.get(("PERSON", hit), hit)
        for kind in ("PLACE", "ORG"):
            tag = self.placeholder.get((kind, hit.lower()))
            if tag:
                return tag
        return hit

    def email(self, e: dict) -> dict:
        return {**e, "from": self.text(e.get("from") or ""),
                "subject": self.text(e.get("subject") or ""),
                "snippet": self.text(e.get("snippet") or ""),
                "links": [{**l, "text": self.text(l.get("text") or ""),
                           "url": self.text(l.get("url") or "")}
                          for l in e.get("links") or []]}

    def facts(self, facts) -> list[dict]:
        return [{**f, "v": self.text(str(f.get("v") or ""))} for f in facts or []]


def _alternation(words: list[str], flags: int):
    words = sorted({w for w in words if w}, key=len, reverse=True)   # 长的先配
    if not words:
        return None
    parts = []
    for w in words:
        body = re.escape(w)
        # 英文按词边界配(只看英文字母数字 —— \w 连汉字也算,「你好Tori」就配不上了);
        # 中文没有词边界,原样配
        parts.append(rf"(?<![A-Za-z0-9_]){body}(?![A-Za-z0-9_])"
                     if re.search(r"[A-Za-z0-9]", w) else body)
    return re.compile("|".join(parts), flags)
