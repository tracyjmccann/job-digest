#!/usr/bin/env python3
"""
Daily remote-job digest.

Edit config.yaml (not this file) to change titles, salary minimum, sources, or companies.

Usage:
    python job_digest.py             # search and email the digest
    python job_digest.py --dry-run   # search and print the digest instead of emailing
"""
from __future__ import annotations

import argparse
import html
import os
import re
import smtplib
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import requests
import yaml

HEADERS = {"User-Agent": "Mozilla/5.0 (personal job digest script)"}
TIMEOUT = 30


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------
@dataclass
class Job:
    title: str
    company: str
    url: str
    source: str
    posted: datetime | None
    location: str = ""
    salary_low: float | None = None
    salary_high: float | None = None
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Helpers: dates, text, salary
# ---------------------------------------------------------------------------
def parse_dt(value) -> datetime | None:
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)):
            if value > 1e11:  # milliseconds
                value = value / 1000
            return datetime.fromtimestamp(value, tz=timezone.utc)
        s = str(value).strip()
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def strip_tags(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(s or ""))).strip()


MONEY = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s?([kK])?\b")
SALARY_WORDS = re.compile(
    r"\b(salary|compensation|pay range|base pay|pay scale|annual|base range)\b", re.I
)
PERIOD_TO_YEAR = {
    "YEAR": 1, "YEARLY": 1, "ANNUAL": 1, "MONTH": 12, "MONTHLY": 12,
    "WEEK": 52, "WEEKLY": 52, "DAY": 260, "DAILY": 260, "HOUR": 2080, "HOURLY": 2080,
}


def salary_from_text(text: str | None):
    """Pull (low, high) annual USD figures out of text like '$150K - $180,000'."""
    if not text:
        return None
    vals = []
    for num, k in MONEY.findall(text):
        v = float(num.replace(",", ""))
        if k:
            v *= 1000
        if 30_000 <= v <= 2_000_000:  # ignores hourly rates and stray numbers
            vals.append(v)
    return (min(vals), max(vals)) if vals else None


def salary_from_description(text: str | None):
    """Only look near words like 'salary' / 'compensation' to avoid unrelated $ figures."""
    if not text:
        return None
    chunks = [text[m.start(): m.start() + 300] for m in SALARY_WORDS.finditer(text)]
    return salary_from_text(" ".join(chunks))


def annualize(low, high, period):
    mult = PERIOD_TO_YEAR.get(str(period or "YEAR").upper().replace("PER-", "").strip(), 1)
    lo = float(low) * mult if low else None
    hi = float(high) * mult if high else None
    return lo, hi


def set_salary(job: Job, pair):
    if pair:
        job.salary_low, job.salary_high = pair


def fmt_salary(job: Job) -> str:
    lo, hi = job.salary_low, job.salary_high
    if lo and hi and round(lo) != round(hi):
        return f"${lo:,.0f} - ${hi:,.0f}"
    if lo or hi:
        return f"${(hi or lo):,.0f}"
    return "Salary not listed"


# ---------------------------------------------------------------------------
# Matching: title, remote, location, salary
# ---------------------------------------------------------------------------
TOKEN_FIXES = {"sr": "senior", "jr": "junior", "mgr": "manager"}


def norm_title(t: str) -> str:
    t = re.sub(r"[^a-z0-9 ]+", " ", (t or "").lower())
    return " ".join(TOKEN_FIXES.get(w, w) for w in t.split())


def title_matches(title: str, targets, excludes, threshold: float) -> bool:
    nt = norm_title(title)
    padded = f" {nt} "
    for ex in excludes:
        if f" {norm_title(ex)} " in padded:
            return False
    for target in targets:
        if f" {norm_title(target)} " in padded:
            return True
    tokens = nt.split()
    for target in targets:  # fuzzy fallback catches typos / plurals ("Product Managers")
        t_words = norm_title(target).split()
        k = len(t_words)
        for i in range(len(tokens) - k + 1):
            window = tokens[i:i + k]
            # every word must be close on its own, so "Project" never passes as "Product"
            if all(SequenceMatcher(None, a, b).ratio() >= threshold for a, b in zip(t_words, window)):
                return True
    return False


