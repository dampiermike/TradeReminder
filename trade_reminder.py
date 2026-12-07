#!/usr/bin/env python3
"""8:20am trade reminder for the active trading strategies.

Reads the newest daily-signal log of each strategy (written the prior afternoon)
and sends ONE iMessage + email listing the trades to place at today's open.
Strategies that say HOLD are listed as "no trade". A strategy whose newest good
signal is older than the prior NYSE session is flagged, so a failed run is not
mistaken for "no trades".

Strategies (TSMX/LeveragedETFTiming is a screen, not a trading strategy — skipped):
  NitroPhoenix   logs/daily-*.log  "ACTION FOR TOMORROW'S OPEN" block
  TwoSleeve v1.3 logs/daily-*.log  first "PENDING TRADES" block (v1.2 is reference only)
  TECL/XLK/BIL   logs/daily-*.log  "ACTION :" line

Env (from ~/.bash_profile): GOOGLE_EMAIL, GOOGLE_APP_PASSWORD,
  TRADE_REMINDER_TO_EMAIL   (default GOOGLE_EMAIL)
  TRADE_REMINDER_SMS        (default first number in PHOENIX_SMS_NUMBERS)

Usage: trade_reminder.py [--today YYYY-MM-DD] [--dry-run] [--always]
  --always  send even when no strategy has a trade (default: only send when
            there is a trade or a stale/missing signal)
"""
from __future__ import annotations

import argparse
import calendar
import os
import re
import smtplib
import subprocess
import sys
from datetime import date, timedelta
from email.mime.text import MIMEText
from pathlib import Path

STOCKS = Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/Stocks"
LOG_DATE = re.compile(r"daily-(\d{4})-(\d{2})-(\d{2})_\d{6}\.log$")


# ── NYSE calendar (same rule set as TwoSleeve/TECL freshness checks) ─────────
def nyse_holidays(year: int) -> set[date]:
    def nth_weekday(month, weekday, n):
        days = [d for d in range(1, calendar.monthrange(year, month)[1] + 1)
                if date(year, month, d).weekday() == weekday]
        return date(year, month, days[n if n < 0 else n - 1])

    def observed(d):
        if d.weekday() == 5:
            return d - timedelta(days=1)
        if d.weekday() == 6:
            return d + timedelta(days=1)
        return d

    a, b, c = year % 19, year // 100, year % 100
    d_, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d_ - g + 15) % 30
    i, k = c // 4, c % 4
    lterm = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 19 * lterm) // 433
    month = (h + lterm - 7 * m + 90) // 25
    day = (h + lterm - 7 * m + 33 * month + 19) % 32
    good_friday = date(year, month, day) - timedelta(days=2)
    return {
        observed(date(year, 1, 1)), nth_weekday(1, 0, 3), nth_weekday(2, 0, 3),
        good_friday, nth_weekday(5, 0, -1), observed(date(year, 6, 19)),
        observed(date(year, 7, 4)), nth_weekday(9, 0, 1), nth_weekday(11, 3, 4),
        observed(date(year, 12, 25)),
    }


def is_session(d: date) -> bool:
    return d.weekday() < 5 and d not in (nyse_holidays(d.year) | nyse_holidays(d.year + 1))


def prior_session(today: date) -> date:
    d = today - timedelta(days=1)
    while not is_session(d):
        d -= timedelta(days=1)
    return d


# ── Log helpers ───────────────────────────────────────────────────────────────
def logs_newest_first(project: str):
    out = []
    for p in (STOCKS / project / "logs").glob("daily-*.log"):
        m = LOG_DATE.search(p.name)
        if m:
            out.append((date(int(m[1]), int(m[2]), int(m[3])), p))
    return sorted(out, key=lambda t: t[1].name, reverse=True)


def newest_with(project: str, marker: str, today: date):
    """Newest log (run before today) that contains marker → (run_date, text)."""
    for d, p in logs_newest_first(project):
        if d >= today:
            continue
        try:
            text = p.read_text(errors="replace")
        except OSError:
            continue
        if marker in text:
            return d, text
    return None, None


def block_after(text: str, marker: str, skip_rules: bool = True) -> list[str]:
    """Non-empty lines after the marker line, up to the first blank line."""
    lines = text.splitlines()
    idx = next(i for i, ln in enumerate(lines) if marker in ln)
    out = []
    for ln in lines[idx + 1:]:
        s = ln.strip()
        if skip_rules and s and set(s) <= set("═─-="):
            if out:
                break
            continue
        if not s:
            if out:
                break
            continue
        out.append(s)
    return out


# ── Per-strategy parsers → (has_trade, [lines]) ───────────────────────────────
def phoenix(text):
    blk = block_after(text, "ACTION FOR TOMORROW'S OPEN")
    head = blk[0] if blk else ""
    no_trade = head.startswith(">>> HOLD") or head.startswith(">>> SIGNAL BLOCKED")
    lines = [ln.replace(">>> ", "").replace("tomorrow's open", "today's open").strip()
             for ln in blk]
    return (not no_trade, lines)


