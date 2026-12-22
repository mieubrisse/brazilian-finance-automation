"""
Throwaway read-only probe for KEV-1800, never merged. Asks whether Pluggy sends
Nubank's interest. Prints counts, months, field names and yes/no only: no amount.
"""
import re
import sys
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal

import requests
from decouple import config

from my_pluggy import PLUGGY_URL, get_api_key

INTEREST = re.compile(r"rendimento|\brend\b|juros|remunera|yield|interest", re.I)
YNAB = "https://api.ynab.com/v1"


def main():
    key = get_api_key(config("PLUGGY_CLIENT_ID"), config("PLUGGY_CLIENT_SECRET"))
    ph = {"accept": "application/json", "X-API-KEY": key}
    yh = {"Authorization": "Bearer " + config("YNAB_TOKEN")}
    for i in (0, 2):
        print(f"=== account {i}")
        aid = config(f"ACCOUNT_{i}_PLUGGY_ID")
        acct = requests.get(f"{PLUGGY_URL}accounts/{aid}", headers=ph).json()
        print("account fields:", sorted(acct))
        print("balance type:", type(acct.get("balance")).__name__)
        print("account updatedAt:", acct.get("updatedAt"))
        bank = acct.get("bankData") or {}
        for k in sorted(bank):
            v = bank[k]
            if isinstance(v, (int, float)):
                print(f"bankData.{k}: number, nonzero={v != 0}, "
                      f"equals balance={v == acct['balance']}")
            else:
                print(f"bankData.{k}: {type(v).__name__}")

        txs, page, pages = [], 1, 1
        start = date.today() - timedelta(days=364)
        while page <= pages:
            d = requests.get(f"{PLUGGY_URL}transactions", headers=ph, params={
                "accountId": aid, "from": str(start), "to": str(date.today()),
                "page": page, "pageSize": 500}).json()
            txs += d["results"]
            pages = d.get("totalPages", 1)
            page += 1
        print("transactions:", len(txs), "by status:", dict(Counter(t.get("status") for t in txs)))
        hits = [t for t in txs if INTEREST.search(" ".join(
            str(t.get(k)) for k in ("description", "descriptionRaw", "category", "operationType")))]
        print("interest-like:", len(hits), "by month:", dict(sorted(Counter(t["date"][:7] for t in hits).items())))
        print("operationTypes:", dict(Counter(t.get("operationType") for t in txs)))

        b, a = config(f"ACCOUNT_{i}_YNAB_BUDGET_ID"), config(f"ACCOUNT_{i}_YNAB_ID")
        ya = requests.get(f"{YNAB}/budgets/{b}/accounts/{a}", headers=yh).json()["data"]["account"]
        yt = requests.get(f"{YNAB}/budgets/{b}/accounts/{a}/transactions", headers=yh,
                          params={"since_date": str(start)}).json()["data"]["transactions"]
        have = {t["import_id"] for t in yt if t.get("import_id")}
        missing = [t for t in txs if t["id"] not in have]
        print("in Pluggy, id not in YNAB, by month:", dict(sorted(Counter(t["date"][:7] for t in missing).items())))
        print("YNAB uncleared balance is zero:", ya["uncleared_balance"] == 0)
        diff = Decimal(str(acct["balance"])) * 1000 - ya["cleared_balance"]
        sign = "zero" if diff == 0 else "positive" if diff > 0 else "NEGATIVE"
        print("bank minus YNAB cleared:", sign, "| within 2% of balance:",
              abs(diff) <= abs(Decimal(str(acct["balance"])) * 1000) * Decimal("0.02"))


try:
    main()
except Exception as e:
    print("probe failed:", type(e).__name__, "at line", e.__traceback__.tb_lineno,
          e.__traceback__.tb_next.tb_lineno if e.__traceback__.tb_next else "")
    sys.exit(1)
