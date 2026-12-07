#!/bin/bash
# launchd job com.tradereminder.daily — weekdays 08:20.
# Sends one iMessage + email listing today's trades for the active strategies
# (NitroPhoenix, TwoSleeves v1.3, TECL/XLK/BIL). See trade_reminder.py.
source "$HOME/.bash_profile"
source "$HOME/stocks/job_guard.sh"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p "$DIR/logs"
LOG="$DIR/logs/reminder-$(date '+%Y-%m-%d_%H%M%S').log"
{
    echo "== Trade reminder $(date) =="
    job_guard_start "TradeReminder" 10 || exit 1
    /usr/bin/python3 "$DIR/trade_reminder.py" "$@"
} >>"$LOG" 2>&1
