"""
Reports what the configured Pluggy credentials can actually see.

It answers the questions the sync itself cannot: do these credentials see this
item at all, is it healthy, and what are its accounts?

Pluggy exposes no endpoint that lists items, so an application's contents cannot
be discovered. The items come from one of two places instead: the configured
accounts, each of which names the item it belongs to, or a list read off the
dashboard and handed in, for an item no configured account leads to.

Item and account ids are printed abbreviated, and account balances not at all:
this runs in a public repository and its logs are world-readable. An answer that
could quote a balance is therefore never printed, not even when it is an error.
"""

import re
import sys

import requests
from decouple import config

from my_pluggy import PLUGGY_URL, describe_without_quoting, get_api_key
from public_log import (
    PLUGGY_ID_PATTERN,
    abbreviate,
    abbreviate_ids_in,
    describe_error,
    mask_in_action_log,
)

ITEM_IDS_ENVVAR = "DIAGNOSE_ITEM_IDS"

HOW_TO_GIVE_ITEM_IDS = (
    "To diagnose an item no configured account leads to, such as a connection "
    "that was just remade, read its id from the Items list of your application "
    f"at https://dashboard.pluggy.ai and set {ITEM_IDS_ENVVAR} to it: as a "
    "repository SECRET for the workflow, never as a dispatch input or a "
    "variable, because this repository's run logs are public and show both."
)

# Completes "Could not ..." for an answer that never arrived or arrived corrupt.
READ_ANSWER = "get a readable answer"


def main() -> None:
    given_item_ids = get_given_item_ids()

    print("Authenticating with Pluggy...")
    api_key = get_api_key(
        client_id=config("PLUGGY_CLIENT_ID"),
        client_secret=config("PLUGGY_CLIENT_SECRET"),
    )
    print("✅ Authentication succeeded -- the client id and secret are valid.")
    print("")

    # An item or account these credentials cannot see is an answer. Pluggy being
    # down or unreachable is no answer at all, so such a run must not go green.
    was_everything_answered = True
    if given_item_ids:
        print(
            f"Diagnosing only the {len(given_item_ids)} item(s) listed in "
            f"{ITEM_IDS_ENVVAR}. Delete it to go back to the configured accounts."
        )
        item_ids = given_item_ids
    else:
        item_ids, was_everything_answered = find_items_of_configured_accounts(api_key)
    print("")

    if not item_ids:
        print(f"❌ No item to diagnose. {HOW_TO_GIVE_ITEM_IDS}")
        sys.exit(1)

    for item_id in item_ids:
        try:
            describe_item(item_id, api_key)
        except (RuntimeError, requests.RequestException) as error:
            print(f"❌ No answer from Pluggy: {describe_error(error, READ_ANSWER)}")
            print("")
            was_everything_answered = False

    if not was_everything_answered:
        sys.exit(1)


def get_given_item_ids() -> list[str]:
    """
    The items listed by hand, masked in the Action log before anything prints.

    GitHub masks a secret only as the whole value, so a list of several ids
    leaves each one on its own unmasked until this does it.
    """
    raw_item_ids = config(ITEM_IDS_ENVVAR, default="")
    item_ids = [item_id for item_id in re.split(r"[,\s]+", raw_item_ids) if item_id]

    # A mistyped id is still most of a real one, so say which, not what.
    malformed_positions = [
        position
        for position, item_id in enumerate(item_ids, start=1)
        if not PLUGGY_ID_PATTERN.fullmatch(item_id)
    ]
    if malformed_positions:
        print(
            f"Error: of the {len(item_ids)} values in {ITEM_IDS_ENVVAR}, these "
            f"are not Pluggy item ids (by position): {malformed_positions}. An "
            "item id is a UUID, read from the Items list of your application at "
            "https://dashboard.pluggy.ai"
        )
        sys.exit(1)

    for item_id in item_ids:
        mask_in_action_log(item_id)
    return item_ids


def find_items_of_configured_accounts(api_key: str) -> tuple[list[str], bool]:
    """
    The items behind the accounts the sync is configured with, each once, and
    whether Pluggy answered for every account.
    """
    item_ids = []
    was_every_account_answered = True
    is_any_account_lost = False

    print("Looking up the item behind each configured account...")
    for envvar, account_id in get_configured_account_ids():
        try:
            response = get_answer(f"accounts/{account_id}", api_key)
            item_id = response.json().get("itemId") if response.ok else None
        except (RuntimeError, requests.RequestException) as error:
            print(
                f"  ❌ {envvar}: no answer from Pluggy: "
                f"{describe_error(error, READ_ANSWER)}"
            )
            was_every_account_answered = False
            continue

        if not response.ok:
            print(
                f"  ❌ {envvar}: these credentials CANNOT see this account: HTTP "
                f"{response.status_code}. {describe_without_quoting(response)}"
            )
            is_any_account_lost = True
            continue

        if not item_id:
            print(f"  ❌ {envvar}: Pluggy's account record names no item")
            was_every_account_answered = False
            continue

        mask_in_action_log(item_id)
        print(f"  {envvar}: item {abbreviate(item_id)}")
        if item_id not in item_ids:
            item_ids.append(item_id)

    if is_any_account_lost and item_ids:
        print(f"  {HOW_TO_GIVE_ITEM_IDS}")
    return item_ids, was_every_account_answered


def get_configured_account_ids() -> list[tuple[str, str]]:
    """Each ACCOUNT_<n>_PLUGGY_ID that is set, with its name, counting from 0."""
    account_ids = []
    index = 0
    while True:
        envvar = f"ACCOUNT_{index}_PLUGGY_ID"
        account_id = config(envvar, default=None)
        if account_id is None:
            return account_ids
        # GitHub passes a secret that does not exist as an empty string.
        if account_id:
            account_ids.append((envvar, account_id))
        index += 1


def get_answer(
    path: str, api_key: str, params: dict | None = None
) -> requests.Response:
    """
    Asks Pluggy, raising when it gives no verdict: an outage or a rate limit
    says nothing about whether these credentials can see something.
    """
    response = requests.get(
        url=f"{PLUGGY_URL}{path}",
        params=params,
        headers={"accept": "application/json", "X-API-KEY": api_key},
    )
    is_verdict = (
        response.status_code < requests.codes.server_error
        and response.status_code != requests.codes.too_many_requests
    )
    if not is_verdict:
        raise RuntimeError(
            f"HTTP {response.status_code}. {describe_without_quoting(response)}"
        )
    return response


def describe_item(item_id: str, api_key: str) -> None:
    print(f"=== Item {abbreviate(item_id)} ===")

    item_response = get_answer(f"items/{item_id}", api_key)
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

    accounts_response = get_answer("accounts", api_key, params={"itemId": item_id})
    if not accounts_response.ok:
        print(
            f"  ❌ Could not list accounts: HTTP "
            f"{accounts_response.status_code}. "
            f"{describe_without_quoting(accounts_response)}"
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
