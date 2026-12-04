# Annotation guidelines — email triage

These guidelines define the ground truth for the evaluation in `triage_eval/`.
Every annotator reads them in full before labeling the shared subset, and both
annotators label the shared subset **independently** (no discussion until both
are done). Disagreements are then resolved in the adjudication view.

> **Draft.** The rules below are a starting point. Agree on any changes
> *before* labeling the shared subset; changing the rules halfway through
> invalidates the agreement numbers.

## 0. Principles

1. **Judge for the owner of the email, not for yourself.** The labeling page
   shows the owner's profile (program, address, services they use, what they
   are looking for). An apartment notice from the owner's own building is not
   marketing; a job alert matters more to someone who is job hunting.
2. **Label only from what is shown.** The page shows exactly the excerpt the
   model sees (subject, sender, date, the first 300–700 characters of the body,
   up to 10 links). If the decisive information is cut off, label what the
   visible text supports and say so in the note.
3. **Never look at the model's output first.** The page hides it on purpose;
   do not open the app's mailbox for these emails while labeling.
4. **When unsure, pick and write a note.** A one-line reason helps
   adjudication far more than a skipped email.
5. **Skip** only when the email cannot be judged at all (empty body, an
   unreadable language, a corrupted message).

## 1. Importance (0–3)

| Level | Name | Definition |
|---|---|---|
| **3** | Urgent | The owner must act personally **and** there is a deadline or a fixed time. |
| **2** | Attention | The owner should know this or reply, but nothing is lost by handling it later today/this week. |
| **1** | FYI | Fine to know; no action expected. |
| **0** | Noise | The owner would rather not have seen it. |

**Tie-breaker — the counterfactual test.** Ask: *if the owner never saw this
email, what would happen?*

- a missed deadline, a penalty, a missed interview or class change → **3**
- a missed reply, a small inconvenience, missing something they would want to know → **2**
- nothing, but it was mildly useful → **1**
- nothing, and it was clutter → **0**

**Recurring cases** (decide by these unless the excerpt clearly says otherwise):

| Email | Level | Why |
|---|---|---|
| Interview invitation / scheduling request with a date | 3 | action + time |
| Course staff: "submit / fill / attend by <date>" | 3 | action + deadline |
| Course staff: room change, recitation announcement, general reminder | 2 | needs to know |
| Canvas "Submission Posted" / grade released | 2 | wants to know, no deadline |
| Personal message from a recruiter, professor or classmate | 2 | may need a reply |
| Bill or renewal from a service the owner uses, with a due date | 2 (3 if overdue / service cut-off within days) | real obligation |
| Order, shipping or delivery notice | 1 | FYI (2 if the owner must be present or act) |
| Newsletters the owner subscribed to | 1 | FYI |
| University-wide newsletters, event digests | 1 (0 if irrelevant to the owner) | |
| Job-alert digests (LinkedIn, Handshake…) | 1 if the owner is job hunting, else 0 | profile decides |
| Verification code / login link | 0 | worthless once used |
| Security alert for activity the owner did **not** initiate | 2 | |
| Promotions, social-network notifications | 0 | |

## 2. Category (pick exactly one)

Pick the **single most specific** category. Categories are tried top to bottom
— the first that fits wins — which is the same order the app's prompt uses.

| Tag | English | Definition |
|---|---|---|
| 诈骗 | Scam | Impersonation, phishing, asks for passwords/codes/money. **Needs evidence**: sender domain does not match the claimed organization, credentials requested, prize/frozen-account urgency, links to an unrelated domain. A payment reminder alone is *not* evidence. |
| 学业 | Academic | Courses, assignments, grades, exams, advisors, TAs |
| 求职 | Career | Applications, interviews, recruiting, internships, offers, job alerts |
| 工作 | Work | Current job: colleagues, projects, reimbursements |
| 会议 | Meeting | A specific meeting, appointment or event the owner should attend |
| 行政 | Admin | University, government, visa, insurance, tax notices |
| 财务 | Finance | Bills, payments, renewals, refunds, payroll — from services the owner uses |
| 住房 | Housing | Landlord, apartment, utilities, internet, maintenance, lease |
| 出行 | Travel | Flights, trains, hotels, itinerary changes |
| 健康 | Health | Appointments, check-ups, claims, pharmacy |
| 订阅 | Subscription | Newsletters and digests the owner signed up for |
| 广告 | Promotion | Marketing the owner did not ask for |
| 社交 | Social | Social-network notifications (likes, follows, message alerts) |
| 娱乐 | Entertainment | Games, media, hobby communities |
| 验证码 | OTP code | One-time codes, login codes, magic links |
| 系统通知 | System notice | Automated status messages, alerts, build results |
| 其他 | Other | None of the above |

Common confusions:

- A course announcement about a recitation → **学业**, not 会议 (the course is
  the more specific frame).
- A university newsletter → **订阅** if it is a regular digest, **行政** if it
  carries a one-off administrative notice.
- A shop's order or delivery notice → **财务** if it is about a payment or
  refund, otherwise **系统通知** (an automated status message). The same shop's
  promotions → **广告**.
- "Your one-time code" → **验证码**; "unusual sign-in to your account" from the
  real provider's domain → **系统通知**.

## 3. Events

Record an event when the email states something **with a specific date** that
the owner must **attend or act on**: an interview, a meeting, a recitation, a
deadline to submit or register.

Do **not** record: event calendars in newsletters, promotional "sale ends
Friday", webinars the owner has not signed up for, dates that are already
past when the email was sent.

| Field | Rule |
|---|---|
| Date | The absolute date. Resolve "tomorrow", "this Friday" from the email's own date (shown on the page). |
| Start / End | Copy the clock time **as written**, 24-hour. Only a start → leave end blank. No time at all → leave both blank (an all-day item). 00:00 counts as a time. |
| Time zone | Copy the zone **as written** (ET, PT, UTC, 北京时间…). **Never convert.** Not stated → leave blank (treated as the owner's home zone). |
| Kind | `截止` (due) for deadlines to submit/register/pay; `到场` (meet) for things to attend; `其他` otherwise. |
| Title | A few words saying what it is. Not scored. |

Record every qualifying event, most important first (it is rare to have more
than two). The app keeps at most two per email; the report accounts for that.

## 4. The shared subset and adjudication

1. Each annotator labels all shared emails (the page shows them first, marked
   "两人都标") without discussing them.
2. Run `python -m triage_eval report` — section 2 shows agreement
   (quadratic-weighted κ for importance, Cohen's κ for category).
3. Run `python -m triage_eval adjudicate` together. For every disagreement,
   decide the final label and write the reason in the note. If the reason
   reveals a gap in these guidelines, fix the guidelines and note the change
   in the report.
4. Only then split and label the remaining emails (each annotator labels their
   own inbox by default).

## 5. Synthetic emails (owners named `synthetic-…`)

These were written by a model for six fictional students in other majors
(`triage_eval/synth.py`). Label them exactly like real emails, with two
reminders:

- **The owner is the fictional student**, not you. Read their profile at the
  top of the page (major, clinical placement, what they are looking for) and
  judge for them. A nursing clinical-shift change is urgent for the nursing
  student and noise for the architecture student — some emails appear in both
  inboxes on purpose, and both copies need their own honest label.
- **Do not guess what the generator intended.** The page does not show it, and
  the gold label is your judgment under these guidelines. If an email is
  unrealistic or self-contradictory, label what it supports and say so in the
  note; skip only if it cannot be judged at all.

The flip-pair copies are shared (both annotators label them); the rest are
split between the annotators.

## 5b. Conventions settled in the first labeling pass (2026-12-02)

The first full pass was made by a model annotator (`claude`, see the README).
Where its labels split on the same kind of email, the cases were settled as
below. They follow from the rules above; they are written down so that human
review uses the same reading.

- **Regular weekly newsletters from a university office** (career center's
  weekly digest, campus weekly newsletter) → 订阅, level 1. A single event
  invitation from the career office → 求职.
- **Optional events the owner has not registered for** (career workshops, panels,
  networking nights) → level 1, no event. Registered → 2, or 3 on the day / with a
  fixed time.
- **Account security mail**: a routine confirmation (new sign-in on a device,
  password changed, app access granted) with nothing suggesting someone else did
  it → 1, 系统通知. Mail where the provider itself flags unusual activity
  ("异常登录", "someone else may have accessed") → 2.
- **Connection requests and "people you may know"** → 0, 社交, even for a job
  seeker. A personal message from a recruiter or a person at a target employer →
  2.
- **Job-alert digests** → 1 for a job-hunting owner, even when the headline role
  is a good match.
- **A classmate's request with a reply-by date** (swap a slot, answer a
  question) → 2, unless the owner's own obligation depends on it.
- **Course registration from the registrar** → 学业 (tried before 行政).
- **Appointments** (counseling, advising) → 会议 when it is about attending a
  slot, which comes before 健康 in the order.
- **Workspace posts** (Viva Engage, Slack channels) → 社交, or 求职 when the
  post is a recruiting / career item.
- **Body does not match the subject** (a stale notice pasted under a new
  subject): label what the visible text supports and say so in the note.

## 6. Privacy

Raw emails, labels and model outputs live only under `data/eval/` (git-ignored).
The public repository contains code, these guidelines, aggregate metrics
(`metrics.json`) and figures. Examples quoted in the paper are redacted, and a
human checks them for names before publishing.