def location_is_remote(text: str | None) -> bool:
    t = (text or "").lower()
    return "remote" in t and "hybrid" not in t


def location_ok(text: str | None, cfg) -> bool:
    t = (text or "").lower()
    if not t.strip():
        return True

    def has(words):
        return any(re.search(r"(?<![a-z])" + re.escape(w.lower()) + r"(?![a-z])", t) for w in words)

    if has(cfg.get("allow_location_keywords", [])):
        return True
    return not has(cfg.get("exclude_location_keywords", []))


def salary_status(job: Job, cfg) -> str:
    mode = cfg.get("salary_match", "max")
    value = (job.salary_high if mode == "max" else job.salary_low) or job.salary_high or job.salary_low
    if value is None:
        return "unlisted"
    return "ok" if value >= cfg["min_salary"] else "below"


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------
def get_json(url, **kw):
    timeout = kw.pop("timeout", TIMEOUT)
    r = requests.get(url, headers=kw.pop("headers", HEADERS), timeout=timeout, **kw)
    if not r.ok:
        raise RuntimeError(f"HTTP {r.status_code} from {url.split('?')[0]}: {r.text[:200].strip()}")
    return r.json()


DIAG: list[str] = []  # notes shown in the email's run summary

JSEARCH_TIMEOUT = 90  # seconds; JSearch is sometimes slow, and the other sources are not affected
JSEARCH_ATTEMPTS = 2  # one retry after a timeout


REMOTE_PHRASES = re.compile(
    r"\b(fully remote|100% remote|remote[- ]first|remote position|remote role|remote opportunity|"
    r"remote job|work from home|work remotely|work from anywhere|this is a remote|remote \(us|us remote|remote, us)\b",
    re.I,
)


def jsearch_is_remote(d) -> str:
    """Returns 'flag', 'text' or '' (not remote). JSearch's job_is_remote flag has proved unreliable."""
    if d.get("job_is_remote"):
        return "flag"
    head = f"{d.get('job_title') or ''} {d.get('job_location') or ''}".lower()
    if "hybrid" in head:
        return ""
    if "remote" in head or "work from home" in head:
        return "text"
    if str(d.get("job_location") or "").strip().lower() in ("anywhere", "worldwide", "remote"):
        return "text"  # JSearch labels work-from-home results "Anywhere"
    if REMOTE_PHRASES.search((d.get("job_description") or "")[:4000]):
        return "text"
    return ""


