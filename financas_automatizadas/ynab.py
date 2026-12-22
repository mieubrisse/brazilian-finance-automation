import re
from datetime import date

import requests
from decouple import config

from schemas import AccountSyncResult, Transaction, TransactionKind

auth_token = config("YNAB_TOKEN")

headers = {"Authorization": "Bearer " + auth_token, "Content-Type": "application/json"}

# YNAB answers a create with this when the account already holds a transaction
# carrying the same import_id. That is the expected outcome for most of what we
# send, because this sync re-sends its whole lookback window every day.
# Spec: https://api.ynab.com/papi/open_api_spec.yaml
ALREADY_IMPORTED_STATUS_CODE = requests.codes.conflict

# YNAB's error ids and names are fixed codes, such as "400" and "bad_request".
# Anything else in those fields is kept out of the public log.
YNAB_ERROR_ID_PATTERN = re.compile(r"\d{3}(\.\d{1,3})?")
YNAB_ERROR_NAME_PATTERN = re.compile(r"[a-z_]{1,40}")


BASE_URL = "https://api.youneedabudget.com/v1"


def get_amount(transaction: Transaction) -> int:
    if transaction.kind == TransactionKind.DEBIT:
        return -abs(transaction.amount)
    else:  # TransactionKind is CREDIT
        return +abs(transaction.amount)


def send_transactions_to_ynab(
    transactions: list[Transaction],
    budget_id: str,
    account_id: str,
) -> AccountSyncResult:
    url = f"{BASE_URL}/budgets/{budget_id}/transactions"

    created_count = 0
    already_imported_count = 0

    for position, transaction in enumerate(transactions, start=1):
        amount = get_amount(transaction)

        payload = {
            "transaction": {
                "account_id": account_id,
                "date": transaction.date.strftime("%Y-%m-%d"),
                "amount": amount,
                "payee_id": None,
                "payee_name": transaction.payee,
                "category_id": None,
                "memo": transaction.description,
                "cleared": "cleared",
                "approved": False,
                "import_id": transaction.external_id,
            }
        }

        response = requests.post(url, json=payload, headers=headers)

        if response.status_code == ALREADY_IMPORTED_STATUS_CODE:
            already_imported_count += 1
            continue

        if not response.ok:
            raise RuntimeError(
                describe_rejection(response, position, len(transactions))
            )

        created_count += 1

    return AccountSyncResult(
        created_count=created_count,
        already_imported_count=already_imported_count,
    )


def get_cleared_balance(budget_id: str, account_id: str) -> int:
    """
    The account's cleared balance in milliunits: what YNAB says the bank holds.

    Not the full balance, which counts a transaction typed in before the bank
    has settled it.
    """
    data = _get_data_or_raise(
        f"budgets/{budget_id}/accounts/{account_id}", "reading the account"
    )
    return data["account"]["cleared_balance"]


def get_transactions_since(
    since: date, budget_id: str, account_id: str
) -> list[dict]:
    """The account's transactions as YNAB reports them, amounts in milliunits."""
    data = _get_data_or_raise(
        f"budgets/{budget_id}/accounts/{account_id}/transactions",
        "listing the account's transactions",
        params={"since_date": since.isoformat()},
    )
    return data["transactions"]


def _get_data_or_raise(
    path: str, description: str, params: dict | None = None
) -> dict:
    response = requests.get(f"{BASE_URL}/{path}", params=params, headers=headers)
    if not response.ok:
        raise RuntimeError(
            f"YNAB returned HTTP {response.status_code} "
            f"({describe_ynab_error(response)}) when {description}. YNAB's full "
            "answer is left out because this log is public."
        )
    return response.json()["data"]


def describe_rejection(
    response: requests.Response, position: int, transaction_count: int
) -> str:
    """
    Says why YNAB refused a transaction, in words safe for a public log.

    The repository is public, so its Action logs are world-readable. That rules
    out the transaction itself (payee, memo, date, amount: for a Pix transfer
    the payee is a private person's name) and YNAB's raw response body, which
    can quote it back. What is left is enough to diagnose: the HTTP status,
    YNAB's error code, and which transaction in the batch it was.
    """
    return (
        f"YNAB returned HTTP {response.status_code} "
        f"({describe_ynab_error(response)}) when creating transaction "
        f"{position} of {transaction_count} in this account. The transaction "
        "and YNAB's full answer are left out because this log is public."
    )


def describe_ynab_error(response: requests.Response) -> str:
    try:
        error = response.json()["error"]
        error_id = str(error["id"])
        error_name = str(error["name"])
    except (ValueError, KeyError, TypeError):
        return "no YNAB error code in the response"

    if not (
        YNAB_ERROR_ID_PATTERN.fullmatch(error_id)
        and YNAB_ERROR_NAME_PATTERN.fullmatch(error_name)
    ):
        return "YNAB error code not in the expected form"

    return f"YNAB error {error_id} '{error_name}'"
