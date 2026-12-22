"""
Moving transactions: the guards against silently under-reporting what Pluggy
holds, and against duplicating what YNAB already has.
"""

from datetime import date, datetime, timezone

import pytest
from freezegun import freeze_time
from my_pluggy import DEFAULT_LOOKBACK_DAYS, get_transactions, normalize_transactions
from schemas import Transaction, TransactionKind
from ynab import send_transactions_to_ynab

from tests.fakes import (
    FAKE_PLUGGY_API_KEY,
    FAKE_YNAB_ACCOUNT_ID,
    FAKE_YNAB_BUDGET_ID,
    YNAB_CREATE_TRANSACTION_URL,
    FakePluggy,
    ago,
    build_pluggy_transaction,
)

NOW = datetime(2026, 3, 10, 6, 15, tzinfo=timezone.utc)
ACCOUNT_ID = "fake-account-checking"


def build_transaction(
    external_id: str, kind: TransactionKind, amount: int
) -> Transaction:
    return Transaction(
        external_id=external_id,
        amount=amount,
        description="Fake description",
        date=date(2026, 3, 9),
        kind=kind,
        payee="FAKE PAYEE",
    )


def test_more_transactions_than_one_page_fails_rather_than_dropping_some(requests_mock):
    pluggy = FakePluggy(requests_mock)
    pluggy.add_account(ACCOUNT_ID, last_updated_at=ago(NOW, hours=10), total_pages=2)

    with freeze_time(NOW), pytest.raises(RuntimeError, match="2 pages of transactions"):
        get_transactions(account_id=ACCOUNT_ID, api_key=FAKE_PLUGGY_API_KEY)


def test_blank_lookback_falls_back_to_the_default_window(requests_mock, monkeypatch):
    # GitHub sets an unset optional workflow input to "" on scheduled runs, and
    # casting that straight to int would crash the daily sync.
    monkeypatch.setenv("LOOKBACK_DAYS", "")
    pluggy = FakePluggy(requests_mock)
    pluggy.add_account(
        ACCOUNT_ID,
        last_updated_at=ago(NOW, hours=10),
        transactions=[
            build_pluggy_transaction(
                transaction_id="fake-transaction-1",
                amount=-12.5,
                transaction_type="DEBIT",
                description="Fake purchase|FAKE MERCHANT",
                date=ago(NOW, days=1),
            )
        ],
    )

    with freeze_time(NOW):
        transactions = get_transactions(
            account_id=ACCOUNT_ID, api_key=FAKE_PLUGGY_API_KEY
        )

    transactions_request = requests_mock.last_request
    expected_start = ago(NOW, days=DEFAULT_LOOKBACK_DAYS).strftime("%Y-%m-%d")
    assert transactions_request.qs["from"] == [expected_start]
    assert [transaction.payee for transaction in transactions] == ["FAKE MERCHANT"]


def test_every_transaction_carries_its_pluggy_id_as_the_import_id(requests_mock):
    # YNAB de-duplicates on import_id. Without it, re-sending the daily window
    # would duplicate every transaction every day.
    create_mock = requests_mock.post(
        YNAB_CREATE_TRANSACTION_URL, status_code=201, json={}
    )
    transactions = [
        build_transaction("fake-transaction-debit", TransactionKind.DEBIT, 12500),
        build_transaction("fake-transaction-credit", TransactionKind.CREDIT, 100000),
    ]

    result = send_transactions_to_ynab(
        transactions=transactions,
        budget_id=FAKE_YNAB_BUDGET_ID,
        account_id=FAKE_YNAB_ACCOUNT_ID,
    )

    sent = [request.json()["transaction"] for request in create_mock.request_history]
    assert [transaction["import_id"] for transaction in sent] == [
        "fake-transaction-debit",
        "fake-transaction-credit",
    ]
    assert [transaction["amount"] for transaction in sent] == [-12500, 100000]
    assert result.created_count == 2
    assert result.already_imported_count == 0


@pytest.mark.parametrize(
    "pluggy_amount, expected_milliunits",
    [
        # Each of these lost a milliunit when the float product was truncated.
        (2.01, 2010),
        (-2.01, -2010),
        (16.06, 16060),
        (-1024.07, -1024070),
        # Pluggy sends a whole amount as a JSON integer.
        (100, 100000),
        (0, 0),
    ],
)
def test_pluggy_amounts_convert_to_exact_milliunits(pluggy_amount, expected_milliunits):
    [transaction] = normalize_transactions(
        [
            build_pluggy_transaction(
                transaction_id="fake-transaction-1",
                amount=pluggy_amount,
                transaction_type="DEBIT",
                description="Fake purchase|FAKE MERCHANT",
                date=ago(NOW, days=1),
            )
        ]
    )

    assert transaction.amount == expected_milliunits


