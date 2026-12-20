"""
Reports what the configured Pluggy credentials can actually see.

Pluggy exposes no endpoint that lists items, so an application's contents cannot
be discovered -- item ids have to be read off the dashboard and handed in. This
script takes them and answers the questions the sync itself cannot: do these
credentials see this item at all, is it healthy, and what are its accounts?

Item and account ids are printed abbreviated, and account balances not at all:
this runs in a public repository and its logs are world-readable.
"""

import os
import re
import sys

import requests
from decouple import config

from my_pluggy import PLUGGY_URL, get_api_key
from public_log import (
    PLUGGY_ID_PATTERN,
    abbreviate,
    abbreviate_ids_in,
    mask_in_action_log,
)

ITEM_IDS_ENVVAR = "ITEM_IDS"


def main() -> None:
    raw_item_ids = os.environ.get(ITEM_IDS_ENVVAR, "").strip()
    if not raw_item_ids:
        print(
            f"Error: set {ITEM_IDS_ENVVAR} to a comma-separated list of Pluggy "
            "item ids, read from the Items list of your application at "
            "https://dashboard.pluggy.ai"
        )
        sys.exit(1)

    item_ids = [item_id for item_id in re.split(r"[,\s]+", raw_item_ids) if item_id]

    # A mistyped id is still most of a real one, so say which, not what.
    malformed_positions = [
        position
        for position, item_id in enumerate(item_ids, start=1)
        if not PLUGGY_ID_PATTERN.fullmatch(item_id)
    ]
    if malformed_positions:
        print(
            f"Error: of the {len(item_ids)} values given, these are not Pluggy "
            f"item ids (by position): {malformed_positions}. An item id is a "
            "UUID, read from the Items list of your application at "
            "https://dashboard.pluggy.ai"
        )
        sys.exit(1)

    for item_id in item_ids:
        mask_in_action_log(item_id)

    print("Authenticating with Pluggy...")
    api_key = get_api_key(
        client_id=config("PLUGGY_CLIENT_ID"),
        client_secret=config("PLUGGY_CLIENT_SECRET"),
    )
    print("✅ Authentication succeeded -- the client id and secret are valid.")
    print("")

    # An item these credentials cannot see is an answer. Not reaching Pluggy is
    # no answer at all, so such a run must not go green.
    was_every_item_answered = True
    for item_id in item_ids:
        try:
            describe_item(item_id, api_key)
        except requests.RequestException as request_error:
            print(
                "❌ Could not reach Pluggy: "
                f"{abbreviate_ids_in(str(request_error))}"
            )
            print("")
            was_every_item_answered = False

    if not was_every_item_answered:
        sys.exit(1)


def describe_item(item_id: str, api_key: str) -> None:
    print(f"=== Item {abbreviate(item_id)} ===")

    item_response = requests.get(
        url=f"{PLUGGY_URL}items/{item_id}",
        headers={"accept": "application/json", "X-API-KEY": api_key},
    )
    if not item_response.ok:
        print(
            f"❌ These credentials CANNOT see this item: HTTP "
            f"{item_response.status_code} -- "
            f"{abbreviate_ids_in(item_response.text)}"
        )
        print("")
        return

    item = item_response.json()
    connector = item.get("connector") or {}
    print(f"  Bank:             {connector.get('name')}")
    print(f"  Status:           {item.get('status')}")
    print(f"  Execution status: {item.get('executionStatus')}")
    print(f"  Created at:       {item.get('createdAt')}")
    print(f"  Last synced:      {item.get('lastUpdatedAt')}")
    print(f"  Consent expires:  {item.get('consentExpiresAt')}")
    print(f"  Next auto-sync:   {item.get('nextAutoSyncAt')}")
    print(f"  Products:         {item.get('products')}")
    print(f"  Error:            {abbreviate_ids_in(str(item.get('error')))}")

    accounts_response = requests.get(
        url=f"{PLUGGY_URL}accounts",
        params={"itemId": item_id},
        headers={"accept": "application/json", "X-API-KEY": api_key},
    )
    if not accounts_response.ok:
        print(
            f"  ❌ Could not list accounts: HTTP "
            f"{accounts_response.status_code} -- "
            f"{abbreviate_ids_in(accounts_response.text)}"
        )
        print("")
        return

    accounts = accounts_response.json().get("results", [])
    print(f"  Accounts ({len(accounts)}):")
    for account in accounts:
        print(
            f"    - {account.get('name')} [{account.get('type')}"
            f"/{account.get('subtype')}] id={abbreviate(account.get('id', ''))} "
            f"{account.get('currencyCode')}"
        )
    print("")


if __name__ == "__main__":
    main()
