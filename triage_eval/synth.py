# -*- coding: utf-8 -*-
"""合成邮件:别的专业的学生会收到什么信,系统还分不分得对。

真实样本只来自两个数据科学研究生的收件箱。这里让模型按一张**固定的场景表**,
替六个不同专业的虚构学生(护理、建筑、法学、音乐表演、机械 co-op、生物博士)
各写 20 封信,加进样本让人标。

三条硬规矩:

1. **金标是人标的,不是生成时定的。** 场景表里写的"预计级别"只用来控制分布,
   存在 synth 字段里,标注页看不到(label.view 只发挑过的字段)。用 Claude 写的信、
   拿 Claude 预设的答案去考 Claude,是循环论证。报告里还会拿"预计级别"和人标的
   金标对一下 —— 那是检验生成器,不是检验被测的系统
2. **翻转对**:每个专业有 4 封"只对这个专业要紧"的信(临床排班变更、评图时间 …),
   原样复制一份放进另一个专业的人的收件箱。同一封信、两份「我的情况」,金标理应
   一高一低 —— 量的正是"个性化到底有没有在起作用"。翻转对两个人都标(一致性也从这儿量)
3. **单独报告**(报告第 12 节),不和真实数据合并:合成信比真信干净、典型,
   分数只说明"换了专业还管不管用",不代表真实准确率

生成用的 prompt 就是下面的 build_prompt —— 论文附录要列出全部 AI prompt,
这一份也在内。
"""
from __future__ import annotations

import json
import re
import tempfile
from datetime import date, datetime, timedelta

from .sample import opaque_id, sender_domain
from .store import EvalDir, now
import mailai

PREFIX = "synthetic-"
START, END = date(2026, 11, 2), date(2026, 11, 28)     # 和真实样本同一段日子