def fetch_jsearch(cfg, api_key, errors):
    """Each search runs on its own, so one slow or failed query doesn't lose the others."""
    jobs = []
    headers = {"X-RapidAPI-Key": api_key, "X-RapidAPI-Host": "jsearch.p.rapidapi.com"}
    for q in cfg["search_queries"]:
        data, last_err = None, None
        for attempt in range(1, JSEARCH_ATTEMPTS + 1):
            try:
                data = get_json(
                    "https://jsearch.p.rapidapi.com/search-v2",
                    headers=headers,
                    timeout=JSEARCH_TIMEOUT,
                    params={
                        "query": f"{q} remote",
                        "num_pages": str(cfg.get("jsearch_pages", 1)),
                        "date_posted": cfg.get("jsearch_date_posted", "today"),  # "today" = past 24h; also: 3days, week, month
                        "work_from_home": "true",
                        "country": "us",
                    },
                )
                break
            except requests.exceptions.RequestException as e:  # timeouts / connection drops: retry once
                last_err = e
                print(f"[JSearch] '{q}' attempt {attempt} failed: {e}", file=sys.stderr)
                time.sleep(5)
            except Exception as e:  # HTTP errors (403, 429...) won't improve on retry
                last_err = e
                break
        if data is None:
            errors.append(f"JSearch search '{q}': {last_err}")
            continue
        result = data.get("data") if isinstance(data, dict) else None
        rows = result.get("jobs") if isinstance(result, dict) else None
        if not isinstance(rows, list):
            errors.append(f"JSearch search '{q}': unexpected response format")
            continue
        not_remote = no_date = via_text = 0
        for d in rows:
            kind = jsearch_is_remote(d)
            if not kind:
                not_remote += 1
                continue
            if kind == "text":
                via_text += 1
            if not parse_dt(d.get("job_posted_at_timestamp") or d.get("job_posted_at_datetime_utc")):
                no_date += 1
            job = Job(
                title=d.get("job_title") or "",
                company=d.get("employer_name") or "",
                url=d.get("job_apply_link") or d.get("job_google_link") or "",
                source="JSearch",
                posted=parse_dt(d.get("job_posted_at_timestamp") or d.get("job_posted_at_datetime_utc")),
                location="Remote",
            )
            cur = d.get("job_salary_currency")
            if (d.get("job_min_salary") or d.get("job_max_salary")) and cur in (None, "USD"):
                lo, hi = annualize(d.get("job_min_salary"), d.get("job_max_salary"), d.get("job_salary_period"))
                job.salary_low, job.salary_high = lo, hi
            else:
                set_salary(job, salary_from_description(d.get("job_description")))
            jobs.append(job)
        note = f"JSearch '{q}': {len(rows)} results returned"
        if via_text:
            note += f", {via_text} accepted as remote from their text (flag was false)"
        if not_remote:
            note += f", {not_remote} skipped as not remote"
        if no_date:
            note += f", {no_date} without a usable posting date"
        if rows:
            hint = sorted(k for k in rows[0] if any(w in k for w in ("post", "date", "remote", "time")))
            note += f" (date/remote fields: {', '.join(hint) or 'none found'})"
        DIAG.append(note)
        for d in rows[:3]:
            DIAG.append("   sample: " + " | ".join([
                str(d.get("job_title"))[:50], str(d.get("job_location")), f"is_remote={d.get('job_is_remote')}",
                f"posted={d.get('job_posted_at')}"]))
    return jobs


def fetch_remotive(cfg):
    data = get_json("https://remotive.com/api/remote-jobs", params={"category": "product", "limit": 200})
    jobs = []
    for d in data.get("jobs", []):
        job = Job(
            title=d.get("title") or "",
            company=d.get("company_name") or "",
            url=d.get("url") or "",
            source="Remotive",
            posted=parse_dt(d.get("publication_date")),
            location=d.get("candidate_required_location") or "Remote",
        )
        set_salary(job, salary_from_text(d.get("salary")) or salary_from_description(strip_tags(d.get("description"))))
        jobs.append(job)
    return jobs


def fetch_remoteok(cfg):
    data = get_json("https://remoteok.com/api")
    jobs = []
    for d in data:
        if not isinstance(d, dict) or not (d.get("position") or d.get("title")):
            continue  # first element is a legal notice
        job = Job(
            title=d.get("position") or d.get("title") or "",
            company=d.get("company") or "",
            url=d.get("url") or d.get("apply_url") or "",
            source="RemoteOK",
            posted=parse_dt(d.get("date") or d.get("epoch")),
            location=d.get("location") or "Remote",
        )
        if d.get("salary_min") or d.get("salary_max"):
            job.salary_low = float(d.get("salary_min") or 0) or None
            job.salary_high = float(d.get("salary_max") or 0) or None
        else:
            set_salary(job, salary_from_description(strip_tags(d.get("description"))))
        jobs.append(job)
    return jobs


def fetch_wwr(cfg):
    jobs = []
    for feed in cfg.get("weworkremotely_feeds", []):
        r = requests.get(feed, headers=HEADERS, timeout=TIMEOUT)
        r.raise_for_status()
        root = ET.fromstring(r.content)
        for item in root.iter("item"):
            raw_title = item.findtext("title") or ""
            company, sep, title = raw_title.partition(": ")
            if not sep:
                company, title = "", raw_title
            job = Job(
                title=title,
                company=company,
                url=item.findtext("link") or "",
                source="We Work Remotely",
                posted=parse_dt(item.findtext("pubDate")),
                location=item.findtext("region") or "Remote",
            )
            set_salary(job, salary_from_description(strip_tags(item.findtext("description"))))
            jobs.append(job)
    return jobs


