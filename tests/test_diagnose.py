"""
The diagnose workflow's output, which is published to the world as it prints:
it must still answer the questions it exists for, and never carry a full id.
"""

import io
import re
import sys
from pathlib import Path

import diagnose
import pytest
import requests
from public_log import mask_in_action_log

from tests.fakes import FakePluggy

# In Pluggy's real format, because the code recognises ids by their shape.
# Synthetic, like everything here.
ITEM_ID = "0f0f0f0f-1111-4222-8333-44445555abcd"
OTHER_ITEM_ID = "0e0e0e0e-1111-4222-8333-44445555dcba"
ERROR_REFERENCE = "0c0c0c0c-1111-4222-8333-44445555ffff"
ACCOUNT_ID = "0d0d0d0d-1111-4222-8333-44445555eeee"

ITEM_URL = f"https://api.pluggy.ai/items/{ITEM_ID}"
ACCOUNTS_URL = f"https://api.pluggy.ai/accounts?itemId={ITEM_ID}"

WORKFLOW_PATH = (
    Path(__file__).parent.parent / ".github" / "workflows" / "diagnose-pluggy.yml"
)


@pytest.fixture(autouse=True)
def pluggy(monkeypatch, requests_mock) -> FakePluggy:
    monkeypatch.setenv("PLUGGY_CLIENT_ID", "fake-client-id")
    monkeypatch.setenv("PLUGGY_CLIENT_SECRET", "fake-client-secret")
    return FakePluggy(requests_mock)


@pytest.fixture
def healthy_item(requests_mock):
    requests_mock.get(
        ITEM_URL,
        json={
            "id": ITEM_ID,
            "connector": {"name": "Fake Bank"},
            "status": "UPDATED",
            "error": None,
        },
    )
    requests_mock.get(
        ACCOUNTS_URL,
        json={
            "results": [
                {
                    "id": ACCOUNT_ID,
                    "name": "Fake Checking",
                    "type": "BANK",
                    "subtype": "CHECKING_ACCOUNT",
                    "balance": 98765.43,
                    "currencyCode": "BRL",
                }
            ]
        },
    )


def run_diagnose(monkeypatch, capsys, item_ids: str) -> str:
    monkeypatch.setenv("DIAGNOSE_ITEM_IDS", item_ids)
    diagnose.main()
    return capsys.readouterr().out


def test_healthy_item_is_described_without_full_ids_or_balance(
    monkeypatch, capsys, healthy_item
):
    output = run_diagnose(monkeypatch, capsys, ITEM_ID)

    assert "=== Item 0f0f0f0f...abcd ===" in output
    assert "Fake Bank" in output
    assert "Fake Checking [BANK/CHECKING_ACCOUNT] id=0d0d0d0d...eeee BRL" in output
    assert ITEM_ID not in output
    assert ACCOUNT_ID not in output
    assert "98765" not in output


@pytest.mark.parametrize("separator", [",", ", ", " ", "\n"])
def test_item_that_cannot_be_seen_does_not_hide_the_others(
    monkeypatch, capsys, requests_mock, healthy_item, separator
):
    requests_mock.get(
        f"https://api.pluggy.ai/items/{OTHER_ITEM_ID}",
        status_code=404,
        json={
            "message": f"Item {OTHER_ITEM_ID} not found",
            "errorId": ERROR_REFERENCE,
        },
    )

    output = run_diagnose(monkeypatch, capsys, f"{OTHER_ITEM_ID}{separator}{ITEM_ID}")

    assert "CANNOT see this item: HTTP 404" in output
    assert "=== Item 0e0e0e0e...dcba ===" in output
    assert "not found" not in output
    assert ERROR_REFERENCE in output, "Pluggy support traces a failure by this"
    assert "Fake Bank" in output
    assert OTHER_ITEM_ID not in output
    assert ITEM_ID not in output


