from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import requests
from decouple import config

from public_log import (
    PLUGGY_ID_PATTERN,
    abbreviate,
    abbreviate_ids_in,
    describe_error,
)
from schemas import ConnectionHealth, ConnectionProblem, ProblemSeverity, Transaction

PLUGGY_URL = "https://api.pluggy.ai/"

# The clock the banks' days and months run on. Pluggy's own times are UTC.
BANK_TIME_ZONE = ZoneInfo("America/Sao_Paulo")

# This sync only reads what Pluggy has already stored. Open Finance does limit
# how often transactions can be fetched, but the limit is on Pluggy fetching
# from the bank, not on us reading Pluggy, so no window set here can use it up.
# See "Backfilling a gap" in CLAUDE.md.
#
# Two weeks, because Pluggy can store a day a week or more after its date, and a
# day that lands outside the window never reaches YNAB (Linear KEV-1805).
DEFAULT_LOOKBACK_DAYS = 14

# Pluggy's maximum, and its default. `get_transactions` reads one page only, so
# this is also the most transactions one window can hold.
TRANSACTION_PAGE_SIZE = 500

# YNAB's unit for amounts: https://api.ynab.com/#formats
MILLIUNITS_PER_CURRENCY_UNIT = 1000

# A connection that has not refreshed in this long has stopped feeding us data.
# Staleness is measured up to the run's SCHEDULED time, not to when GitHub got
# round to starting it -- see `get_staleness_reference_time`.
#
# Two days means: alarm on the second missed daily collection, not the first.
#
# Not on the first, because healthy connections miss one now and then, and a
# false alarm here is worse than a late one, as the history below records. At
# the 06:00Z scheduled time Nubank is normally 5-7 hours stale and Itau 8-10. In
# the 59 scheduled runs from 2026-10-24 to 2026-12-21, one missed collection
# took Nubank to 30.7 hours (10-26) and both banks past 29, Itau to 32.2
# (11-29). Each time the next run was healthy again, so a limit of 26-30 hours
# would have cried wolf twice.
#
# Nor would a limit in between help. Each miss adds 24 hours, so a second one
# puts either bank past 52, and anything from about 35 to 52 hours trips on the
# very same run as 48.
#
# Not on the third, because of what a late alarm costs. Pluggy support says its
# routine collection reaches back only about 7 days (2026-10-23), so days a
# connection stays frozen for longer than that may be recoverable only by asking
# Pluggy ("Backfilling a gap" in CLAUDE.md has the detail). At a limit of three
# days, Nubank's October outage froze on the 12th and was caught on the 15th; at
# two, the run of the 14th would have failed, leaving more than four of those
# seven days to act in.
#
# History, because this was disabled once and the reversal matters: Kevin's read
# was that `lastUpdatedAt` tracks manual edits to the item rather than data
# refresh, which would have made this a daily false alarm, so it was removed.
# Evidence since says otherwise. Through the outage both items sat frozen at
# timestamps months old; since Pluggy fixed their side, both advance every single
# day. So the field does track collection, and this check would have caught the
# outage within days of it starting instead of ten weeks later.
MAX_CONNECTION_STALENESS_DAYS = 2

# The connection's consent expires, and when it does the connection goes dark
# silently. Warn while there is still time to renew it, but keep the window
# short so the warning stays urgent instead of becoming background noise.
#
# For the MeuPluggy items this pipeline reads, the item's `consentExpiresAt` is
# the Meu Pluggy authorization -- the one-year grant every MeuPluggy item reads
# through -- not the Open Finance consent of the bank connection inside Meu
# Pluggy, which this application cannot see at all. See "Two consents, one
# visible" in CLAUDE.md.
#   https://docs.pluggy.ai/en/docs/guides/meu-pluggy-personal-use
CONSENT_EXPIRY_WARNING_DAYS = 14