def fetch_greenhouse(name, board):
    data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs", params={"content": "true"})
    jobs = []
    for d in data.get("jobs", []):
        loc = (d.get("location") or {}).get("name", "")
        if not location_is_remote(loc):
            continue
        job = Job(
            title=d.get("title") or "",
            company=name,
            url=d.get("absolute_url") or "",
            source=f"{name} careers (Greenhouse)",
            posted=parse_dt(d.get("first_published") or d.get("updated_at")),
            location=loc,
            extra={"gh_board": board, "gh_id": d.get("id")},
        )
        set_salary(job, salary_from_description(strip_tags(d.get("content"))))
        jobs.append(job)
    return jobs


def enrich_greenhouse(job: Job):
    """Greenhouse hides structured pay data in the single-job endpoint; fetch it only for matches."""
    try:
        d = get_json(
            f"https://boards-api.greenhouse.io/v1/boards/{job.extra['gh_board']}/jobs/{job.extra['gh_id']}",
            params={"pay_transparency": "true"},
        )
        lows, highs = [], []
        for pr in d.get("pay_input_ranges") or []:
            if pr.get("currency_type") not in (None, "USD"):
                continue
            if pr.get("min_cents"):
                lows.append(pr["min_cents"] / 100)
            if pr.get("max_cents"):
                highs.append(pr["max_cents"] / 100)
        if lows or highs:
            job.salary_low = min(lows) if lows else None
            job.salary_high = max(highs) if highs else None
    except Exception:
        pass


def fetch_lever(name, board):
    data = get_json(f"https://api.lever.co/v0/postings/{board}", params={"mode": "json"})
    jobs = []
    for d in data:
        loc = (d.get("categories") or {}).get("location") or ""
        wt = (d.get("workplaceType") or "").lower()
        if wt in ("hybrid", "on-site", "onsite"):
            continue
        if wt != "remote" and not location_is_remote(loc):
            continue
        job = Job(
            title=d.get("text") or "",
            company=name,
            url=d.get("hostedUrl") or "",
            source=f"{name} careers (Lever)",
            posted=parse_dt(d.get("createdAt")),
            location=loc or "Remote",
        )
        sr = d.get("salaryRange") or {}
        if sr.get("min") or sr.get("max"):
            if sr.get("currency") in (None, "USD"):
                interval = str(sr.get("interval") or "year").lower()
                period = "HOUR" if "hour" in interval else "MONTH" if "month" in interval else "YEAR"
                job.salary_low, job.salary_high = annualize(sr.get("min"), sr.get("max"), period)
        else:
            set_salary(job, salary_from_description(d.get("descriptionPlain")))
        jobs.append(job)
    return jobs


def fetch_ashby(name, board):
    data = get_json(
        f"https://api.ashbyhq.com/posting-api/job-board/{board}", params={"includeCompensation": "true"}
    )
    jobs = []
    for d in data.get("jobs", []):
        if d.get("isListed") is False:
            continue
        loc = d.get("location") or ""
        wt = str(d.get("workplaceType") or "").lower()
        if wt in ("hybrid", "onsite", "on-site"):
            continue
        if not (d.get("isRemote") or wt == "remote" or location_is_remote(loc)):
            continue
        job = Job(
            title=d.get("title") or "",
            company=name,
            url=d.get("jobUrl") or d.get("applyUrl") or "",
            source=f"{name} careers (Ashby)",
            posted=parse_dt(d.get("publishedAt")),
            location=loc or "Remote",
        )
        comp = d.get("compensation") or {}
        text = " ".join(
            str(comp.get(k) or "")
            for k in ("compensationTierSummary", "scrapeableCompensationSalarySummary")
        )
        set_salary(job, salary_from_text(text) or salary_from_description(d.get("descriptionPlain")))
        jobs.append(job)
    return jobs


