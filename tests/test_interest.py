"""
Entering the interest Nubank's feed leaves out: one entry per closed month, from
the first month configured, and nothing at all when the difference from the bank
cannot be interest. Judged through the whole sync, by what is sent to YNAB, the
exit code and the log. The log is public, so no amount may appear in it.
"""

from datetime import datetime, timezone

import main
import my_pluggy
import pytest
import requests
from freezegun import freeze_time

from tests.fakes import (
    FAKE_YNAB_ACCOUNT_ID,
    FAKE_YNAB_BUDGET_ID,
    YNAB_CREATE_TRANSACTION_URL,
    FakePluggy,
    ago,
    format_pluggy_timestamp,
    from_now,
)

ACCOUNT_ID = "fake-account-checking"
YNAB_ACCOUNT_URL = (
    f"https://api.youneedabudget.com/v1/budgets/{FAKE_YNAB_BUDGET_ID}"
    f"/accounts/{FAKE_YNAB_ACCOUNT_ID}"
)

# The scheduled run of 2 January, holding what the bank said on the evening of
# the 1st: the first run whose balance is from after December closed.
JANUARY_2 = datetime(2027, 1, 2, 6, 5, tzinfo=timezone.utc)

# Made-up round numbers. In the fakes, as in the APIs, Pluggy speaks in reais
# and YNAB in milliunits.
BANK_BALANCE = 1000.0
YNAB_BALANCE_BEFORE_INTEREST = 990_000


@pytest.fixture(autouse=True)
def configuration(monkeypatch):
    monkeypatch.setenv("PLUGGY_CLIENT_ID", "fake-client-id")
    monkeypatch.setenv("PLUGGY_CLIENT_SECRET", "fake-client-secret")
    monkeypatch.setenv("ACCOUNT_0_NAME", "Fake Checking")
    monkeypatch.setenv("ACCOUNT_0_PLUGGY_ID", ACCOUNT_ID)
    monkeypatch.setenv("ACCOUNT_0_YNAB_BUDGET_ID", FAKE_YNAB_BUDGET_ID)
    monkeypatch.setenv("ACCOUNT_0_YNAB_ID", FAKE_YNAB_ACCOUNT_ID)
    monkeypatch.setenv("ACCOUNT_0_INTEREST_SINCE", "2026-12")


@pytest.fixture
def ynab_create(requests_mock):
    return requests_mock.post(YNAB_CREATE_TRANSACTION_URL, status_code=201, json={})


def build_ynab_transaction(
    amount: int,
    date: str = "2026-12-20",
    import_id: str | None = None,
    cleared: str = "cleared",
) -> dict:
    return {
        "import_id": import_id,
        "amount": amount,
        "date": date,
        "cleared": cleared,
    }


def run_sync(
    requests_mock,
    capsys,
    now: datetime = JANUARY_2,
    bank_balance=BANK_BALANCE,
    ynab_balance: int = YNAB_BALANCE_BEFORE_INTEREST,
    ynab_transactions: tuple = (),
    connection_error: dict | None = None,
) -> tuple[int, str]:
    """Runs the whole sync, returning its exit code and everything it printed."""
    last_updated_at = ago(now, hours=5)
    FakePluggy(requests_mock).add_account(
        ACCOUNT_ID,
        last_updated_at=last_updated_at,
        consent_expires_at=from_now(now, days=100),
        error=connection_error,
    )
    requests_mock.get(
        f"{my_pluggy.PLUGGY_URL}accounts/{ACCOUNT_ID}",
        json={
            "id": ACCOUNT_ID,
            "itemId": f"fake-item-for-{ACCOUNT_ID}",
            "balance": bank_balance,
            "updatedAt": format_pluggy_timestamp(last_updated_at),
        },
    )
    requests_mock.get(
        YNAB_ACCOUNT_URL,
        json={"data": {"account": {"cleared_balance": ynab_balance}}},
    )
    requests_mock.get(
        f"{YNAB_ACCOUNT_URL}/transactions",
        json={"data": {"transactions": list(ynab_transactions)}},
    )

    exit_code = 0
    with freeze_time(now):
        try:
            main.main()
        except SystemExit as exit_request:
            exit_code = exit_request.code
    captured = capsys.readouterr()
    return exit_code, captured.out + captured.err