# Per the Meu Pluggy guide above: no API call or automatic sync can renew the
# authorization, and the item it lands on afterwards may not be the old one.
CONSENT_RENEWAL_INSTRUCTIONS = (
    "Renewing takes a person: at https://dashboard.pluggy.ai open Applications "
    "-> this application -> Demo -> Connect Account, choose MeuPluggy (not the "
    "bank) and sign in. Afterwards check in the dashboard whether the data "
    "moved to a new item, which it can do while the old account ids still "
    "resolve. If it moved, import_id duplicate "
    "protection is gone, so do NOT just update the ACCOUNT_<n>_PLUGGY_ID "
    "secrets: follow the numbered steps under 'Duplicates, and when protection "
    "disappears' in CLAUDE.md from step 2 on, which set "
    "ACCOUNT_<n>_IMPORT_SINCE first."
)


def get_api_key(client_id: str, client_secret: str) -> str:
    """
    Logs in to Pluggy. Both programs let a failure here end the run, traceback
    and all, in a public log, and GitHub does not mask the key, so an error
    raised here never quotes the answer.
    """
    try:
        response = requests.post(
            f"{PLUGGY_URL}auth",
            json={
                "clientId": client_id,
                "clientSecret": client_secret,
            },
            headers={
                "accept": "application/json",
                "content-type": "application/json",
            },
        )
        api_key = _get_json_or_raise(response, "logging in").get("apiKey")
    except Exception as error:
        # `from None`, because a traceback prints a chained error in full, and
        # `requests` reports a corrupt answer by quoting part of it.
        raise RuntimeError(describe_error(error, "log in to Pluggy")) from None

    if not isinstance(api_key, str):
        raise RuntimeError(
            "Pluggy accepted the login, but its answer held no API key under "
            "'apiKey'. The answer is left out because this log is public."
        )

    return api_key


def get_lookback_days() -> int:
    """
    How many days back to ask for, default `DEFAULT_LOOKBACK_DAYS`.

    Override with the LOOKBACK_DAYS environment variable to backfill a gap. A
    wide window spends no Open Finance allowance and can be repeated, because
    this only reads what Pluggy has already stored. What makes any window risky
    is a reconnected bank, which voids YNAB's duplicate protection:
    ACCOUNT_<n>_IMPORT_SINCE bounds that, see `sync_account` in main.py.
    """
    # Read as a string and check for emptiness before casting. A GitHub Actions
    # workflow with an optional input sets the variable to "" on a scheduled run
    # rather than leaving it unset, and casting "" straight to int would crash
    # the daily sync every morning.
    raw_lookback_days = str(config("LOOKBACK_DAYS", default="")).strip()
    if not raw_lookback_days:
        return DEFAULT_LOOKBACK_DAYS
    return int(raw_lookback_days)


def get_staleness_reference_time() -> datetime:
    """
    The moment connection staleness is measured up to.

    For a scheduled run this is the time the cron asked for, not the time the
    run actually started. GitHub starts scheduled runs late -- usually by 7-35
    minutes, occasionally by over three hours -- and measuring up to the actual start
    would count that CI jitter against the banks, eating the margin that keeps
    a healthy connection from tripping `MAX_CONNECTION_STALENESS_DAYS`.

    The workflow passes the cron expression that fired the run in the
    SCHEDULED_CRON environment variable (`github.event.schedule`), so the
    schedule has a single home in the workflow file. A manual dispatch leaves
    it empty, and a re-run of a scheduled run keeps it but carries a
    GITHUB_RUN_ATTEMPT above 1. Neither is late for anything -- a re-run is
    someone checking the connection right now -- so both measure up to now.
    """
    now = datetime.now(timezone.utc)

    # Empty rather than unset on a manual dispatch, as with LOOKBACK_DAYS.
    scheduled_cron = str(config("SCHEDULED_CRON", default="")).strip()
    if not scheduled_cron:
        return now

    # Set by GitHub on every run; absent when run anywhere else.
    run_attempt = int(config("GITHUB_RUN_ATTEMPT", default="1"))
    if run_attempt > 1:
        return now

    scheduled_time = _find_latest_daily_cron_fire_time(scheduled_cron, now)
    if scheduled_time is None:
        # Measuring up to now is the stricter, pre-existing behaviour, so an
        # unrecognised schedule can never disarm the check -- and it keeps the
        # transactions flowing, which refusing to run would not.
        print(
            f"⚠️  The workflow's schedule '{scheduled_cron}' is not the daily "
            "'<minute> <hour> * * *' shape the staleness check understands, so "
            "staleness is measured up to now and GitHub's start delay counts "
            "against the banks. Teach _find_latest_daily_cron_fire_time the "
            "new shape."
        )
        return now

    return scheduled_time