ATS_FETCHERS = {"greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby}


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------
def dedupe(jobs):
    best = {}
    for j in jobs:
        key = (re.sub(r"\W+", "", j.company.lower()), norm_title(j.title))
        cur = best.get(key)
        if cur is None or (cur.salary_high is None and cur.salary_low is None and (j.salary_high or j.salary_low)):
            best[key] = j
    return list(best.values())


def source_group(source: str) -> str:
    return "Company career pages" if " careers (" in source else source


def collect(cfg, errors):
    src = cfg.get("sources", {})
    raw = []

    def run(label, fn):
        try:
            found = fn()
            print(f"[{label}] {len(found)} listings fetched")
            raw.extend(found)
        except Exception as e:  # one bad source should never stop the digest
            print(f"[{label}] FAILED: {e}", file=sys.stderr)
            errors.append(f"{label}: {e}")

    # Company career pages first so they win ties against aggregators.
    if src.get("company_boards"):
        for c in cfg.get("companies") or []:
            fetcher = ATS_FETCHERS.get(str(c.get("ats", "")).lower())
            if not fetcher:
                errors.append(f"{c.get('name')}: unknown ats '{c.get('ats')}'")
                continue
            run(c["name"], lambda c=c, f=fetcher: f(c["name"], c["id"]))
    if src.get("jsearch"):
        key = os.environ.get("JSEARCH_API_KEY", "").strip()
        if key:
            run("JSearch", lambda: fetch_jsearch(cfg, key, errors))
        else:
            errors.append("JSearch skipped: JSEARCH_API_KEY secret is not set")
    if src.get("remotive"):
        run("Remotive", lambda: fetch_remotive(cfg))
    if src.get("remoteok"):
        run("RemoteOK", lambda: fetch_remoteok(cfg))
    if src.get("weworkremotely"):
        run("We Work Remotely", lambda: fetch_wwr(cfg))
    return raw


def filter_jobs(raw, cfg, stats=None):
    """stats (optional) is filled with per-source counts so the email can show where listings were lost."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=cfg.get("lookback_hours", 24))
    keep = []
    stats = stats if stats is not None else {}
    for j in raw:
        st = stats.setdefault(source_group(j.source),
                              {"fetched": 0, "no_date": 0, "recent": 0, "title": 0, "kept": 0, "newest": None})
        st["fetched"] += 1
        if j.posted and (st["newest"] is None or j.posted > st["newest"]):
            st["newest"] = j.posted
        if not j.url:
            continue
        if not j.posted:
            st["no_date"] += 1
            continue
        if j.posted < cutoff:
            continue
        st["recent"] += 1
        if not title_matches(j.title, cfg["job_titles"], cfg.get("exclude_title_keywords", []),
                             cfg.get("title_fuzzy_threshold", 0.85)):
            continue
        st["title"] += 1
        if not location_ok(j.location, cfg):
            continue
        st["kept"] += 1
        keep.append(j)
    return dedupe(keep)


# ---------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------
def esc(s):
    return html.escape(str(s or ""))


def build_email(with_salary, unlisted, errors, cfg, stats=None):
    tz = ZoneInfo(cfg.get("timezone", "America/Chicago"))
    today = datetime.now(tz).strftime("%a %b %d, %Y")

    def posted(j):
        return j.posted.astimezone(tz).strftime("%b %d %I:%M %p") if j.posted else "?"

    def li(j):
        return (
            f'<li style="margin-bottom:14px"><a href="{esc(j.url)}"><b>{esc(j.title)}</b></a><br>'
            f"{esc(j.company)} &middot; {esc(fmt_salary(j))} &middot; {esc(j.location or 'Remote')}<br>"
            f'<span style="color:#777;font-size:12px">via {esc(j.source)} &middot; posted {esc(posted(j))}</span></li>'
        )

    def txt(j):
        return f"- {j.title} | {j.company} | {fmt_salary(j)}\n  {j.url}"

    parts_html = [f"<h2>Job digest &ndash; {esc(today)}</h2>"]
    parts_txt = [f"Job digest - {today}", ""]

    def section(title, jobs):
        parts_html.append(f"<h3>{esc(title)} ({len(jobs)})</h3>")
        parts_txt.append(f"{title} ({len(jobs)})")
        if jobs:
            parts_html.append("<ul>" + "".join(li(j) for j in jobs) + "</ul>")
            parts_txt.extend(txt(j) for j in jobs)
        else:
            parts_html.append("<p><i>None today.</i></p>")
            parts_txt.append("None today.")
        parts_txt.append("")

    section(f"Remote, salary ${cfg['min_salary']:,}+", with_salary)
    if cfg.get("include_unlisted_salary", True):
        section("Remote, matching title, salary not listed", unlisted)
    if stats:
        lines = []
        for name, st in stats.items():
            line = (f"{name}: {st['fetched']} fetched, {st['recent']} posted in last "
                    f"{cfg.get('lookback_hours', 24)}h, {st['title']} matched title, {st['kept']} kept")
            if st.get("newest"):
                hours = (datetime.now(timezone.utc) - st["newest"]).total_seconds() / 3600
                line += f"; newest listing is {hours:.0f}h old"
            if st["no_date"]:
                line += f" ({st['no_date']} had no posting date and were skipped)"
            lines.append(line)
        lines += DIAG
        parts_html.append('<hr><p style="color:#777;font-size:12px"><b>Run summary:</b><br>' +
                          "<br>".join(esc(l) for l in lines) + "</p>")
        parts_txt.append("Run summary:\n" + "\n".join(lines) + "\n")
    if errors:
        parts_html.append('<hr><p style="color:#a00;font-size:12px"><b>Heads up:</b><br>' +
                          "<br>".join(esc(e) for e in errors) + "</p>")
        parts_txt.append("Heads up:\n" + "\n".join(errors))

    total = len(with_salary) + (len(unlisted) if cfg.get("include_unlisted_salary", True) else 0)
    subject = f"Job digest {datetime.now(tz).strftime('%b %d')}: {len(with_salary)} with salary, " \
              f"{len(unlisted) if cfg.get('include_unlisted_salary', True) else 0} unlisted"
    return subject, "\n".join(parts_txt), "".join(parts_html), total


def send_email(cfg, subject, text_body, html_body):
    user = os.environ["GMAIL_ADDRESS"].strip()
    password = os.environ["GMAIL_APP_PASSWORD"].replace(" ", "").strip()
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = cfg.get("email_to") or user
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
        s.login(user, password)
        s.send_message(msg)


# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print the digest instead of emailing it")
    ap.add_argument("--config", default="config.yaml")
    args = ap.parse_args()

    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    # Scheduled runs fire twice a day (winter/summer UTC offsets); only the 8 AM local one proceeds.
    guard = os.environ.get("ONLY_IF_LOCAL_HOUR", "").strip()
    if guard:
        now_local = datetime.now(ZoneInfo(cfg.get("timezone", "America/Chicago")))
        if now_local.hour != int(guard):
            print(f"Local time is {now_local:%H:%M}, not hour {guard}; skipping this trigger.")
            return

    errors = []
    raw = collect(cfg, errors)
    stats = {}
    matches = filter_jobs(raw, cfg, stats)
    if cfg.get("sources", {}).get("jsearch"):
        stats.setdefault("JSearch", {"fetched": 0, "no_date": 0, "recent": 0, "title": 0, "kept": 0})

    for j in matches:  # structured Greenhouse pay data, only for jobs that already matched
        if j.salary_low is None and j.salary_high is None and "gh_id" in j.extra:
            enrich_greenhouse(j)

    with_salary = sorted((j for j in matches if salary_status(j, cfg) == "ok"),
                         key=lambda j: j.salary_high or j.salary_low or 0, reverse=True)
    unlisted = sorted((j for j in matches if salary_status(j, cfg) == "unlisted"),
                      key=lambda j: j.posted, reverse=True)

    subject, text_body, html_body, total = build_email(with_salary, unlisted, errors, cfg, stats)
    print(f"\n{len(with_salary)} with qualifying salary, {len(unlisted)} salary not listed.")

    if args.dry_run:
        print("\n" + subject + "\n\n" + text_body)
        return
    if total == 0 and not cfg.get("email_if_empty", True) and not errors:
        print("No matches; not sending email.")
        return
    send_email(cfg, subject, text_body, html_body)
    print("Email sent.")


if __name__ == "__main__":
    main()