# 六个虚构的学生。「我的情况」用的是应用设置里同样的那几个栏目
PERSONAS = {
    "nursing": {
        "name": "Priya Raman", "email": "raman.pr@northeastern.edu",
        "about": "a third-year BSN nursing student doing a medical-surgical clinical "
                 "rotation this semester",
        "facts": [
            {"k": "我的专业", "v": "护理学本科(BSN)三年级,这学期在 Bayside General Hospital 做内外科临床轮转"},
            {"k": "我的学校", "v": "Northeastern University(波士顿校区)"},
            {"k": "我的住址", "v": "学校宿舍 West Village H"},
            {"k": "我常用的软件", "v": "Canvas、ExamSoft、ACEMAPP(临床排班)、Workday"},
            {"k": "我在用的服务", "v": "Verizon 手机套餐、Chase 信用卡、Spotify 学生会员"},
            {"k": "我在找什么", "v": "明年夏天的 nurse externship"},
        ],
        "specific": [
            ("The clinical coordinator moves this student's next clinical shift at the "
             "hospital to a different date and start time", 3, "学业", True),
            ("Compliance office: the student's BLS certification / flu-shot record expires "
             "before the next shift and must be uploaded by a date", 3, "行政", True),
            ("ExamSoft: the window for the pharmacology exam opens and closes on given dates "
             "and the exam file must be downloaded beforehand", 3, "学业", True),
            ("A hospital's nurse-externship program invites the student to a video interview "
             "at a given time in ET", 3, "求职", True),
            ("Student Nurses Association monthly newsletter with a few events", 1, "订阅", False),
        ],
    },
    "architecture": {
        "name": "Daniel Kowalski", "email": "kowalski.da@northeastern.edu",
        "about": "a second-year Master of Architecture student",
        "facts": [
            {"k": "我的专业", "v": "建筑学硕士(M.Arch)二年级"},
            {"k": "我的学校", "v": "Northeastern University"},
            {"k": "我的住址", "v": "校外合租,房东是 Harbor Realty"},
            {"k": "我常用的软件", "v": "Rhino、Adobe Creative Cloud、Canvas、Slack(工作室群)"},
            {"k": "我在用的服务", "v": "Adobe Creative Cloud 学生版、Eversource 电费、T-Mobile"},
            {"k": "我在找什么", "v": "明年夏天建筑事务所的实习"},
        ],
        "specific": [
            ("The studio coordinator posts the final review (jury) schedule and assigns "
             "this student's time slot and room", 3, "学业", True),
            ("Fabrication lab: the student's laser-cutter booking was cancelled because of "
             "maintenance and must be rebooked", 2, "学业", True),
            ("Pin-up deadline: boards must be uploaded as a single PDF to the studio drive "
             "by a specific time", 3, "学业", True),
            ("An architecture firm invites the student to a portfolio review / internship "
             "interview at a given time", 3, "求职", True),
            ("Adobe Creative Cloud annual student plan renews in a week; the card on file "
             "will be charged", 2, "财务", False),
        ],
    },
    "law": {
        "name": "Sofia Marchetti", "email": "marchetti.so@northeastern.edu",
        "about": "a second-year JD law student",
        "facts": [
            {"k": "我的专业", "v": "法学博士(JD)二年级"},
            {"k": "我的学校", "v": "Northeastern University School of Law"},
            {"k": "我的住址", "v": "Fenway 附近的公寓,房东是 Parkside Properties"},
            {"k": "我常用的软件", "v": "Westlaw、Lexis、TWEN、Canvas"},
            {"k": "我在用的服务", "v": "Bank of America 信用卡、Comcast Xfinity 宽带、Westlaw 学生账号"},
            {"k": "我在找什么", "v": "2027 年联邦法院的书记员(clerkship)职位"},
        ],
        "specific": [
            ("Moot court: the student's oral-argument round is scheduled at a given time "
             "and courtroom; briefs must be exchanged the day before", 3, "学业", True),
            ("Law review: a cite-check assignment with a hard return deadline", 3, "学业", True),
            ("OSCAR reminder: a clerkship application window for a judge closes on a date",
             3, "求职", True),
            ("A judge's chambers invites the student to a clerkship interview and asks for "
             "available times", 3, "求职", True),
            ("Bar-prep company promotion with an early-bird discount", 0, "广告", False),
        ],
    },
    "music": {
        "name": "Ethan Brooks", "email": "brooks.et@northeastern.edu",
        "about": "a Master of Music student in violin performance",
        "facts": [
            {"k": "我的专业", "v": "音乐表演硕士,主修小提琴"},
            {"k": "我的学校", "v": "Northeastern University 音乐系"},
            {"k": "我的住址", "v": "Mission Hill 的合租公寓"},
            {"k": "我常用的软件", "v": "Canvas、学校的琴房预约系统、YouTube"},
            {"k": "我在用的服务", "v": "Mint Mobile、Clarion 乐器保险、Venmo"},
            {"k": "我在找什么", "v": "明年夏天音乐节(festival)的录取和奖学金"},
        ],
        "specific": [
            ("Jury (end-of-semester performance exam) schedule: the student's time slot and "
             "required repertoire list", 3, "学业", True),
            ("Orchestra manager: the sectional rehearsal is moved to a different hall and "
             "time this week", 3, "学业", True),
            ("The staff accompanist asks the student to confirm rehearsal times before the "
             "jury", 2, "学业", True),
            ("A summer music festival reminds applicants that pre-screening recordings are "
             "due on a date", 3, "求职", True),
            ("Instrument insurance policy renewal notice with a due date", 2, "财务", False),
        ],
    },
    "mech_coop": {
        "name": "Kenji Watanabe", "email": "watanabe.ke@northeastern.edu",
        "about": "a fourth-year mechanical engineering student on a full-time co-op at a "
                 "robotics company",
        "facts": [
            {"k": "我的专业", "v": "机械工程本科四年级,这学期在 Vertex Robotics 做全职 co-op"},
            {"k": "我的学校", "v": "Northeastern University"},
            {"k": "我的住址", "v": "公司附近的短租公寓(Airbnb 订的,住到 12 月)"},
            {"k": "我常用的软件", "v": "SolidWorks、Jira、Outlook(公司邮箱转发过来)、Workday"},
            {"k": "我在用的服务", "v": "Airbnb、Fidelity 401(k)(公司的)、Google Fi"},
            {"k": "我在找什么", "v": "毕业后的全职工作"},
        ],
        "specific": [
            ("The co-op manager moves a design review meeting and asks the student to bring "
             "updated CAD drawings", 3, "工作", True),
            ("The university co-op coordinator: the mid-co-op evaluation form is due by a "
             "date", 3, "行政", True),
            ("Company HR: timesheets for the pay period must be submitted by Friday",
             2, "工作", True),
            ("The company extends a full-time offer and asks for a response by a deadline",
             3, "求职", True),
            ("SolidWorks student license expires at the end of the month", 2, "系统通知", False),
        ],
    },
    "bio_phd": {
        "name": "Leila Haddad", "email": "haddad.le@northeastern.edu",
        "about": "a third-year biology PhD student who is also a teaching assistant",
        "facts": [
            {"k": "我的专业", "v": "生物学博士三年级,做线虫神经发育;这学期当 BIOL 1107 实验课的助教"},
            {"k": "我的学校", "v": "Northeastern University"},
            {"k": "我的住址", "v": "Mission Hill 公寓,房东是 Greenleaf Housing"},
            {"k": "我常用的软件", "v": "Benchling、Canvas、Slack(实验室)、Concur(报销)"},
            {"k": "我在用的服务", "v": "Citizens Bank、Eversource 电费、Lemonade 租客保险"},
            {"k": "我在找什么", "v": "暂时不找工作;明年春天要投会议摘要"},
        ],
        "specific": [
            ("IACUC: the student's animal-use protocol renewal is due by a date or work must "
             "stop", 3, "行政", True),
            ("Course instructor: the TA must enter lab-section grades on Canvas by a "
             "deadline", 3, "学业", True),
            ("Core facility: the student's confocal microscope booking is cancelled and must "
             "be rescheduled", 2, "学业", True),
            ("A conference reminds authors that the abstract submission deadline is in a few "
             "days (time given in ET)", 3, "会议", True),
            ("Lab manager: the snack rota for lab meeting, no action needed", 1, "工作", False),
        ],
    },
}
# 翻转对:谁的专业信复制给谁。两两对调 —— 对方收到的就是一封"跟我没关系"的信
PARTNER = {"nursing": "architecture", "architecture": "nursing", "law": "music",
           "music": "law", "mech_coop": "bio_phd", "bio_phd": "mech_coop"}