@pytest.mark.parametrize("unreachable_url", [ITEM_URL, ACCOUNTS_URL])
def test_unreachable_pluggy_is_reported_without_the_id(
    monkeypatch, capsys, requests_mock, healthy_item, unreachable_url
):
    requests_mock.get(
        unreachable_url,
        exc=requests.ConnectionError(
            f"Max retries exceeded with url: {unreachable_url}"
        ),
    )

    monkeypatch.setenv("DIAGNOSE_ITEM_IDS", ITEM_ID)

    with pytest.raises(SystemExit) as exit_request:
        diagnose.main()

    output = capsys.readouterr().out
    # Red, because nothing was diagnosed.
    assert exit_request.value.code == 1
    assert "(ConnectionError)" in output
    assert ITEM_ID not in output


def test_malformed_id_is_refused_without_repeating_it(monkeypatch, capsys):
    # One character short: the likeliest slip, and still nearly the whole id.
    truncated_item_id = ITEM_ID[:-1]
    monkeypatch.setenv("DIAGNOSE_ITEM_IDS", f"{OTHER_ITEM_ID},{truncated_item_id}")

    with pytest.raises(SystemExit) as exit_request:
        diagnose.main()

    output = capsys.readouterr().out
    assert exit_request.value.code == 1
    assert "by position): [2]" in output
    assert truncated_item_id not in output
    assert OTHER_ITEM_ID not in output


def test_ids_are_masked_in_the_action_log_before_anything_else_prints(
    monkeypatch, capsys, requests_mock, healthy_item
):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    requests_mock.get(
        f"https://api.pluggy.ai/items/{OTHER_ITEM_ID}", status_code=404
    )

    # GitHub masks the secret only as a whole, so each id of a list needs its own.
    output = run_diagnose(monkeypatch, capsys, f"{ITEM_ID},{OTHER_ITEM_ID}")

    assert output.splitlines()[:2] == [
        f"::add-mask::{ITEM_ID}",
        f"::add-mask::{OTHER_ITEM_ID}",
    ]
    assert output.count(ITEM_ID) == 1
    assert output.count(OTHER_ITEM_ID) == 1


def test_mask_reaches_github_without_waiting_for_more_output(monkeypatch):
    # Python buffers a piped stdout but not stderr, so an unflushed mask would
    # arrive after the traceback it exists to cover.
    pipe = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(pipe))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    mask_in_action_log(ITEM_ID)

    assert pipe.getvalue().decode() == f"::add-mask::{ITEM_ID}\n"


def add_configured_account(
    monkeypatch, requests_mock, index: int, item_id: str, account_id: str
) -> None:
    monkeypatch.setenv(f"ACCOUNT_{index}_PLUGGY_ID", account_id)
    requests_mock.get(
        f"https://api.pluggy.ai/accounts/{account_id}",
        json={"id": account_id, "itemId": item_id},
    )


def test_without_a_list_each_configured_connection_is_diagnosed_once(
    monkeypatch, capsys, requests_mock, healthy_item
):
    other_account_id = ACCOUNT_ID.replace("eeee", "aaaa")
    add_configured_account(monkeypatch, requests_mock, 0, ITEM_ID, ACCOUNT_ID)
    add_configured_account(monkeypatch, requests_mock, 1, ITEM_ID, other_account_id)
    # How GitHub passes a secret that was never set.
    monkeypatch.setenv("ACCOUNT_2_PLUGGY_ID", "")
    add_configured_account(
        monkeypatch, requests_mock, 3, ITEM_ID, ACCOUNT_ID.replace("eeee", "bbbb")
    )

    output = run_diagnose(monkeypatch, capsys, "")

    assert "ACCOUNT_0_PLUGGY_ID: item 0f0f0f0f...abcd" in output
    assert "ACCOUNT_1_PLUGGY_ID: item 0f0f0f0f...abcd" in output
    assert "ACCOUNT_3_PLUGGY_ID: item 0f0f0f0f...abcd" in output
    assert output.count("=== Item 0f0f0f0f...abcd ===") == 1
    assert "Fake Bank" in output
    for full_id in (ITEM_ID, ACCOUNT_ID, other_account_id):
        assert full_id not in output


