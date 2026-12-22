"""
Throwaway read-only probe for KEV-1942, never merged. Account 2 gives many
transactions one identical time at 00-03Z. Which time, and which day does it
mean? Banks post on business days, so the right reading has no weekend. Prints
times shared by several transactions, and counts.
"""

import sys
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from decouple import config

from my_pluggy import PLUGGY_URL, get_api_key

SAO_PAULO = ZoneInfo("America/Sao_Paulo")


def moment_of(raw):
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def main():
    key = get_api_key(config("PLUGGY_CLIENT_ID"), config("PLUGGY_CLIENT_SECRET"))
    found = requests.get(
        f"{PLUGGY_URL}transactions",
        headers={"accept": "application/json", "X-API-KEY": key},
        params={
            "accountId": config("ACCOUNT_2_PLUGGY_ID"),
            "from": str(date.today() - timedelta(days=364)),
            "to": str(date.today()),
            "pageSize": 500,
        },
    ).json()["results"]
    times = Counter(moment_of(t["date"]).time() for t in found)
    for shared, count in times.most_common(4):
        if count < 3:
            continue
        group = [t for t in found if moment_of(t["date"]).time() == shared]
        print(f"=== {shared.isoformat()}Z shared by {count}")
        print("  interest-like:", sum("REND" in t["description"].upper() for t in group))
        utc, local, stored = Counter(), Counter(), Counter()
        for t in group:
            moment = moment_of(t["date"])
            created = moment_of(t["createdAt"])
            utc[moment.strftime("%a")] += 1
            local[moment.astimezone(SAO_PAULO).strftime("%a")] += 1
            day = moment.astimezone(SAO_PAULO).date()
            lag = (created.astimezone(SAO_PAULO).date() - day).days
            stored[lag if lag < 4 else "4+"] += 1
        print("  weekdays if UTC day:", dict(utc))
        print("  weekdays if Sao Paulo day:", dict(local))
        print("  stored, days after the Sao Paulo day:", dict(stored))


try:
    main()
except Exception as error:
    print("probe failed:", type(error).__name__)
    sys.exit(1)