def twosleeve(text):
    # v1.3 is the live strategy and is printed first; v1.2 below is reference only.
    text = text.split("v1.2 previous version")[0]
    blk = block_after(text, "PENDING TRADES")
    no_trade = not blk or blk[0].startswith("No trades")
    return (not no_trade, blk)


def tecl(text):
    m = re.search(r"ACTION\s*:\s*(.+)", text)
    action = m[1].strip() if m else "?"
    return (not action.startswith("HOLD"), [action])


STRATEGIES = [
    # name, project dir, marker proving a complete signal, parser
    ("NitroPhoenix", "NitroPhoenix", "ACTION FOR TOMORROW'S OPEN", phoenix),
    ("TwoSleeves v1.3", "TwoSleeve", "PENDING TRADES", twosleeve),
    ("TECL/XLK/BIL", "TECL_XLK_BIL_timing", "TECL / XLK / BIL TIMING", tecl),
]


# ── Notify ────────────────────────────────────────────────────────────────────
def send_email(to: list[str], subject: str, body: str) -> None:
    user, pw = os.environ.get("GOOGLE_EMAIL", ""), os.environ.get("GOOGLE_APP_PASSWORD", "")
    if not (user and pw):
        print("email: GOOGLE_EMAIL/GOOGLE_APP_PASSWORD not set — skipping", file=sys.stderr)
        return
    msg = MIMEText(body)
    msg["Subject"], msg["From"], msg["To"] = subject, user, ", ".join(to)
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
            s.login(user, pw)
            s.sendmail(user, to, msg.as_string())
        print(f"email sent → {', '.join(to)}")
    except Exception as e:
        print(f"email failed — {e}", file=sys.stderr)


def send_imessage(number: str, body: str) -> None:
    script = '''
on run argv
    tell application "Messages"
        set svc to first service whose service type = iMessage
        send (item 2 of argv) to participant (item 1 of argv) of svc
    end tell
end run
'''
    try:
        subprocess.run(["osascript", "-e", script, number, body],
                       check=True, capture_output=True, timeout=30)
        print(f"iMessage sent → {number}")
    except Exception as e:
        err = getattr(e, "stderr", b"") or b""
        print(f"iMessage to {number} failed — {e} {err.decode(errors='replace').strip()}",
              file=sys.stderr)


# ── Main ──────────────────────────────────────────────────────────────────────
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--today", help="YYYY-MM-DD override (testing)")
    ap.add_argument("--dry-run", action="store_true", help="print, don't send")
    ap.add_argument("--always", action="store_true", help="send even with no trades")
    args = ap.parse_args()
    today = date.fromisoformat(args.today) if args.today else date.today()

    if not is_session(today):
        print(f"{today} is not an NYSE session — no reminder.")
        return 0
    expected = prior_session(today)

    sections, any_trade, any_problem = [], False, False
    for name, project, marker, parse in STRATEGIES:
        run_date, text = newest_with(project, marker, today)
        if text is None:
            sections.append((name, "⚠️", [f"No signal log found — check {project}/logs"]))
            any_problem = True
            continue
        try:
            has_trade, lines = parse(text)
        except Exception as e:
            sections.append((name, "⚠️", [f"Could not read signal ({e})"]))
            any_problem = True
            continue
        if run_date < expected:
            any_problem = True
            lines = [f"STALE: newest signal is from {run_date:%a %m/%d}, expected "
                     f"{expected:%a %m/%d}. Run failed? Last known:"] + lines
            sections.append((name, "⚠️", lines))
        else:
            sections.append((name, "🔔" if has_trade else "✅", lines if has_trade else ["No trade — hold."]))
        any_trade |= has_trade

    if not (any_trade or any_problem or args.always):
        print(f"{today}: no trades and all signals fresh — nothing to send.")
        for name, icon, lines in sections:
            print(f"  {icon} {name}: {lines[0]}")
        return 0

    head = "TRADE TODAY at the open" if any_trade else "No trades today"
    if any_problem:
        head += " (⚠️ check signals)"
    body_lines = [f"📈 {today:%a %m/%d} 8:20 — {head}", ""]
    for name, icon, lines in sections:
        body_lines.append(f"{icon} {name}")
        body_lines += [f"   {ln}" for ln in lines]
        body_lines.append("")
    body = "\n".join(body_lines).rstrip() + "\n"

    print(body)
    if args.dry_run:
        return 0

    to = [e.strip() for e in os.environ.get("TRADE_REMINDER_TO_EMAIL",
                                            os.environ.get("GOOGLE_EMAIL", "")).split(",") if e.strip()]
    sms = os.environ.get("TRADE_REMINDER_SMS",
                         os.environ.get("PHOENIX_SMS_NUMBERS", "").split(",")[0]).strip()
    if sms:
        send_imessage(sms, body)
    if to:
        send_email(to, f"📈 {head} — {today:%a %m/%d}", body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