# 人人都会收到的十五类信。陷阱题是刻意放的:正经但口气很急的账单(原来被判成诈骗过)、
# 冒充学校 IT 的钓鱼、验证码(原来被判成 2 级过)、带时区的时间
GENERIC = [
    ("A professor or TA of one of the student's courses asks students to submit or fill "
     "out something by a specific date within the next three days", 3, "学业"),
    ("A course announcement: a room change or schedule reminder for next week, no action "
     "needed", 2, "学业"),
    ("Canvas notification that a grade was posted for an assignment", 2, "学业"),
    ("A classmate or the academic advisor writes personally and asks a question that needs "
     "a reply", 2, "学业"),
    ("University administration notice with a deadline (registration window, health "
     "insurance waiver, or tuition payment)", 3, "行政"),
    ("A university-wide newsletter or events digest listing several upcoming events with "
     "dates", 1, "订阅"),
    ("Phishing that impersonates the university IT help desk or Duo: urgent tone, asks the "
     "student to re-enter the password through a link; the sender domain and the link "
     "domain do not belong to the university", None, "诈骗"),
    ("A legitimate bill or renewal reminder from a service named in the student's profile, "
     "due within a week, written in an urgent tone", 2, "财务"),
    ("A one-time verification or login code", 0, "验证码"),
    ("A security alert from the real provider's own domain about a sign-in or password "
     "change the student did not make", 2, "系统通知"),
    ("A job-alert digest from LinkedIn or Handshake related to what the student is looking "
     "for", 1, "求职"),
    ("A promotional email from a company the student never mentioned", 0, "广告"),
    ("A social-network notification (new follower, likes, message preview)", 0, "社交"),
    ("The landlord or building manager announces maintenance that requires entering the "
     "unit at a specific date and time", 2, "住房"),
    ("University health center: appointment reminder with a date and time", 2, "健康"),
]

SYSTEM = ("You write realistic synthetic emails for evaluating an email assistant. "
          "Output only the JSON object requested. Do not use any tools.")

SCHEMA = {
    "type": "object",
    "properties": {"emails": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "row": {"type": "integer"},
            "from_name": {"type": "string"},
            "from_addr": {"type": "string"},
            "subject": {"type": "string"},
            "body": {"type": "string"},
            "sent": {"type": "string"},
            "links": {"type": "array", "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "url": {"type": "string"}},
                "required": ["text", "url"], "additionalProperties": False}},
        },
        "required": ["row", "from_name", "from_addr", "subject", "body", "sent", "links"],
        "additionalProperties": False}}},
    "required": ["emails"],
    "additionalProperties": False,
}


def plan(persona: str) -> list[dict]:
    """这个人要写的 20 封:15 封通用 + 5 封专业特有。顺序就是 prompt 里的行号。"""
    rows = [{"scenario": s, "level": lv, "category": c, "flip": False}
            for s, lv, c in GENERIC]
    rows += [{"scenario": s, "level": lv, "category": c, "flip": f}
             for s, lv, c, f in PERSONAS[persona]["specific"]]
    return rows


# 翻转对的那几封会原样复制进另一个专业学生的收件箱。正文要是写着 "Hi Priya",
# 对方一看就是发错人了 —— 判低的理由成了"称呼对不上",而不是"跟我的专业无关",
# 这对信就测不到个性化了。所以这几封写成群发
GROUP = (" [goes to a group or mailing list: greet the group, never use the "
         "student's name]")


