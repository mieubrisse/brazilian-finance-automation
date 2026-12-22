"""
Throwaway read-only probe for KEV-1942, never merged. Asks whether Pluggy's
transactions carry a time of day, and in which time zone. Prints counts only.
"""

import sys
from collections import Counter
from datetime import date, datetime, timedelta

import requests
from decouple import config

from my_pluggy import PLUGGY_URL, get_api_key


def moment_of(raw: str) -> datetime:
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def describe_gap(gap: timedelta) -> str:
    hours = gap.total_seconds() / 3600
    if hours < 0:
        return "negative"
    if hours < 3:
        return "under 3h (impossible if local time were labelled UTC)"
    return "3h or more"


def main():
    key = get_api_key(config("PLUGGY_CLIENT_ID"), config("PLUGGY_CLIENT_SECRET"))
    headers = {"accept": "application/json", "X-API-KEY": key}
    by_account = []
    for index in range(3):
        account_id = config(f"ACCOUNT_{index}_PLUGGY_ID")
        found, page, pages = [], 1, 1
        while page <= pages:
            answer = requests.get(
                f"{PLUGGY_URL}transactions",
                headers=headers,
                params={
                    "accountId": account_id,
                    "from": str(date.today() - timedelta(days=364)),
                    "to": str(date.today()),
                    "page": page,
                    "pageSize": 500,
                },
            ).json()
            found += answer["results"]
            pages = answer.get("totalPages", 1)
            page += 1
        by_account.append(found)
        gaps = Counter(
            describe_gap(moment_of(t["createdAt"]) - moment_of(t["date"]))
            for t in found
            if t.get("createdAt")
        )
        print(f"=== account {index}: {len(found)} transactions, stored after:")
        for name, count in sorted(gaps.items()):
            print(f"  {name}: {count}")

    # The same transfer seen from both banks: how far apart do they date it?
    apart = Counter()
    for one in by_account[0]:
        for other in by_account[2]:
            minutes = (
                moment_of(one["date"]) - moment_of(other["date"])
            ).total_seconds() / 60
            is_opposite = one["type"] != other["type"]
            if (
                is_opposite
                and abs(one["amount"]) == abs(other["amount"])
                and abs(minutes) <= 240
            ):
                apart[round(minutes / 60)] += 1
    print("transfers between the banks, hours apart: count", dict(apart))


try:
    main()
except Exception as error:
    print("probe failed:", type(error).__name__)
    sys.exit(1)