def test_a_closed_month_is_entered_once_as_the_difference(
    requests_mock, capsys, ynab_create
):
    exit_code, output = run_sync(requests_mock, capsys)

    assert exit_code == 0
    assert "Interest: 2026-12 entered" in output
    assert ynab_create.call_count == 1
    sent = ynab_create.last_request.json()["transaction"]
    assert sent["amount"] == 10_000
    assert sent["date"] == "2026-12-31"
    assert sent["import_id"] == "rendimento:2026-12"
    assert sent["payee_name"] == "Nubank rendimento"
    assert sent["account_id"] == FAKE_YNAB_ACCOUNT_ID


def test_a_month_already_entered_is_left_alone(requests_mock, capsys, ynab_create):
    # The balances are made to disagree badly, to show they are not compared.
    exit_code, output = run_sync(
        requests_mock,
        capsys,
        ynab_balance=2_000_000,
        ynab_transactions=(
            build_ynab_transaction(-5_000),
            build_ynab_transaction(9_000, import_id="rendimento:2026-12"),
        ),
    )

    assert exit_code == 0
    assert "2026-12 is already entered" in output
    assert ynab_create.call_count == 0


@pytest.mark.parametrize(
    ("ynab_balance", "expected_reason"),
    [
        (1_000_010, "the bank holds LESS than"),
        (2_000_000, "the bank holds LESS than"),
        # One centavo past 2% of a balance that never changed.
        (980_390, "too much to be one month's interest"),
        (500_000, "too much to be one month's interest"),
    ],
)
def test_a_difference_that_cannot_be_interest_fails_and_enters_nothing(
    requests_mock, capsys, ynab_create, ynab_balance, expected_reason
):
    exit_code, output = run_sync(requests_mock, capsys, ynab_balance=ynab_balance)

    assert exit_code == 1
    assert expected_reason in output
    assert ynab_create.call_count == 0


def test_the_largest_plausible_difference_is_entered(
    requests_mock, capsys, ynab_create
):
    exit_code, _ = run_sync(requests_mock, capsys, ynab_balance=980_400)

    assert exit_code == 0
    assert ynab_create.call_count == 1


@pytest.mark.parametrize(
    ("ynab_transactions", "is_entered"),
    [
        # 40 of interest on the 1000 left is only plausible because 5000 was
        # held until a payment late in the month...
        ([build_ynab_transaction(-4_040_000, date="2026-12-28")], True),
        # ...or for some of it, whatever order YNAB lists the changes in.
        (
            [
                build_ynab_transaction(-4_040_000, date="2026-12-28"),
                build_ynab_transaction(4_040_000, date="2026-12-03"),
            ],
            True,
        ),
        # Money the bank never confirmed earned nothing.
        ([build_ynab_transaction(-4_040_000, cleared="uncleared")], False),
        ([build_ynab_transaction(-500_000)], False),
        # A bank statement's reconciled lines moved real money too.
        ([build_ynab_transaction(-4_040_000, cleared="reconciled")], True),
        # Money that came and went within a day earned nothing, whichever of the
        # two YNAB lists first.
        (
            [build_ynab_transaction(4_000_000), build_ynab_transaction(-4_000_000)],
            False,
        ),
        (
            [build_ynab_transaction(-4_000_000), build_ynab_transaction(4_000_000)],
            False,
        ),
        # Nor did a deposit made after December closed, spent or not.
        (
            [
                build_ynab_transaction(4_000_000, date="2027-01-01"),
                build_ynab_transaction(-4_000_000, date="2027-01-02"),
            ],
            False,
        ),
        # Money held on the month's last night did, though it left on the 1st.
        ([build_ynab_transaction(-4_040_000, date="2027-01-01")], True),
        (
            [
                build_ynab_transaction(4_040_000, date="2026-12-31"),
                build_ynab_transaction(-4_040_000, date="2027-01-01"),
            ],
            True,
        ),
    ],
)
def test_interest_is_judged_by_the_highest_balance_held(
    requests_mock, capsys, ynab_create, ynab_transactions, is_entered
):
    exit_code, _ = run_sync(
        requests_mock,
        capsys,
        ynab_balance=960_000,
        ynab_transactions=ynab_transactions,
    )

    assert exit_code == (0 if is_entered else 1)
    assert (ynab_create.call_count == 1) == is_entered


