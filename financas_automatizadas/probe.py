"""
Throwaway read-only probe for KEV-1942, never merged. Asks whether Pluggy's
transactions carry a time of day, and in which time zone. Prints counts only.
"""

import sys
from collections import Counter
from datetime import date, datetime, time, timedelta

import requests
from decouple import config

from my_pluggy import PLUGGY_URL, get_api_key


def classify(raw: str) -> str:
    moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if moment.utcoffset() != timedelta(0):
        return "f. not UTC"
    if moment.time() == time(0):
        return "a. exactly 00:00Z (no time of day)"
    if moment.time() == time(3):
        return "b. exactly 03:00Z (midnight in Sao Paulo)"
    if moment.hour < 3:
        return "c. other, 00-03Z (the fix moves these)"
    if moment.hour < 6:
        return "d1. other, 03-06Z"
    if moment.hour < 9:
        return "d2. other, 06-09Z"
    if moment.hour < 12:
        return "d3. other, 09-12Z"
    return "e. other, 12-24Z"


def main():
    key = get_api_key(config("PLUGGY_CLIENT_ID"), config("PLUGGY_CLIENT_SECRET"))
    headers = {"accept": "application/json", "X-API-KEY": key}
    for index in range(3):
        account_id = config(f"ACCOUNT_{index}_PLUGGY_ID")
        counts, page, pages = Counter(), 1, 1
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
            counts.update(classify(t["date"]) for t in answer["results"])
            pages = answer.get("totalPages", 1)
            page += 1
        print(f"=== account {index}: {counts.total()} transactions")
        for name, count in sorted(counts.items()):
            print(f"  {name}: {count}")


try:
    main()
except Exception as error:
    print("probe failed:", type(error).__name__)
    sys.exit(1)
