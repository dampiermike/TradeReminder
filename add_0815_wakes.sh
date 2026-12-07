#!/bin/bash
# Schedule one-off 08:15 wakes on weekdays through 2027-12-31 (backup for the 08:20 trade reminder).
d=$(date +%Y-%m-%d)
end=2027-12-31
while [[ "$d" < "$end" || "$d" == "$end" ]]; do
  dow=$(date -j -f %Y-%m-%d "$d" +%u)
  if [ "$dow" -le 5 ]; then
    pmset schedule wake "$(date -j -f %Y-%m-%d "$d" +%m/%d/%y) 08:15:00"
  fi
  d=$(date -j -v+1d -f %Y-%m-%d "$d" +%Y-%m-%d)
done
pmset -g sched | grep -c "08:15:00"