@pytest.mark.parametrize(
    "pluggy_time, expected_date",
    [
        # 21:30 in São Paulo is already the next day in UTC.
        (datetime(2026, 3, 10, 0, 30, tzinfo=timezone.utc), date(2026, 3, 9)),
        # The same on a month's last day, and on a year's.
        (datetime(2026, 12, 1, 0, 30, tzinfo=timezone.utc), date(2026, 11, 30)),
        (datetime(2027, 1, 1, 0, 30, tzinfo=timezone.utc), date(2026, 12, 31)),
        # The last second of the 9th in São Paulo, and the first of the 10th.
        (datetime(2026, 3, 10, 2, 59, 59, tzinfo=timezone.utc), date(2026, 3, 9)),
        (datetime(2026, 3, 10, 3, 0, tzinfo=timezone.utc), date(2026, 3, 10)),
        # Midday is the same day on both clocks.
        (datetime(2026, 3, 9, 15, 0, tzinfo=timezone.utc), date(2026, 3, 9)),
        # No time of day: Pluggy sends midnight UTC, and the day is as stated.
        (datetime(2026, 3, 10, tzinfo=timezone.utc), date(2026, 3, 10)),
        (datetime(2026, 12, 1, tzinfo=timezone.utc), date(2026, 12, 1)),
    ],
)
def test_a_transaction_is_dated_by_its_day_in_sao_paulo(
    requests_mock, pluggy_time, expected_date
):
    create_mock = requests_mock.post(
        YNAB_CREATE_TRANSACTION_URL, status_code=201, json={}
    )

    send_transactions_to_ynab(
        transactions=normalize_transactions(
            [
                build_pluggy_transaction(
                    transaction_id="fake-transaction-1",
                    amount=-12.5,
                    transaction_type="DEBIT",
                    description="Fake purchase|FAKE MERCHANT",
                    date=pluggy_time,
                )
            ]
        ),
        budget_id=FAKE_YNAB_BUDGET_ID,
        account_id=FAKE_YNAB_ACCOUNT_ID,
    )

    sent = create_mock.last_request.json()["transaction"]
    assert sent["date"] == expected_date.isoformat()
    # YNAB knows a repeat by this id alone, so the day must not find its way in.
    assert sent["import_id"] == "fake-transaction-1"


def test_a_corrected_amount_does_not_make_an_imported_transaction_look_new(
    requests_mock,
):
    # Transactions imported before amounts were rounded can sit in YNAB one
    # milliunit off. YNAB recognises a repeat by import_id alone, so the amount
    # must never find its way into it, or each of those would be duplicated.
    imported_before_rounding = {"fake-transaction-1": -2009}

    def answer_like_ynab(request, context):
        sent = request.json()["transaction"]
        is_repeat = sent["import_id"] in imported_before_rounding
        context.status_code = 409 if is_repeat else 201
        return {}

    create_mock = requests_mock.post(YNAB_CREATE_TRANSACTION_URL, json=answer_like_ynab)

    result = send_transactions_to_ynab(
        transactions=normalize_transactions(
            [
                build_pluggy_transaction(
                    transaction_id=transaction_id,
                    amount=-2.01,
                    transaction_type="DEBIT",
                    description="Fake purchase|FAKE MERCHANT",
                    date=ago(NOW, days=1),
                )
                for transaction_id in ["fake-transaction-1", "fake-transaction-2"]
            ]
        ),
        budget_id=FAKE_YNAB_BUDGET_ID,
        account_id=FAKE_YNAB_ACCOUNT_ID,
    )

    sent = [request.json()["transaction"] for request in create_mock.request_history]
    assert [transaction["amount"] for transaction in sent] == [-2010, -2010]
    assert result.already_imported_count == 1
    assert result.created_count == 1


def test_already_imported_transactions_are_counted_not_created(requests_mock):
    requests_mock.post(YNAB_CREATE_TRANSACTION_URL, status_code=409, json={})

    result = send_transactions_to_ynab(
        transactions=[
            build_transaction("fake-transaction-1", TransactionKind.DEBIT, 1000)
        ],
        budget_id=FAKE_YNAB_BUDGET_ID,
        account_id=FAKE_YNAB_ACCOUNT_ID,
    )

    assert result.created_count == 0
    assert result.already_imported_count == 1


