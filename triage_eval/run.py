# -*- coding: utf-8 -*-
"""把样本按实验条件跑一遍模型,原始输出全部留档。

实验条件 = 模型 × 有没有「我的情况」(× 可选:开不开思考)。
proposal 里的主设计是 2×2:{sonnet, haiku} × {有, 没有}。思考那一维是
后加的 —— 实测它对成本和延迟的影响比换模型还大(见 mailai.call_claude),
所以留成一个可选的消融。

**同样的信、同样的分批、同样的 prompt。** 每个条件看到的批次完全一样:
按「谁的信」分开(个人情况是按人给的),再按加进样本的顺序每 25 封一批
(mailai.BATCH,和应用一致)。用加入顺序而不是收信时间切批,是为了以后
追加样本时**老批次不变** —— 缓存还能用,不用把钱再花一遍。

缓存键 = 条件 + 第几次重复 + prompt 全文的哈希。命中就不调模型;改了 prompt
(比如改了 mailai 里的规则)键就变了,自然会重跑。失败的批次不进缓存,
下次 run 会再试,但失败本身记在 index.jsonl 里 —— 「输出合法率」要用。
"""
from __future__ import annotations

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime

from .metrics import norm_event
from .store import EvalDir, append_jsonl, now, primary_category, read_jsonl
import mailai

SCOPES = ("all", "shared")
# 估钱用的每封单价(美元),按 25 封一批摊过固定开销之后的粗估。实测出来的:
# 有跑过的条件就用它自己的历史均价,这张表只给第一次跑的时候兜底
EST_PER_MAIL = {("sonnet", True): 0.010, ("sonnet", False): 0.006,
                ("haiku", True): 0.012, ("haiku", False): 0.004}


@dataclass(frozen=True)
class Condition:
    model: str
    profile: bool
    thinking: bool | None = None            # None = CLI 默认(开着)
    effort: str = ""
    # 泛化实验的两个开关(见 mask.py 和报告第 10 节):
    #   mask  课号、人名、地点换成占位符,信和「我的情况」用同一张对照表
    #   swap  给的是**另一个人**的「我的情况」—— 个性化的提升要是来自内容
    #         真对上了,换错人应该不涨甚至变差;换错人照样涨,涨的只是"多了段上下文"
    mask: bool = False
    swap: bool = False

    @property
    def name(self) -> str:
        s = self.model + ("+profile" if self.profile else "")
        if self.swap:
            s += "+swap"
        if self.mask:
            s += "+masked"
        if self.thinking is False:
            s += "+nothink"
        if self.effort:
            s += f"+effort-{self.effort}"
        return s


def conditions(models, profiles, thinking=(None,), effort: str = "",
               masks=(False,), swaps=(False,)) -> list[Condition]:
    return [Condition(m, p, t, effort, k, s) for m in models for p in profiles
            for t in thinking for k in masks for s in swaps
            if p or not s]                   # 换 profile 的前提是给了 profile


def prompt_version() -> str:
    """prompt 模板的指纹:拿一封固定的假信拼一次 prompt,连同输出 schema 取哈希。

    评测要求 prompt **冻结**:在 Zihao 的收件箱上调好之后,看到 Chenxi 那边的
    结果就不能再改(否则 Chenxi 的信也成了开发集)。每次调用都记下这个指纹,
    报告里列出结果来自哪几个版本 —— 混了版本,一眼就看得出来。
    """
    probe = [{"id": "probe", "from": "Probe <probe@example.com>", "subject": "probe",
              "snippet": "probe", "ts": "2026-01-01T00:00:00+00:00", "links": []}]
    text = mailai.build_prompt(probe, [{"k": "probe", "v": "probe"}],
                               mailai.DEFAULT_TAGS, "UTC")
    blob = mailai.SYSTEM + text + json.dumps(mailai.RESULT_SCHEMA, sort_keys=True)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:10]


def batches(ed: EvalDir, scope: str = "all", size: int = mailai.BATCH,
            owners=None) -> list[list[dict]]:
    """owners:只要这几个人的信。"synthetic" 代表全部合成的 persona。

    要它是因为 CLI 会把**登录账号**的邮箱塞进每次调用(见 synth.py):在 Zihao 的
    机器上跑 Chenxi 的信,模型以为收件人是 Zihao。按人分开、各用各的账号跑,
    才和应用里真实的用法一样。分批是按人切的,所以只跑一部分人不影响别人的批次。
    """
    emails = ed.emails()
    if scope == "shared":
        emails = [e for e in emails if e.get("shared")]
    if owners:
        want = set(owners)
        emails = [e for e in emails if e["owner"] in want
                  or ("synthetic" in want and e.get("synthetic"))]
    by_owner: dict[str, list] = {}
    for e in emails:
        by_owner.setdefault(e["owner"], []).append(e)
    out = []
    for owner in sorted(by_owner):
        rows = by_owner[owner]
        for i in range(0, len(rows), size):
            # 批里按收信时间新的在前 —— 应用里待过目的就是这个顺序
            out.append(sorted(rows[i:i + size], key=lambda e: e.get("ts") or "",
                              reverse=True))
    return out