def test_a_deposit_after_the_month_closed_does_not_excuse_a_refused_difference(
    requests_mock, capsys, ynab_create
):
    # 150 is missing from YNAB, on 1000 held all December. The 9000 that arrives
    # and stays in January must not make that look like December's interest.
    exit_code, _ = run_sync(
        requests_mock,
        capsys,
        now=datetime(2027, 1, 4, 6, 5, tzinfo=timezone.utc),
        bank_balance=10_150.0,
        ynab_balance=10_000_000,
        ynab_transactions=[build_ynab_transaction(9_000_000, date="2027-01-03")],
    )

    assert exit_code == 1
    assert ynab_create.call_count == 0


def test_an_empty_or_overdrawn_account_never_passes_for_interest(
    requests_mock, capsys, ynab_create
):
    exit_code, _ = run_sync(
        requests_mock, capsys, bank_balance=-10.0, ynab_balance=-10_010
    )

    assert exit_code == 1
    assert ynab_create.call_count == 0


def test_nothing_is_entered_when_ynab_already_matches(
    requests_mock, capsys, ynab_create
):
    exit_code, output = run_sync(requests_mock, capsys, ynab_balance=1_000_000)

    assert exit_code == 0
    assert "YNAB already matches the bank" in output
    assert ynab_create.call_count == 0


def test_no_month_before_the_first_one_configured_is_entered(
    requests_mock, capsys, ynab_create
):
    # February to November 2026 were entered by hand. A run in early December
    # must not add November again.
    exit_code, output = run_sync(
        requests_mock, capsys, now=datetime(2026, 12, 2, 6, 5, tzinfo=timezone.utc)
    )

    assert exit_code == 0
    assert "2026-11 is before the first month to enter" in output
    assert ynab_create.call_count == 0


@pytest.mark.parametrize(
    ("now", "is_entered"),
    [
        # Mid-month, and the run of the 1st, whose bank data is from the 31st.
        (datetime(2026, 12, 22, 6, 5, tzinfo=timezone.utc), False),
        (datetime(2027, 1, 1, 6, 5, tzinfo=timezone.utc), False),
        # The 1st in UTC, still the 31st in São Paulo.
        (datetime(2027, 1, 1, 7, 59, tzinfo=timezone.utc), False),
        (datetime(2027, 1, 1, 8, 1, tzinfo=timezone.utc), True),
        (datetime(2027, 1, 6, 6, 5, tzinfo=timezone.utc), True),
        (datetime(2027, 1, 7, 6, 5, tzinfo=timezone.utc), False),
    ],
)
def test_a_month_is_entered_only_in_the_first_days_after_it_closed(
    requests_mock, capsys, ynab_create, now, is_entered
):
    exit_code, _ = run_sync(requests_mock, capsys, now=now)

    assert exit_code == 0
    assert (ynab_create.call_count == 1) == is_entered


def test_an_account_without_the_setting_is_not_touched(
    requests_mock, capsys, ynab_create, monkeypatch
):
    # Itaú's feed carries its own interest.
    monkeypatch.delenv("ACCOUNT_0_INTEREST_SINCE")

    exit_code, output = run_sync(requests_mock, capsys)

    assert exit_code == 0
    assert "Interest" not in output
    assert ynab_create.call_count == 0


def test_a_broken_connection_enters_no_interest(requests_mock, capsys, ynab_create):
    exit_code, output = run_sync(
        requests_mock, capsys, connection_error={"code": "FAKE_ERROR_CODE"}
    )

    assert exit_code == 1
    assert "not checked, because the connection is broken" in output
    assert ynab_create.call_count == 0


def test_a_malformed_first_month_stops_the_run(
    requests_mock, capsys, ynab_create, monkeypatch
):
    monkeypatch.setenv("ACCOUNT_0_INTEREST_SINCE", "December")

    exit_code, output = run_sync(requests_mock, capsys)

    assert exit_code == 1
    assert "ACCOUNT_0_INTEREST_SINCE must be a month written YYYY-MM" in output


