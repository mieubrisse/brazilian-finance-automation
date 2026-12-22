"""
Throwaway read-only probe for KEV-1942, never merged. For the transactions
Pluggy times at 00-03Z: is that a real evening time, or a placeholder? Some
descriptions name the day themselves (DD/MM), which settles it. Counts only.
"""

import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from decouple import config

from my_pluggy import PLUGGY_URL, get_api_key

STATED_DAY = re.compile(r"\b(\d{2})/(\d{2})\b")
INTEREST = re.compile(r"rend", re.I)


def main():
    key = get_api_key(config("PLUGGY_CLIENT_ID"), config("PLUGGY_CLIENT_SECRET"))
    headers = {"accept": "application/json", "X-API-KEY": key}
    for index in range(3):
        found = requests.get(
            f"{PLUGGY_URL}transactions",
            headers=headers,
            params={
                "accountId": config(f"ACCOUNT_{index}_PLUGGY_ID"),
                "from": str(date.today() - timedelta(days=364)),
                "to": str(date.today()),
                "pageSize": 500,
            },
        ).json()["results"]
        evening, stated, times = [], Counter(), Counter()
        for t in found:
            moment = datetime.fromisoformat(t["date"].replace("Z", "+00:00"))
            if moment.hour >= 3:
                continue
            evening.append(t)
            times[moment.time()] += 1
            text = f"{t.get('description')} {t.get('descriptionRaw')}"
            days = {(int(m), int(d)) for d, m in STATED_DAY.findall(text)}
            if not days:
                stated["names no day"] += 1
                continue
            local = moment.astimezone(ZoneInfo("America/Sao_Paulo"))
            is_local = (local.month, local.day) in days
            is_utc = (moment.month, moment.day) in days
            stated[f"names Sao Paulo day={is_local}, UTC day={is_utc}"] += 1
        print(f"=== account {index}: {len(evening)} at 00-03Z")
        print("  distinct times:", len(times), "| most repeated:", max(times.values(), default=0))
        print("  interest-like:", sum(bool(INTEREST.search(t["description"])) for t in evening))
        for name, count in sorted(stated.items()):
            print(f"  {name}: {count}")


try:
    main()
except Exception as error:
    print("probe failed:", type(error).__name__)
    sys.exit(1)