def as_mail(e: dict) -> dict:
    """样本记录 -> build_prompt 认的邮件形状。"""
    return {"id": e["id"], "from": e["from"], "subject": e["subject"],
            "snippet": e["snippet"], "ts": e["ts"], "links": e.get("links") or []}


@dataclass
class Job:
    cond: Condition
    repeat: int
    scope: str
    emails: list
    prompt: str
    key: str


def other_profile(profiles: dict, owner: str) -> list:
    """换 profile 用的:别人的「我的情况」。两个人就是对方;多于两个人按名字轮下一个。"""
    names = sorted(o for o in profiles if o != owner and profiles.get(o))
    if not names:
        return []
    after = [o for o in names if o > owner]
    return profiles[(after or names)[0]]


def plan(ed: EvalDir, conds, repeats: int = 1, scope: str = "all",
         tzname: str = "", owners=None) -> list[Job]:
    profiles = ed.profiles()
    tzname = tzname or mailai.local_tzname()
    masker = None
    if any(c.mask for c in conds):
        from .mask import load as load_masker
        masker = load_masker(ed.root, ed.emails(), profiles)
    jobs = []
    for b in batches(ed, scope, owners=owners):
        owner = b[0]["owner"]
        own = profiles.get(owner) or []
        for c in conds:
            facts = (other_profile(profiles, owner) if c.swap else own) if c.profile else []
            mails = [as_mail(e) for e in b]
            if c.mask:
                mails = [masker.email(m) for m in mails]
                facts = masker.facts(facts)
            prompt = mailai.build_prompt(mails, facts, mailai.DEFAULT_TAGS, tzname)
            for r in range(repeats):
                key = hashlib.sha1(json.dumps(
                    [c.name, c.model, c.thinking, c.effort, r, prompt,
                     mailai.RESULT_SCHEMA], ensure_ascii=False,
                    sort_keys=True).encode("utf-8")).hexdigest()[:16]
                jobs.append(Job(c, r, scope, b, prompt, key))
    return jobs


def cache_path(ed: EvalDir, key: str):
    return ed.runs_dir / "cache" / f"{key}.json"


def cached(ed: EvalDir, job: Job) -> bool:
    return cache_path(ed, job.key).exists()


def estimate(ed: EvalDir, jobs: list[Job]) -> float:
    hist: dict[str, list] = {}
    for r in read_jsonl(ed.runs_dir / "index.jsonl"):
        if not r.get("error") and r.get("n"):
            hist.setdefault(r["cond"], []).append(r["cost"] / r["n"])
    total = 0.0
    for j in jobs:
        h = hist.get(j.cond.name)
        per = (sum(h) / len(h) if h else
               EST_PER_MAIL.get((j.cond.model, j.cond.thinking is not False), 0.012))
        total += per * len(j.emails)
    return total


def main_model(env: dict) -> str:
    """真正干活的那个模型。CLI 会顺手用 haiku 做点后台的事(modelUsage 里
    能看到),所以挑输出 token 最多的那个,而不是第一个。"""
    mu = env.get("modelUsage") or {}
    if not mu:
        return ""
    return max(mu, key=lambda k: (mu[k] or {}).get("outputTokens") or 0)