# Distinctive digits, so that any amount reaching the log is recognisable:
# a bank balance of 7654.32, and differences of 43.21, -43.21 and 3333.33.
@pytest.mark.parametrize("ynab_balance", [7_611_110, 7_697_530, 4_320_990])
@pytest.mark.parametrize("create_status", [201, 400, 409])
def test_no_amount_is_ever_printed(
    requests_mock, capsys, ynab_balance, create_status
):
    requests_mock.post(
        YNAB_CREATE_TRANSACTION_URL,
        status_code=create_status,
        json={"error": {"id": "400", "name": "bad_request", "detail": "43210"}},
    )

    _, output = run_sync(
        requests_mock, capsys, bank_balance=7654.32, ynab_balance=ynab_balance
    )

    assert "Interest" in output
    for digits in ["7654", "7611", "7697", "4320", "4321", "3333", "43.21"]:
        assert digits not in output


@pytest.mark.parametrize("bank_balance", ["7654.32 FAKE", None, {"amount": 7654.32}])
def test_an_unreadable_balance_fails_without_being_quoted(
    requests_mock, capsys, ynab_create, bank_balance
):
    exit_code, output = run_sync(requests_mock, capsys, bank_balance=bank_balance)

    assert exit_code == 1
    assert "Could not read the account's balance" in output
    assert "7654" not in output
    assert ynab_create.call_count == 0


@pytest.mark.parametrize("failing_read", ["health check", "balance", "transactions"])
def test_a_pluggy_error_answer_is_not_quoted(
    requests_mock, capsys, ynab_create, monkeypatch, failing_read
):
    error_reference = "00000000-0000-4000-8000-000000000001"
    refusal = {
        "status_code": 500,
        "json": {"errorId": error_reference, "account": {"balance": 7654.32}},
    }
    register_get = requests_mock.get

    def register_with_a_failure(url, **answer):
        if failing_read == "transactions" and "transactions?accountId" in url:
            return register_get(url, **refusal)
        if failing_read != "transactions" and url.endswith(f"accounts/{ACCOUNT_ID}"):
            is_first_read_fine = failing_read == "balance"
            answers = [answer] * is_first_read_fine + [refusal]
            return register_get(url, answers)
        return register_get(url, **answer)

    monkeypatch.setattr(requests_mock, "get", register_with_a_failure)

    exit_code, output = run_sync(requests_mock, capsys)

    assert exit_code == 1
    assert "Pluggy returned HTTP 500" in output
    assert error_reference in output
    assert "7654" not in output
    assert ynab_create.call_count == 0


@pytest.mark.parametrize(
    "failing_url", [YNAB_ACCOUNT_URL, f"{YNAB_ACCOUNT_URL}/transactions"]
)
def test_a_ynab_error_answer_is_not_quoted(
    requests_mock, capsys, ynab_create, monkeypatch, failing_url
):
    register_get = requests_mock.get

    def register_with_a_failure(url, **answer):
        if url == failing_url:
            answer = {"status_code": 500, "json": {"error": {"detail": "7654.32"}}}
        return register_get(url, **answer)

    monkeypatch.setattr(requests_mock, "get", register_with_a_failure)

    exit_code, output = run_sync(requests_mock, capsys)

    assert exit_code == 1
    assert "YNAB returned HTTP 500" in output
    assert "7654" not in output
    assert ynab_create.call_count == 0


def test_the_whole_month_is_read_from_ynab(requests_mock, capsys, ynab_create):
    # The highest balance is worked out backwards, so a missing day skews it.
    run_sync(requests_mock, capsys)

    [listing] = [
        request
        for request in requests_mock.request_history
        if request.url.startswith(f"{YNAB_ACCOUNT_URL}/transactions")
    ]
    assert listing.qs["since_date"] == ["2026-12-01"]


def test_an_unexpected_error_is_named_but_not_quoted(
    requests_mock, capsys, ynab_create, monkeypatch
):
    def fail(**_):
        raise requests.ConnectionError("balance 7654.32")

    monkeypatch.setattr(main, "enter_interest", fail)

    exit_code, output = run_sync(requests_mock, capsys)

    assert exit_code == 1
    assert "Could not enter the month's interest (ConnectionError)" in output
    assert "7654" not in output