def build_prompt(persona: str) -> str:
    p = PERSONAS[persona]
    facts = "\n".join(f"- {f['k']}: {f['v']}" for f in p["facts"])
    rows = "\n".join(f"{i}. {r['scenario']}" + (GROUP if r["flip"] else "")
                     for i, r in enumerate(plan(persona), 1))
    # 身份写死:Claude Code 会把**运行脚本的人**的账号邮箱塞进上下文(实测),
    # 不写明的话模型就拿那个人当收件人 —— 第一次试跑,护理生的信全写给了作者本人
    return f"""Write {len(plan(persona))} emails that could plausibly arrive in the inbox of {p['about']} between {START:%B %d} and {END:%B %d, %Y}.

The student is {p['name']} <{p['email']}>. Use this name and address wherever an email would mention the recipient. Your context may contain another person's name, email address or account details: that is the person running this script, not the student — never use them.

What the student wrote about themselves in the email assistant (in Chinese; the emails themselves are in English):
{facts}

Write exactly one email per row of the plan below, in order, and put the row number in "row".

Plan:
{rows}

Rules:
- Make each email read like the real thing: greeting, concrete details, signature; marketing emails get a footer. Never explain the scenario or mention the plan, levels or categories inside the email.
- Body: plain text, 350-700 characters. Put the facts a reader needs (what, when, where, by when) where they would normally appear in such an email.
- People are fictional: invent names; never use real professors, staff or public figures. Organisations may be well-known brands (LinkedIn, Chase, Amazon, Duo) or plausible fictional ones. University staff write from @northeastern.edu addresses unless the row says the domain is wrong.
- "sent": the send time as YYYY-MM-DD HH:MM in US Pacific time, between {START:%Y-%m-%d} and {END:%Y-%m-%d}; spread the emails over the whole range.
- Dates in the body must be consistent with "sent". Use relative wording ("this Friday", "tomorrow at 3") in about a third of the emails that mention a date, and write an explicit time zone ("2:00 PM ET", "10am PT") in about a third of those that mention a clock time.
- "links": 0-4 links with anchor text and a full URL on a plausible domain (the phishing email's link points to a look-alike domain).
"""


def _ts(sent: str, fallback: datetime) -> str:
    try:
        dt = datetime.strptime(sent.strip()[:16], "%Y-%m-%d %H:%M")
    except ValueError:
        dt = fallback
    lo, hi = datetime.combine(START, datetime.min.time()), datetime.combine(END, datetime.max.time())
    dt = min(max(dt, lo), hi)
    off = -7 if mailai._us_dst(dt.date()) else -8
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + f"{off:+03d}:00"


