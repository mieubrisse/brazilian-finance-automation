from datetime import date, datetime, timedelta, timezone

from decouple import config

import ynab
from interest import enter_interest
from my_pluggy import (
    BANK_TIME_ZONE,
    DEFAULT_LOOKBACK_DAYS,
    check_connection_health,
    get_api_key,
    get_lookback_days,
    get_staleness_reference_time,
    get_transactions,
)
from public_log import describe_error
from schemas import (
    AccountSyncResult,
    ConnectionHealth,
    ConnectionProblem,
    ProblemSeverity,
)

import sys

NAME_ENVVAR_SUFFIX = "NAME"
PLUGGY_ID_ENVVAR_SUFFIX = "PLUGGY_ID"
YNAB_BUDGET_ID_ENVVAR_SUFFIX = "YNAB_BUDGET_ID"
YNAB_ID_ENVVAR_SUFFIX = "YNAB_ID"
ACCT_ENVVAR_SUFFIXES = [
    NAME_ENVVAR_SUFFIX,
    PLUGGY_ID_ENVVAR_SUFFIX,
    YNAB_BUDGET_ID_ENVVAR_SUFFIX,
    YNAB_ID_ENVVAR_SUFFIX,
]

# Optional, unlike the ones above: the first month (YYYY-MM) whose interest to
# enter, for an account whose bank feed leaves interest out. See interest.py.
INTEREST_SINCE_ENVVAR_SUFFIX = "INTEREST_SINCE"

# Optional: the first day (YYYY-MM-DD) to import, for an account whose bank was
# reconnected. See `sync_account`.
IMPORT_SINCE_ENVVAR_SUFFIX = "IMPORT_SINCE"

def get_bank_accounts_from_env():
    """
    Parses the user's provided envvars into bank accounts, ensuring that we have
    at least one bank account, and any bank account has all the information we need
    """
    bank_accounts = []
    idx = 0
    while True:
        envvars = map(lambda suffix: f'ACCOUNT_{idx}_{suffix}', ACCT_ENVVAR_SUFFIXES)

        vars_present = 0
        envvar_to_value = {}
        suffix_to_value = {}
        for i, envvar in enumerate(envvars):
            value = config(envvar, default=None)
            if value is not None:
                vars_present += 1
            envvar_to_value[envvar] = value
            suffix_to_value[ACCT_ENVVAR_SUFFIXES[i]] = value

        if vars_present == 0:
            # If we haven't seen a signle account yet, throw an error
            if idx == 0:
                print("Error: You must define at least one bank account using the following envvars: " + ", ".join(envvars))
                sys.exit(1)

            # Otherwise, the user's done defining bank account info
            break

        # We have at least one piece of information; verify that all fields
        # are filled out and build the return object
        missing_info = False
        for envvar, value in envvar_to_value.items():
            if value is None:
                print("Error: Missing required bank information envvar: " + envvar)
                missing_info = True
        if missing_info:
            sys.exit(1)

        suffix_to_value[INTEREST_SINCE_ENVVAR_SUFFIX] = get_optional_date(
            f"ACCOUNT_{idx}_{INTEREST_SINCE_ENVVAR_SUFFIX}",
            date_format="%Y-%m",
            expected_form="a month written YYYY-MM",
        )
        suffix_to_value[IMPORT_SINCE_ENVVAR_SUFFIX] = get_import_since(
            f"ACCOUNT_{idx}_{IMPORT_SINCE_ENVVAR_SUFFIX}"
        )

        bank_accounts.append(suffix_to_value)
        idx += 1

    return bank_accounts

def get_optional_date(
    envvar: str, date_format: str, expected_form: str
) -> date | None:
    # Empty rather than unset when the workflow passes a repository variable
    # that does not exist.
    raw_date = str(config(envvar, default="")).strip()
    if not raw_date:
        return None
    try:
        return datetime.strptime(raw_date, date_format).date()
    except ValueError:
        print(f"Error: {envvar} must be {expected_form}")
        sys.exit(1)

def get_import_since(envvar: str) -> date | None:
    import_since = get_optional_date(
        envvar,
        date_format="%Y-%m-%d",
        expected_form="a day written YYYY-MM-DD",
    )
    # Tomorrow is a real value: the day after a transaction made today. Anything
    # later is a typo that would leave every transaction out of a green run.
    tomorrow = datetime.now(BANK_TIME_ZONE).date() + timedelta(days=1)
    if import_since is not None and import_since > tomorrow:
        print(f"Error: {envvar} is in the future, so nothing would be imported")
        sys.exit(1)
    return import_since