def test_rejected_transaction_fails_loudly(requests_mock):
    requests_mock.post(YNAB_CREATE_TRANSACTION_URL, status_code=400, text="Bad request")

    with pytest.raises(RuntimeError, match="HTTP 400"):
        send_transactions_to_ynab(
            transactions=[
                build_transaction("fake-transaction-1", TransactionKind.DEBIT, 1000)
            ],
            budget_id=FAKE_YNAB_BUDGET_ID,
            account_id=FAKE_YNAB_ACCOUNT_ID,
        )


def test_rejected_transaction_keeps_the_transaction_out_of_the_error(requests_mock):
    # The error is printed to a public Action log. For a Pix transfer the payee
    # is a private person's name, and YNAB's answer can quote the transaction
    # back, so neither may appear in it.
    rejected = Transaction(
        external_id="fake-transaction-2",
        amount=-12345,
        description="Fake transfer sent|FAKE PRIVATE PERSON",
        date=date(2026, 3, 9),
        kind=TransactionKind.DEBIT,
        payee="FAKE PRIVATE PERSON",
    )
    response_body = (
        '{"error": {"id": "400", "name": "bad_request", "detail": '
        '"payee_name FAKE PRIVATE PERSON is invalid"}}'
    )
    requests_mock.post(
        YNAB_CREATE_TRANSACTION_URL,
        [{"status_code": 201, "json": {}}, {"status_code": 400, "text": response_body}],
    )

    with pytest.raises(RuntimeError) as raised:
        send_transactions_to_ynab(
            transactions=[
                build_transaction("fake-transaction-1", TransactionKind.DEBIT, 1000),
                rejected,
            ],
            budget_id=FAKE_YNAB_BUDGET_ID,
            account_id=FAKE_YNAB_ACCOUNT_ID,
        )

    message = str(raised.value)
    assert "HTTP 400" in message
    assert "YNAB error 400 'bad_request'" in message
    assert "transaction 2 of 2" in message
    for private_text in [
        "FAKE PRIVATE PERSON",
        "Fake transfer sent",
        response_body,
        "is invalid",
        "2026-03-09",
        "12345",
        "12.345",
    ]:
        assert private_text not in message


@pytest.mark.parametrize(
    "response_body",
    [
        "FAKE PRIVATE PERSON",
        '{"error": {"id": "400", "name": "FAKE PRIVATE PERSON"}}',
        '{"error": {"id": "FAKE PRIVATE PERSON", "name": "bad_request"}}',
        '{"unexpected": "FAKE PRIVATE PERSON"}',
    ],
)
def test_an_unexpected_ynab_answer_is_not_quoted(requests_mock, response_body):
    requests_mock.post(YNAB_CREATE_TRANSACTION_URL, status_code=400, text=response_body)

    with pytest.raises(RuntimeError, match="HTTP 400") as raised:
        send_transactions_to_ynab(
            transactions=[
                build_transaction("fake-transaction-1", TransactionKind.DEBIT, 1000)
            ],
            budget_id=FAKE_YNAB_BUDGET_ID,
            account_id=FAKE_YNAB_ACCOUNT_ID,
        )

    assert "FAKE PRIVATE PERSON" not in str(raised.value)


@pytest.mark.parametrize(
    "malformed_field, malformed_value",
    [
        ("date", "FAKE PRIVATE PERSON"),
        ("amount", "FAKE PRIVATE PERSON"),
        ("type", {"name": "FAKE PRIVATE PERSON"}),
    ],
)
def test_a_malformed_pluggy_transaction_is_not_quoted(malformed_field, malformed_value):
    # Python's own error text quotes the value it choked on, and this error is
    # printed to a public Action log.
    transaction = build_pluggy_transaction(
        transaction_id="fake-transaction-1",
        amount=-12.5,
        transaction_type="DEBIT",
        description="Fake transfer sent|FAKE PRIVATE PERSON",
        date=ago(NOW, days=1),
    )
    transaction[malformed_field] = malformed_value

    with pytest.raises(RuntimeError, match="transaction 1 of 1") as raised:
        normalize_transactions([transaction])

    assert "FAKE PRIVATE PERSON" not in str(raised.value)