def test_item_found_through_an_account_is_masked_before_it_is_used(
    monkeypatch, capsys, requests_mock, healthy_item
):
    add_configured_account(monkeypatch, requests_mock, 0, ITEM_ID, ACCOUNT_ID)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    output = run_diagnose(monkeypatch, capsys, "")

    before_mask, after_mask = output.split(f"::add-mask::{ITEM_ID}\n")
    assert "0f0f0f0f" not in before_mask
    assert ITEM_ID not in after_mask


ACCOUNT_URL = f"https://api.pluggy.ai/accounts/{ACCOUNT_ID}"


@pytest.mark.parametrize(
    ("url", "status_code"),
    [
        (ACCOUNT_URL, 403),
        (ACCOUNT_URL, 500),
        (ITEM_URL, 403),
        (ITEM_URL, 500),
        (ACCOUNTS_URL, 403),
        (ACCOUNTS_URL, 429),
    ],
    ids=[
        "account refused",
        "account outage",
        "item refused",
        "item outage",
        "account list refused",
        "account list rate-limited",
    ],
)
def test_balance_in_an_error_answer_is_not_printed(
    monkeypatch, capsys, requests_mock, healthy_item, url, status_code
):
    add_configured_account(monkeypatch, requests_mock, 0, ITEM_ID, ACCOUNT_ID)
    requests_mock.get(
        url,
        status_code=status_code,
        json={
            "message": f"Item {ITEM_ID} failed",
            "errorId": ERROR_REFERENCE,
            "account": {"balance": 98765.43},
        },
    )

    output = run_diagnose_whatever_the_exit(capsys)

    assert f"HTTP {status_code}. Its error reference is '{ERROR_REFERENCE}'" in output
    assert "98765" not in output
    assert "failed" not in output
    assert ITEM_ID not in output


@pytest.mark.parametrize("url", [ACCOUNT_URL, ITEM_URL, ACCOUNTS_URL])
def test_balance_in_a_corrupt_answer_is_not_printed(
    monkeypatch, capsys, requests_mock, healthy_item, url
):
    add_configured_account(monkeypatch, requests_mock, 0, ITEM_ID, ACCOUNT_ID)
    requests_mock.get(
        url,
        exc=requests.exceptions.ChunkedEncodingError(
            "InvalidChunkLength(got length b'\"balance\":98765.43', 0 bytes read)"
        ),
    )

    output = run_diagnose_whatever_the_exit(capsys)

    assert "(ChunkedEncodingError)" in output
    assert "98765" not in output


def run_diagnose_whatever_the_exit(capsys) -> str:
    try:
        diagnose.main()
    except SystemExit:
        pass
    return capsys.readouterr().out


@pytest.mark.parametrize(
    "bad_answer",
    [
        {"status_code": 503, "text": "unavailable"},
        {"status_code": 429, "text": "slow down"},
        {"text": "<html>not json</html>"},
        {"json": {"id": ACCOUNT_ID}},
    ],
    ids=["outage", "rate-limit", "not-json", "no-item"],
)
def test_account_lookup_without_a_verdict_is_red_and_hides_nothing(
    monkeypatch, capsys, requests_mock, healthy_item, bad_answer
):
    other_account_id = ACCOUNT_ID.replace("eeee", "aaaa")
    monkeypatch.setenv("ACCOUNT_0_PLUGGY_ID", other_account_id)
    requests_mock.get(
        f"https://api.pluggy.ai/accounts/{other_account_id}", **bad_answer
    )
    add_configured_account(monkeypatch, requests_mock, 1, ITEM_ID, ACCOUNT_ID)

    with pytest.raises(SystemExit) as exit_request:
        diagnose.main()

    output = capsys.readouterr().out
    assert exit_request.value.code == 1
    assert "CANNOT see" not in output, "An outage is not a lost connection"
    assert "Fake Bank" in output