def get_transactions(account_id: str, api_key: str) -> list[Transaction]:
    today = date.today()
    lookback_start_date = today - timedelta(days=get_lookback_days())

    response = requests.get(
        url=f"{PLUGGY_URL}transactions",
        params={
            "accountId": account_id,
            "from": lookback_start_date.strftime("%Y-%m-%d"),
            "to": today.strftime("%Y-%m-%d"),
            "page": 1,
            "pageSize": TRANSACTION_PAGE_SIZE,
        },
        headers={
            "accept": "application/json",
            "X-API-KEY": api_key,
        },
    )
    data = _get_json_or_raise(
        response, f"fetching transactions for account '{account_id}'"
    )

    # Silently dropping the overflow is precisely the kind of quiet
    # under-reporting this sync exists to stop doing, so refuse the run instead.
    # This matters most during a wide-window backfill, where a single window can
    # hold far more than one page.
    total_pages = data.get("totalPages", 1)
    if total_pages > 1:
        raise RuntimeError(
            f"Pluggy has {total_pages} pages of transactions in this window, but "
            f"this sync only reads the first {TRANSACTION_PAGE_SIZE}. Some "
            "transactions would be missed, so the run is being failed instead of "
            "silently under-reporting. To read them all, teach "
            "get_transactions to fetch every page; that spends no Open Finance "
            "allowance. A smaller LOOKBACK_DAYS lets the run pass, but leaves "
            "out everything older than it."
        )

    return normalize_transactions(data["results"])


def get_account_balance(account_id: str, api_key: str) -> int:
    """
    The account's balance in milliunits, as of the connection's last sync.

    This is the balance Pluggy already stored, not the real-time one at
    `accounts/{id}/balance`, which counts against an Open Finance limit.
    """
    account = _fetch_account(account_id, api_key)
    try:
        return convert_to_milliunits(account["balance"])
    except Exception as error:
        # The usual error text would quote the balance to a public log.
        raise RuntimeError(
            "Could not read the account's balance from Pluggy "
            f"({type(error).__name__}). It is left out because this log is public."
        ) from None


def check_connection_health(
    account_id: str,
    api_key: str,
    staleness_reference_time: datetime,
) -> ConnectionHealth:
    """
    Inspects the Pluggy connection behind an account.

    Asking Pluggy for transactions succeeds even when the underlying bank
    connection has died -- it just returns an empty list, which is
    indistinguishable from a quiet week. This looks at the connection itself so
    that a dead connection can be reported as the failure it is.

    `staleness_reference_time` is what staleness is measured up to; get it from
    `get_staleness_reference_time`.
    """
    account = _fetch_account(account_id, api_key)
    item = _fetch_item(account["itemId"], api_key)

    # Consent expiry is an absolute deadline, so it is judged against the real
    # clock, unlike staleness.
    now = datetime.now(timezone.utc)
    last_updated_at = _parse_optional_timestamp(item.get("lastUpdatedAt"))
    consent_expires_at = _parse_optional_timestamp(item.get("consentExpiresAt"))

    problems = []
    problems.extend(_find_reported_error_problems(item))
    problems.extend(
        _find_staleness_problems(last_updated_at, item, staleness_reference_time)
    )
    problems.extend(_find_consent_problems(consent_expires_at, now))

    return ConnectionHealth(
        status=item.get("status", "UNKNOWN"),
        execution_status=item.get("executionStatus", "UNKNOWN"),
        last_updated_at=last_updated_at,
        consent_expires_at=consent_expires_at,
        problems=problems,
    )


