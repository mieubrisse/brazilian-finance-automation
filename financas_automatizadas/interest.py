"""
Enters a month's interest for a bank whose feed leaves it out.

Nubank pays interest on the checking balance ("Rendimento líquido" on the
statement), but Pluggy sends no transaction for it: asked on 2026-12-22, a
year of the account's transactions held none. The balance Pluggy reports does
include it. So once a month has closed, whatever the bank holds beyond YNAB is
that month's interest, provided every other movement has reached YNAB.

That proviso is why a difference is only believed when it is positive and small.
Anything else means a transaction is missing, duplicated or changed, and
entering it as interest would bury the error, so the run fails instead.

This repository's Action logs are public. Nothing here may print a balance, a
difference or an interest amount, not even in an error.
"""

from collections import defaultdict
from datetime import date, datetime, timedelta
from itertools import accumulate
from zoneinfo import ZoneInfo

import ynab
from my_pluggy import get_account_balance
from schemas import Transaction, TransactionKind

# The bank's months close on its own clock, not on the runner's UTC one.
BANK_TIME_ZONE = ZoneInfo("America/Sao_Paulo")

# How far into a month the previous one is still entered. More than one day, so
# that a missed collection or a failed run gets another try. Not the whole
# month, because the difference keeps growing with the new month's interest.
# A month missed altogether is not lost: the next month's difference holds it.
LAST_DAY_TO_ENTER_PREVIOUS_MONTH = 5

# The most a difference may be, as a percentage of the highest balance the month
# held, and still pass for its interest. Brazil's benchmark rate comes to a little
# over 1% a month in 2026. Not a percentage of the closing balance: interest
# earned before a large payment can be far more than 2% of what the payment left.
MAX_INTEREST_PERCENT_OF_HIGHEST_BALANCE = 2

# The payee the hand-made entries for the months before this existed carry.
INTEREST_PAYEE = "Nubank rendimento"


class ImplausibleInterestError(RuntimeError):
    """The difference from the bank cannot be interest, so nothing was entered."""


def enter_interest(
    first_month: date,
    bank_data_as_of: datetime,
    pluggy_account_id: str,
    pluggy_api_key: str,
    ynab_budget_id: str,
    ynab_account_id: str,
) -> str:
    """
    Enters the interest of the month that last closed, unless it already has
    been, and says what it did in words safe for a public log.

    Call it after the account's transactions were sent to YNAB: until then the
    two balances differ by more than interest. `first_month` is the first day of
    the earliest month to enter; `bank_data_as_of` is when Pluggy last collected
    from the bank, which is the moment its balance describes.
    """
    month = _find_month_to_enter(bank_data_as_of)
    if month is None:
        return "no month to enter today"

    month_name = month.strftime("%Y-%m")
    if month < first_month:
        return f"{month_name} is before the first month to enter"

    # The same every time for one month, so YNAB itself refuses a second entry.
    import_id = f"rendimento:{month_name}"
    transactions = ynab.get_transactions_since(
        since=month, budget_id=ynab_budget_id, account_id=ynab_account_id
    )
    if any(transaction["import_id"] == import_id for transaction in transactions):
        return f"{month_name} is already entered"

    cleared_balance = ynab.get_cleared_balance(
        budget_id=ynab_budget_id, account_id=ynab_account_id
    )
    bank_balance = get_account_balance(pluggy_account_id, pluggy_api_key)
    difference = bank_balance - cleared_balance
    if difference == 0:
        return f"none to enter for {month_name}, YNAB already matches the bank"
    _refuse_unless_plausible(
        difference,
        highest_balance=_find_highest_balance(month, cleared_balance, transactions),
        month_name=month_name,
    )

    result = ynab.send_transactions_to_ynab(
        transactions=[
            Transaction(
                external_id=import_id,
                amount=difference,
                description=f"Rendimento líquido {month_name}",
                date=_find_last_day(month),
                kind=TransactionKind.CREDIT,
                payee=INTEREST_PAYEE,
            )
        ],
        budget_id=ynab_budget_id,
        account_id=ynab_account_id,
    )
    if result.created_count == 0:
        # YNAB remembers the import_id of a transaction someone deleted.
        return f"{month_name} was entered before and then deleted in YNAB"
    return f"{month_name} entered"


def _find_month_to_enter(bank_data_as_of: datetime) -> date | None:
    """
    The first day of the month that last closed, or None outside the first days
    of a month.

    Judged by when the bank was last read rather than by today: the run in the
    small hours of the 1st still holds the evening before's balance, which can
    lack the last day's interest.
    """
    bank_date = bank_data_as_of.astimezone(BANK_TIME_ZONE).date()
    if bank_date.day > LAST_DAY_TO_ENTER_PREVIOUS_MONTH:
        return None
    last_day_of_previous_month = bank_date.replace(day=1) - timedelta(days=1)
    return last_day_of_previous_month.replace(day=1)


def _find_last_day(month: date) -> date:
    a_day_in_the_next_month = month.replace(day=1) + timedelta(days=31)
    return a_day_in_the_next_month.replace(day=1) - timedelta(days=1)


def _find_highest_balance(
    month: date, cleared_balance: int, transactions: list[dict]
) -> int:
    """
    The highest cleared balance the account held overnight in the month, counting
    the one it opened with.

    Worked out backwards from the balance now, so `transactions` has to hold
    everything since the month began. Only overnight balances of the month itself
    count, because nothing else can have earned its interest: neither money that
    came and went within a day nor a deposit made after the month closed.

    The days are only as good as the dates in YNAB, which are Pluggy's UTC ones. A
    movement after 21:00 in São Paulo counts on the next day, so a large one can
    make this too high. Fixing those dates is tracked in Linear KEV-1942.
    """
    change_by_day = defaultdict(int)
    for transaction in transactions:
        if transaction["cleared"] != "uncleared":
            change_by_day[transaction["date"]] += transaction["amount"]

    opening_balance = cleared_balance - sum(change_by_day.values())
    last_day = _find_last_day(month).isoformat()
    changes_within_month = [
        change_by_day[day] for day in sorted(change_by_day) if day <= last_day
    ]
    return max(accumulate(changes_within_month, initial=opening_balance))


def _refuse_unless_plausible(
    difference: int, highest_balance: int, month_name: str
) -> None:
    if difference < 0:
        raise ImplausibleInterestError(
            f"No interest entered for {month_name}: the bank holds LESS than "
            "YNAB's cleared balance, which interest cannot explain. Look for a "
            "payment that never reached YNAB, a duplicate, or a changed amount. "
            "The amounts are left out because this log is public."
        )

    if difference * 100 > highest_balance * MAX_INTEREST_PERCENT_OF_HIGHEST_BALANCE:
        raise ImplausibleInterestError(
            f"No interest entered for {month_name}: the bank holds more than "
            "YNAB's cleared balance by too much to be one month's interest "
            f"(over {MAX_INTEREST_PERCENT_OF_HIGHEST_BALANCE}% of the highest "
            "balance the month held). Look for money received that "
            "never reached YNAB, or a transaction deleted or left uncleared "
            "there. If it really is interest, enter it by hand. The amounts are left out because this log is public."
        )