@pytest.mark.parametrize("url", [ITEM_URL, ACCOUNTS_URL])
def test_outage_while_describing_an_item_is_red(
    monkeypatch, capsys, requests_mock, healthy_item, url
):
    requests_mock.get(url, status_code=503, text=f"down for {ITEM_ID}")
    monkeypatch.setenv("DIAGNOSE_ITEM_IDS", ITEM_ID)

    with pytest.raises(SystemExit) as exit_request:
        diagnose.main()

    output = capsys.readouterr().out
    assert exit_request.value.code == 1
    assert "No answer from Pluggy: HTTP 503" in output
    assert ITEM_ID not in output


def test_lost_account_is_reported_beside_the_connections_still_there(
    monkeypatch, capsys, requests_mock, pluggy, healthy_item
):
    lost_account_id = ACCOUNT_ID.replace("eeee", "aaaa")
    pluggy.add_deleted_account(lost_account_id)
    monkeypatch.setenv("ACCOUNT_0_PLUGGY_ID", lost_account_id)
    add_configured_account(monkeypatch, requests_mock, 1, ITEM_ID, ACCOUNT_ID)

    output = run_diagnose(monkeypatch, capsys, "")

    assert "ACCOUNT_0_PLUGGY_ID: these credentials CANNOT see this account" in output
    assert "set DIAGNOSE_ITEM_IDS to it" in output
    assert "Fake Bank" in output
    assert lost_account_id not in output


def test_nothing_to_diagnose_is_red_and_says_how_to_name_an_item(
    monkeypatch, capsys, pluggy
):
    pluggy.add_deleted_account(ACCOUNT_ID)
    monkeypatch.setenv("ACCOUNT_0_PLUGGY_ID", ACCOUNT_ID)

    with pytest.raises(SystemExit) as exit_request:
        diagnose.main()

    assert exit_request.value.code == 1
    assert "repository SECRET" in capsys.readouterr().out


def test_unreachable_account_lookup_is_red_without_the_id(
    monkeypatch, capsys, requests_mock, healthy_item
):
    add_configured_account(monkeypatch, requests_mock, 0, ITEM_ID, ACCOUNT_ID)
    unreachable_account_id = ACCOUNT_ID.replace("eeee", "aaaa")
    monkeypatch.setenv("ACCOUNT_1_PLUGGY_ID", unreachable_account_id)
    requests_mock.get(
        f"https://api.pluggy.ai/accounts/{unreachable_account_id}",
        exc=requests.ConnectionError(
            f"Max retries exceeded with url: /accounts/{unreachable_account_id}"
        ),
    )

    with pytest.raises(SystemExit) as exit_request:
        diagnose.main()

    output = capsys.readouterr().out
    assert exit_request.value.code == 1
    assert "Fake Bank" in output, "One failure must not hide the others"
    assert unreachable_account_id not in output


def read_workflow_without_comments() -> str:
    return "\n".join(
        line
        for line in WORKFLOW_PATH.read_text().splitlines()
        if not line.lstrip().startswith("#")
    )


def test_workflow_never_puts_the_ids_where_github_prints_them():
    # GitHub prints each step's `env` and `run` text with expressions already
    # filled in, before any mask can exist. KEV-1513: this is how every run up
    # to October 2026 published the full ids.
    workflow = read_workflow_without_comments()
    expressions = [part.split("}}")[0].strip() for part in workflow.split("${{")[1:]]

    assert expressions, "Read no expressions, so this check would prove nothing"
    only_a_secret = re.compile(r"secrets\.\w+")
    assert [text for text in expressions if not only_a_secret.fullmatch(text)] == []


def test_workflow_takes_no_input_so_an_id_cannot_be_typed_into_one():
    # A run with debug logging publishes every dispatch input in clear text, and
    # no mask reaches that file. With no input declared, GitHub refuses the
    # dispatch instead.
    workflow = read_workflow_without_comments()

    assert "workflow_dispatch:" in workflow
    assert "inputs" not in workflow