def normalize_transactions(pluggy_transactions) -> list[Transaction]:
    normalized_transactions = []

    for position, transaction in enumerate(pluggy_transactions, start=1):
        try:
            normalized_transactions.append(normalize_transaction(transaction))
        except Exception as error:
            # The usual error text quotes the offending value: a date, an
            # amount, a field of the transaction. This repository's Action log
            # is public, so name only where it failed and what kind of error.
            raise RuntimeError(
                f"Could not read transaction {position} of "
                f"{len(pluggy_transactions)} from Pluggy "
                f"({type(error).__name__}). Its contents are left out because "
                "this log is public."
            ) from None

    return normalized_transactions


def convert_to_milliunits(amount: float) -> int:
    # Pluggy's amount arrives as a float, and most cent values have no exact
    # float: 2.01 * 1000 is 2009.9999999999998. Going through the number's
    # printed form keeps the arithmetic exact.
    return round(Decimal(str(amount)) * MILLIUNITS_PER_CURRENCY_UNIT)


def _find_bank_date(raw_timestamp: str) -> date:
    """
    The day a transaction happened on in São Paulo, which from 21:00 on is not
    the day its UTC time falls on.
    """
    moment = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
    if moment.time() == time.min:
        # Midnight UTC is how Pluggy sends a day with no time. It is the day
        # itself, so converting it would move it to the day before.
        return moment.date()
    return moment.astimezone(BANK_TIME_ZONE).date()


def normalize_transaction(transaction: dict) -> Transaction:
    description = transaction["description"].strip()
    description_parts = description.split("|")
    payee = None
    if len(description_parts) >= 2:
        # The majority of transaction descriptions are like this:
        # Transferência enviada|JUAN CARLOS
        payee = description_parts[1]
    else:
        # Other times (maybe with autopay?) we get descriptions like this:
        # VIVO (MÓVEL + COMBOS)
        payee = description

    return Transaction(
        external_id=transaction["id"],
        amount=convert_to_milliunits(transaction["amount"]),
        description=transaction["description"].strip(),
        date=_find_bank_date(transaction["date"]),
        kind=transaction["type"],
        payee=payee,
    )


def _find_staleness_problems(
    last_updated_at: datetime | None,
    item: dict,
    staleness_reference_time: datetime,
) -> list[ConnectionProblem]:
    if last_updated_at is None:
        return [
            ConnectionProblem(
                severity=ProblemSeverity.BROKEN,
                description=(
                    "The bank connection has never completed a sync, so no "
                    "transactions will ever arrive."
                ),
            )
        ]

    staleness = staleness_reference_time - last_updated_at
    if staleness <= timedelta(days=MAX_CONNECTION_STALENESS_DAYS):
        return []

    # State the staleness the check actually tripped on, not whole days:
    # `timedelta.days` truncates, so a 2.2-day staleness used to print "2 days
    # ago" beside a 2-day limit and read as a miscalibrated alarm. Days are for
    # reading at a glance; hours, set against the limit in the same unit, show
    # it was exceeded down to a few minutes past it.
    staleness_days = staleness / timedelta(days=1)
    staleness_hours = staleness / timedelta(hours=1)
    staleness_limit_hours = round(
        timedelta(days=MAX_CONNECTION_STALENESS_DAYS) / timedelta(hours=1)
    )
    return [
        ConnectionProblem(
            severity=ProblemSeverity.BROKEN,
            description=(
                f"The bank connection last refreshed {staleness_days:.1f} days "
                f"ago ({staleness_hours:.1f} hours, past the "
                f"{staleness_limit_hours}-hour limit) at "
                f"'{last_updated_at.isoformat()}', so new transactions are "
                f"not reaching Pluggy. It reports status '{item.get('status')}' "
                f"and execution status '{item.get('executionStatus')}', which is "
                "not a contradiction: those fields describe the last execution, "
                "not whether data is current."
            ),
        )
    ]