def main() -> None:
    staleness_reference_time = get_staleness_reference_time()
    announce_staleness_reference_time(staleness_reference_time)

    PLUGGY_CLIENT_ID = config("PLUGGY_CLIENT_ID")
    PLUGGY_CLIENT_SECRET = config("PLUGGY_CLIENT_SECRET")
    pluggy_api_key = get_api_key(
        client_id=PLUGGY_CLIENT_ID,
        client_secret=PLUGGY_CLIENT_SECRET,
    )

    # Mapping envvar suffix -> value
    bank_accounts = get_bank_accounts_from_env()

    total_created = 0
    total_already_imported = 0
    problems_by_account_name = {}

    announce_window()

    print("Syncing...")
    print("")
    for account in bank_accounts:
        name = account[NAME_ENVVAR_SUFFIX]

        print(f'⏳ {name}')

        try:
            health, result = sync_account(
                pluggy_account_id=account[PLUGGY_ID_ENVVAR_SUFFIX],
                ynab_budget_id=account[YNAB_BUDGET_ID_ENVVAR_SUFFIX],
                ynab_account_id=account[YNAB_ID_ENVVAR_SUFFIX],
                pluggy_api_key=pluggy_api_key,
                staleness_reference_time=staleness_reference_time,
                import_since=account[IMPORT_SINCE_ENVVAR_SUFFIX],
            )
        except Exception as sync_error:
            # One broken account must not hide the state of the others, so the
            # failure is recorded and reported with everything else at the end.
            description = describe_error(sync_error, "sync the account")
            print(f"❌ Sync failed: {description}")
            print("")
            problems_by_account_name[name] = [
                ConnectionProblem(
                    severity=ProblemSeverity.BROKEN,
                    description=description,
                )
            ]
            continue

        print(
            f"   Connection: status '{health.status}', "
            f"last synced {describe_timestamp(health.last_updated_at)}, "
            f"consent expires {describe_consent_expiry(health.consent_expires_at)}"
        )
        print(
            f"✅ {result.created_count} new transactions synced "
            f"({result.already_imported_count} already imported)"
        )

        problems = list(health.problems)
        first_interest_month = account[INTEREST_SINCE_ENVVAR_SUFFIX]
        if first_interest_month is not None:
            problems.extend(
                sync_interest(account, first_interest_month, health, pluggy_api_key)
            )
        print("")

        total_created += result.created_count
        total_already_imported += result.already_imported_count

        if problems:
            problems_by_account_name[name] = problems

    print(
        f"🎉 {total_created} total new transactions synced "
        f"({total_already_imported} already imported)"
    )

    if problems_by_account_name:
        report_problems_and_exit(problems_by_account_name)

def announce_staleness_reference_time(staleness_reference_time: datetime) -> None:
    """
    States what connection staleness is measured up to, and how late the run is.

    A late start is not a fault here -- the staleness check is deliberately
    immune to it -- but it is worth a line in the log: GitHub has started this
    workflow over three hours late, and that is otherwise invisible.
    """
    now = datetime.now(timezone.utc)
    lateness_hours = (now - staleness_reference_time).total_seconds() / 3600
    print(
        "Connection staleness is measured up to "
        f"'{staleness_reference_time.isoformat()}' -- the scheduled time on a "
        "scheduled run's first attempt, otherwise this run's own start. This "
        f"run started {lateness_hours:.1f} hours after it."
    )


def announce_window() -> None:
    """
    States the window being requested, and what a wider one than usual can do.

    A wide window spends no bank allowance: it re-reads what Pluggy has already
    stored. The two things worth knowing before running one are that it cannot
    recover a day Pluggy never collected, and that after a bank is reconnected
    it duplicates whatever it covers that was imported before, unless
    ACCOUNT_<n>_IMPORT_SINCE bounds it.
    """
    lookback_days = get_lookback_days()
    print(f"Looking back {lookback_days} days.")

    if lookback_days <= DEFAULT_LOOKBACK_DAYS:
        return

    print("")
    print(
        f"ℹ️  BACKFILL: {lookback_days} days is wider than the daily "
        f"{DEFAULT_LOOKBACK_DAYS}. This only reads what Pluggy has already stored, "
        "so it spends no Open Finance allowance and is safe to repeat. A day "
        "Pluggy never collected from the bank will not appear, however wide the "
        "window. If a bank was reconnected, YNAB does not recognise what was "
        "imported before that, so a window reaching back over it creates "
        "duplicates unless ACCOUNT_<n>_IMPORT_SINCE was set for its accounts at "
        "that reconnect. A date left from an earlier one protects nothing."
    )
    print("")