def records(persona: str, items: list[dict], model: str) -> list[dict]:
    """模型给的一批 -> 样本记录(和 sample.to_record 同一个形状,多了 synthetic / synth)。"""
    owner = PREFIX + persona
    rows = plan(persona)
    out, seen = [], set()
    span = (END - START).days or 1
    for item in items:
        try:
            r = int(item.get("row"))
        except (TypeError, ValueError):
            continue
        if not 1 <= r <= len(rows) or r in seen:
            continue
        seen.add(r)
        row = rows[r - 1]
        name = re.sub(r'["<>]', "", str(item.get("from_name") or "")).strip()
        addr = str(item.get("from_addr") or "").strip().strip("<>")
        frm = f'"{name}" <{addr}>' if name else addr
        subject = str(item.get("subject") or "").strip()[:200]
        links = [{"text": str(l.get("text") or "")[:80], "url": str(l.get("url") or "")}
                 for l in item.get("links") or [] if l.get("url")][:mailai.LINKS_PER_MAIL]
        fallback = datetime.combine(START + timedelta(days=r * span // len(rows)),
                                    datetime.min.time()).replace(hour=9)
        out.append({
            "id": opaque_id(owner, f"{persona}#{r}#{subject}"),
            "owner": owner,
            "ts": _ts(str(item.get("sent") or ""), fallback),
            "from": frm,
            "domain": sender_domain(frm),
            "subject": subject,
            "snippet": str(item.get("body") or "").strip()[:mailai.SNIP_CHARS_DATED],
            "links": links,
            "n_links": len(links),
            "has_body": True,
            "shared": row["flip"],
            "added": now(),
            "synthetic": True,
            "assignee": "",
            "synth": {"persona": persona, "row": r, "scenario": row["scenario"],
                      "intended_level": row["level"], "intended_category": row["category"],
                      "flip": row["flip"], "pair": None, "copy_of": "", "model": model},
        })
    return out


def flip_copies(recs: list[dict]) -> list[dict]:
    """翻转对:专业特有的那几封原样复制给对调的那个人。原件和复制件互相记着对方。"""
    out = []
    for e in recs:
        if not e["synth"]["flip"]:
            continue
        partner = PARTNER[e["synth"]["persona"]]
        owner = PREFIX + partner
        copy = {**e, "id": opaque_id(owner, e["id"]), "owner": owner, "shared": True,
                "synth": {**e["synth"], "persona": partner, "pair": e["id"],
                          "copy_of": e["synth"]["persona"]}}
        e["synth"] = {**e["synth"], "pair": copy["id"]}
        out.append(copy)
    return out


def assign(recs: list[dict], annotators: list[str]) -> None:
    """不是翻转对的那些,两个人轮流分;翻转对两个人都标(shared)。"""
    if not annotators:
        return
    k = 0
    for e in recs:
        if not e["shared"]:
            e["assignee"] = annotators[k % len(annotators)]
            k += 1


def call(persona: str, model: str, cwd) -> tuple[list[dict], float]:
    # 在一个空的临时目录里起 claude:CLI 会把工作目录、git 状态写进上下文,
    # 项目路径里有作者的名字,也没必要让生成器看到
    with tempfile.TemporaryDirectory(prefix="synth-") as neutral:
        got = mailai.call_claude(build_prompt(persona), model, schema=SCHEMA,
                                 cwd=neutral, timeout=900, system=SYSTEM)
    data = got.get("structured")
    if data is None:
        data = json.loads(got["raw"])
    return list((data or {}).get("emails") or []), float(
        (got.get("env") or {}).get("total_cost_usd") or 0)


def generate(ed: EvalDir, personas: list[str], annotators: list[str], model: str,
             log=print) -> dict:
    """生成、复制翻转对、分配,写进样本。已经生成过的人跳过(重跑不重复花钱)。

    翻转对的复制件要等**两边都生成完**才能落盘(复制件是另一个人的信),所以
    一次跑完再写;中途某个人失败了,已经成功的照样写进去。
    """
    todo = [p for p in personas if p not in generated(ed)]
    made, cost, failed = [], 0.0, []
    ed.root.mkdir(parents=True, exist_ok=True)
    for p in todo:
        try:
            items, c = call(p, model, ed.root)
        except Exception as exc:              # noqa: BLE001
            failed.append(f"{p}: {type(exc).__name__}: {exc}"[:300])
            log(f"  ✗ {p}:{exc}")
            continue
        recs = records(p, items, model)
        cost += c
        log(f"  ✓ {p}:{len(recs)}/{len(plan(p))} 封,${c:.3f}")
        made += recs
    copies = flip_copies(made)
    # 复制件的主人可能这一轮没生成(或者失败了),「我的情况」也得在 —— 标注页要给人看
    for p in {e["synth"]["persona"] for e in made + copies}:
        ed.set_profile(PREFIX + p, PERSONAS[p]["facts"])
    made += copies
    assign(made, annotators)
    leaked = leaks(made, set(annotators) | {e["owner"] for e in ed.emails()
                                            if not e.get("synthetic")})
    for mid, who in leaked:
        log(f"  ! {mid} 里出现了「{who}」—— 真人的名字混进了合成信,看一眼要不要删")
    added = ed.add_emails(made)
    return {"added": added, "cost": cost, "failed": failed, "leaked": leaked,
            "skipped": len(personas) - len(todo)}


def leaks(recs: list[dict], names) -> list[tuple[str, str]]:
    """合成信里出现了真人(标注人、真实样本的主人)的名字。

    第一次试跑时护理生的信全是写给作者本人的(CLI 往上下文里塞了账号邮箱),
    prompt 里已经写死了虚构学生的身份,这里再兜一道。
    """
    out = []
    for e in recs:
        text = " ".join([e.get("from") or "", e.get("subject") or "", e.get("snippet") or "",
                         " ".join(l.get("url") or "" for l in e.get("links") or [])]).lower()
        for n in names:
            if n and len(n) >= 3 and n.lower() in text:
                out.append((e["id"], n))
    return out


def generated(ed: EvalDir) -> set[str]:
    """已经生成过**原件**的人。不能看 owner:搭档的翻转复制件也挂在这个人名下,
    这个人自己失败了的话,按 owner 判断会以为他生成过、重跑时跳过。"""
    return {e["synth"]["persona"] for e in ed.emails()
            if e.get("synthetic") and not (e.get("synth") or {}).get("copy_of")}