def _find_reported_error_problems(item: dict) -> list[ConnectionProblem]:
    """
    Surfaces an error Pluggy is already reporting about the connection.

    Deliberately keyed off the `error` field rather than off `status`. A healthy
    status proves nothing -- an item serving no data at all still reports
    `UPDATED` / `SUCCESS` -- but a populated error means Pluggy itself is saying
    something went wrong, which does not need interpreting.
    """
    reported_error = item.get("error")
    if not reported_error:
        return []

    return [
        ConnectionProblem(
            severity=ProblemSeverity.BROKEN,
            description=(
                f"Pluggy reports an error on this bank connection: "
                f"'{abbreviate_ids_in(str(reported_error))}'. Connection status is "
                f"'{item.get('status')}' and execution status is "
                f"'{item.get('executionStatus')}'."
            ),
        )
    ]


def _find_consent_problems(
    consent_expires_at: datetime | None,
    now: datetime,
) -> list[ConnectionProblem]:
    # Not "nothing to check". Every connection here is a MeuPluggy item, and the
    # Meu Pluggy authorization always expires, a year after it is granted. A
    # null therefore means the expiry has become unreadable, which would leave
    # this check silently disarmed -- so say so. The only null seen on these
    # items so far was on 2026-09-19, mid-outage, on items holding no accounts.
    if consent_expires_at is None:
        return [
            ConnectionProblem(
                severity=ProblemSeverity.WARNING,
                description=(
                    "Pluggy reports no consent expiry for this connection, so "
                    "nothing can warn before its Meu Pluggy authorization "
                    "lapses. A MeuPluggy connection's authorization always "
                    "expires, a year after it was granted, and the date is "
                    "normally on the connection as 'consentExpiresAt'. Check "
                    "the connection in the Pluggy dashboard, and see 'Two "
                    "consents, one visible' in this repo's CLAUDE.md."
                ),
            )
        ]

    time_until_expiry = consent_expires_at - now

    if time_until_expiry <= timedelta(0):
        return [
            ConnectionProblem(
                severity=ProblemSeverity.BROKEN,
                description=(
                    "The consent behind this connection -- its Meu Pluggy "
                    f"authorization -- expired at '{consent_expires_at.isoformat()}', "
                    "so Pluggy now returns no data for it. "
                    f"{CONSENT_RENEWAL_INSTRUCTIONS}"
                ),
            )
        ]

    if time_until_expiry <= timedelta(days=CONSENT_EXPIRY_WARNING_DAYS):
        return [
            ConnectionProblem(
                severity=ProblemSeverity.WARNING,
                description=(
                    "The consent behind this connection -- its Meu Pluggy "
                    f"authorization -- expires in {time_until_expiry.days} days "
                    f"(at '{consent_expires_at.isoformat()}'), and then the "
                    "sync goes silent. Renew it before then. "
                    f"{CONSENT_RENEWAL_INSTRUCTIONS}"
                ),
            )
        ]

    return []