def sync_account(
    pluggy_account_id: str,
    ynab_budget_id: str,
    ynab_account_id: str,
    pluggy_api_key: str,
    staleness_reference_time: datetime,
    import_since: date | None = None,
) -> tuple[ConnectionHealth, AccountSyncResult]:
    """
    Sends the account's transactions in the lookback window to YNAB.

    Nothing dated before `import_since` is sent. A reconnected bank re-issues
    every transaction under a new id, so YNAB no longer recognises the ones it
    already holds, and without this bound the first run afterwards would
    duplicate the whole window (Linear KEV-1805).
    """
    # The health of the bank connection is checked separately from the
    # transactions themselves, because Pluggy happily returns an empty
    # transaction list for a connection that has been dead for months.
    health = check_connection_health(
        account_id=pluggy_account_id,
        api_key=pluggy_api_key,
        staleness_reference_time=staleness_reference_time,
    )

    transactions = get_transactions(
        account_id=pluggy_account_id,
        api_key=pluggy_api_key,
    )
    if import_since is not None:
        # Judged by the date YNAB would show rather than by the window asked of
        # Pluggy, whose days are UTC: an evening's transaction would slip in.
        fetched_count = len(transactions)
        transactions = [
            transaction
            for transaction in transactions
            if transaction.date >= import_since
        ]
        print(
            f"   Importing from {import_since.isoformat()} on: "
            f"{fetched_count - len(transactions)} older transactions left out"
        )

    result = ynab.send_transactions_to_ynab(
        transactions=transactions,
        budget_id=ynab_budget_id,
        account_id=ynab_account_id,
    )

    return health, result

def sync_interest(
    account: dict,
    first_month: date,
    health: ConnectionHealth,
    pluggy_api_key: str,
) -> list[ConnectionProblem]:
    """
    Enters the last closed month's interest, returning what went wrong, if
    anything. Problems are returned rather than raised because the account's
    transactions have already been sent, and that must still be reported.
    """
    # The balance of a broken connection is not worth comparing, and the run is
    # failing for the connection already.
    if any(problem.severity == ProblemSeverity.BROKEN for problem in health.problems):
        print("   Interest: not checked, because the connection is broken")
        return []

    try:
        outcome = enter_interest(
            first_month=first_month,
            bank_data_as_of=health.last_updated_at,
            pluggy_account_id=account[PLUGGY_ID_ENVVAR_SUFFIX],
            pluggy_api_key=pluggy_api_key,
            ynab_budget_id=account[YNAB_BUDGET_ID_ENVVAR_SUFFIX],
            ynab_account_id=account[YNAB_ID_ENVVAR_SUFFIX],
        )
    except Exception as error:
        description = describe_error(error, "enter the month's interest")
    else:
        print(f"   Interest: {outcome}")
        return []

    print("❌ Interest not entered")
    return [
        ConnectionProblem(severity=ProblemSeverity.BROKEN, description=description)
    ]

def describe_timestamp(timestamp) -> str:
    if timestamp is None:
        return "never"
    return f"'{timestamp.isoformat()}'"

def describe_consent_expiry(consent_expires_at) -> str:
    # Not "never": a missing expiry means it cannot be read, not that the
    # consent lasts forever.
    if consent_expires_at is None:
        return "at an unknown time"
    return f"'{consent_expires_at.isoformat()}'"

def report_problems_and_exit(problems_by_account_name: dict) -> None:
    """
    Prints every problem found and exits non-zero.

    Exiting non-zero is the whole point: it turns the scheduled run red, which
    is the only thing that produces a notification. A run that prints a warning
    and exits 0 is a run nobody ever finds out about.
    """
    all_problems = [
        problem
        for problems in problems_by_account_name.values()
        for problem in problems
    ]
    is_anything_broken = any(
        problem.severity == ProblemSeverity.BROKEN for problem in all_problems
    )

    print("")
    if is_anything_broken:
        print("🚨🚨🚨 ACTION REQUIRED - THE BRAZILIAN SYNC IS BROKEN 🚨🚨🚨")
    else:
        print("⚠️  ACTION REQUIRED SOON - THE BRAZILIAN SYNC IS ABOUT TO BREAK ⚠️")
    print("")

    for account_name, problems in problems_by_account_name.items():
        print(f"{account_name}:")
        for problem in problems:
            print(f"  - [{problem.severity.value}] {problem.description}")
        print("")

    print(
        "Fix the problems above, then re-run this workflow to confirm the sync "
        "is healthy again. If a fix seems to need the bank reconnected at "
        "https://dashboard.pluggy.ai, rule out a fault at Pluggy first: "
        "reconnecting voids duplicate protection. After a reconnect, do not "
        "re-run this workflow to check: follow the numbered steps under "
        "'Duplicates, and when protection disappears' in CLAUDE.md, which also "
        "say what the first sync has to be."
    )

    if is_anything_broken:
        print("")
        print(
            f"NOTE: this sync only looks back {get_lookback_days()} days, so "
            "anything missed that is older than that will NOT arrive on its own "
            "and needs a deliberate backfill -- re-run with LOOKBACK_DAYS set "
            "wide enough to cover the gap."
        )

    sys.exit(1)

if __name__ == "__main__":
    main()