def execute(ed: EvalDir, jobs: list[Job], workers: int = 2,
            max_cost: float | None = None, log=print) -> dict:
    todo = [j for j in jobs if not cached(ed, j)]
    spent = {"cost": 0.0, "done": 0, "failed": 0, "stopped": ""}
    lock = threading.Lock()
    stop = threading.Event()
    version = prompt_version()

    def one(job: Job):
        if stop.is_set():
            return
        n = len(job.emails)
        base = {"key": job.key, "cond": job.cond.name, **asdict(job.cond),
                "repeat": job.repeat, "scope": job.scope, "n": n, "at": now(),
                "prompt_version": version}
        try:
            call = mailai.call_claude(job.prompt, job.cond.model,
                                      schema=mailai.RESULT_SCHEMA,
                                      cwd=ed.root, timeout=mailai.batch_timeout(n),
                                      effort=job.cond.effort,
                                      thinking=job.cond.thinking)
        except mailai.CallError as exc:
            stop.set()
            spent["stopped"] = str(exc)
            append_jsonl(ed.runs_dir / "index.jsonl",
                         [{**base, "error": f"CallError: {exc}"[:300], "cost": 0}])
            return
        except Exception as exc:              # 超时、模型报错:记一笔,下次再试
            with lock:
                spent["failed"] += 1
            append_jsonl(ed.runs_dir / "index.jsonl",
                         [{**base, "error": f"{type(exc).__name__}: {exc}"[:300],
                           "cost": 0}])
            log(f"  ✗ {job.cond.name} r{job.repeat} {n} 封:{exc}")
            return
        env = call["env"]
        usage = env.get("usage") or {}
        rec = {**base, "ids": [e["id"] for e in job.emails], "raw": call["raw"],
               "secs": call["secs"], "cost": float(env.get("total_cost_usd") or 0),
               "duration_api_ms": env.get("duration_api_ms"),
               "num_turns": env.get("num_turns"),
               "model_id": main_model(env),
               "usage": {k: usage.get(k) for k in (
                   "input_tokens", "output_tokens", "cache_creation_input_tokens",
                   "cache_read_input_tokens")},
               "thinking_tokens": (usage.get("output_tokens_details") or {}
                                   ).get("thinking_tokens"),
               "model_usage": env.get("modelUsage") or {},
               "error": ""}
        path = cache_path(ed, job.key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        append_jsonl(ed.runs_dir / "index.jsonl",
                     [{k: v for k, v in rec.items() if k not in ("raw", "ids")}])
        with lock:
            spent["cost"] += rec["cost"]
            spent["done"] += 1
            log(f"  ✓ {job.cond.name} r{job.repeat} {n} 封 "
                f"{call['secs']:.0f}s ${rec['cost']:.3f}"
                f"(累计 ${spent['cost']:.2f},{spent['done']}/{len(todo)})")
            if max_cost is not None and spent["cost"] >= max_cost:
                stop.set()
                spent["stopped"] = f"花费到了上限 ${max_cost:.2f}"

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for f in as_completed([pool.submit(one, j) for j in todo]):
            f.result()
    spent["skipped_cached"] = len(jobs) - len(todo)
    return spent


# ── 读回来:缓存 -> 每封信一条预测

def predictions(ed: EvalDir) -> list[dict]:
    """把所有缓存的原始输出重新解析一遍。

    **每次都从原始输出重解析**,不存解析结果:mailai.parse_result 改了
    (比如修了个解析的坑),重出报告就自动用上新的,不用再花钱跑模型。
    """
    emails = {e["id"]: e for e in ed.emails()}
    out = []
    for path in sorted((ed.runs_dir / "cache").glob("*.json")):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        batch = [emails.get(i) for i in rec.get("ids") or []]
        if not batch or any(e is None for e in batch):
            continue                          # 样本里删过信,这一批对不上了
        n = len(batch)
        items = mailai.parse_result(
            rec["raw"], n, [len(e.get("links") or []) for e in batch],
            [(mailai.mail_dt(e) or datetime.now()).date() for e in batch])
        raw_by_i = {}
        for x in mailai._as_list(rec["raw"]):
            try:
                raw_by_i.setdefault(int(x.get("i")), x)
            except (TypeError, ValueError):
                continue
        seen = set()
        for it in items:
            if it["i"] in seen:
                continue
            seen.add(it["i"])
            e = batch[it["i"] - 1]
            raw_events = [ev for ev in (norm_event(x) for x in
                          (raw_by_i.get(it["i"], {}).get("events") or [])
                          if isinstance(x, dict)) if ev][:mailai.MAX_EVENTS]
            out.append({
                "id": e["id"], "cond": rec["cond"], "model": rec["model"],
                "profile": rec["profile"], "thinking": rec.get("thinking"),
                "effort": rec.get("effort") or "", "repeat": rec["repeat"],
                "scope": rec["scope"], "model_id": rec.get("model_id") or "",
                "prompt_version": rec.get("prompt_version") or "",
                "level": it["level"], "tags": it["tags"],
                "category": primary_category(it["tags"]),
                "scam": "诈骗" in it["tags"],
                "summary": it["summary"], "why": it["why"],
                # 评测用模型的**原始**日程(只做了格式归一,没换时区),
                # 换算放到 metrics 里单独量;gated 是应用里过了渠道闸之后的
                "events": raw_events,
                "events_gated": mailai.gate_events(it["events"], it["tags"], False),
                "cost": rec["cost"] / n, "secs": rec["secs"] / n,
                "out_tokens": ((rec.get("usage") or {}).get("output_tokens") or 0) / n,
                "thinking_tokens": (rec.get("thinking_tokens") or 0) / n,
                "batch": rec["key"],
            })
    return out


def batch_log(ed: EvalDir) -> list[dict]:
    return read_jsonl(ed.runs_dir / "index.jsonl")