def _fetch_account(account_id: str, api_key: str) -> dict:
    response = requests.get(
        url=f"{PLUGGY_URL}accounts/{account_id}",
        headers={
            "accept": "application/json",
            "X-API-KEY": api_key,
        },
    )

    # Worth calling out specifically, because asking for TRANSACTIONS belonging
    # to an account ID Pluggy cannot resolve returns an empty list and HTTP 200,
    # which is how this failure stayed invisible for months. A 404 does not say
    # why the ID stopped resolving: the connection may be gone, or Pluggy may be
    # at fault, as in September 2026, when the same IDs worked again once Pluggy
    # fixed its bug.
    if response.status_code == requests.codes.not_found:
        raise RuntimeError(
            "Pluggy cannot find the account with the configured ID (HTTP 404). "
            "This has two known causes: a fault at Pluggy, or a bank connection "
            "that was deleted or recreated. Rule out a fault at Pluggy BEFORE "
            "reconnecting the bank: after one, the same ID works again once "
            "Pluggy fixes it, while reconnecting mints brand new account IDs "
            "and voids import_id duplicate protection (see CLAUDE.md). If "
            "nobody deleted or reconnected the bank, ask Pluggy support first. "
            "If the connection really is gone, reconnect the bank at "
            "https://dashboard.pluggy.ai AND THEN follow the numbered steps "
            "under 'Duplicates, and when protection disappears' in CLAUDE.md: "
            "they set ACCOUNT_<n>_IMPORT_SINCE before the new "
            "ACCOUNT_<n>_PLUGGY_ID. Reconnecting on its own will NOT fix this, "
            "and a new ID without those steps duplicates or loses "
            "transactions. If it was already reconnected, start at step 2."
        )

    return _get_json_or_raise(response, f"fetching account '{account_id}'")


def _fetch_item(item_id: str, api_key: str) -> dict:
    # These errors end up in a world-readable Action log. Unlike the configured
    # account ids, an item id is not a repository secret, so GitHub would not
    # mask it.
    description = f"fetching bank connection '{abbreviate(item_id)}'"
    try:
        response = requests.get(
            url=f"{PLUGGY_URL}items/{item_id}",
            headers={
                "accept": "application/json",
                "X-API-KEY": api_key,
            },
        )
        return _get_json_or_raise(response, description)
    except requests.RequestException as request_error:
        # `from None`, because the original can quote the answer or the URL, id
        # included, and a traceback prints a chained error in full.
        raise RuntimeError(
            f"Got no readable answer from Pluggy when {description} "
            f"({type(request_error).__name__})."
        ) from None


def _find_latest_daily_cron_fire_time(
    scheduled_cron: str,
    now: datetime,
) -> datetime | None:
    """
    The most recent time at or before `now` that a daily cron would have fired,
    or None when `scheduled_cron` is not a daily cron.

    Only the daily `<minute> <hour> * * *` shape is understood, because that is
    the only shape this workflow uses; anything else is not guessed at, since a
    wrong guess would silently skew the staleness check. Times are UTC, which
    is GitHub's cron default; the workflow sets no `timezone:` on its schedule,
    and adding one would need handling here.
    """
    cron_fields = scheduled_cron.split()
    is_daily_cron = (
        len(cron_fields) == 5
        and cron_fields[0].isdigit()
        and cron_fields[1].isdigit()
        and cron_fields[2:] == ["*", "*", "*"]
    )
    if not is_daily_cron:
        return None

    minute = int(cron_fields[0])
    hour = int(cron_fields[1])
    if minute > 59 or hour > 23:
        return None

    fire_time_today = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if fire_time_today <= now:
        return fire_time_today
    # Still before today's fire time, so this run belongs to yesterday's -- a
    # run GitHub delayed past midnight.
    return fire_time_today - timedelta(days=1)


def _parse_optional_timestamp(raw_timestamp: str | None) -> datetime | None:
    if raw_timestamp is None:
        return None
    return datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))


def _get_json_or_raise(response: requests.Response, description: str) -> dict:
    if response.ok:
        return response.json()

    raise RuntimeError(
        f"Pluggy returned HTTP {response.status_code} when {description}. "
        f"{describe_without_quoting(response)}"
    )


def describe_without_quoting(response: requests.Response) -> str:
    """
    What to print of a failed answer, which can quote the data it failed on:
    only Pluggy's reference for the failure, which its support traces it by.
    """
    try:
        error_id = str(response.json()["errorId"])
    except (ValueError, KeyError, TypeError):
        error_id = ""

    if PLUGGY_ID_PATTERN.fullmatch(error_id):
        reference = f"Its error reference is '{error_id}'"
    else:
        reference = "It gave no error reference"
    return f"{reference}. Its full answer is left out because this log is public."
