"""
The diagnose workflow's output, which is published to the world as it prints:
it must still answer the questions it exists for, and never carry a full id.
"""

import io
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
    monkeypatch.setenv("ITEM_IDS", item_ids)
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
    assert "Item 0e0e0e0e...dcba not found" in output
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

    monkeypatch.setenv("ITEM_IDS", ITEM_ID)

    with pytest.raises(SystemExit) as exit_request:
        diagnose.main()

    output = capsys.readouterr().out
    # Red, because nothing was diagnosed.
    assert exit_request.value.code == 1
    assert "Max retries exceeded" in output
    assert ITEM_ID not in output


def test_malformed_id_is_refused_without_repeating_it(monkeypatch, capsys):
    # One character short: the likeliest slip, and still nearly the whole id.
    truncated_item_id = ITEM_ID[:-1]
    monkeypatch.setenv("ITEM_IDS", f"{OTHER_ITEM_ID},{truncated_item_id}")

    with pytest.raises(SystemExit) as exit_request:
        diagnose.main()

    output = capsys.readouterr().out
    assert exit_request.value.code == 1
    assert "by position): [2]" in output
    assert truncated_item_id not in output
    assert OTHER_ITEM_ID not in output


def test_ids_are_masked_in_the_action_log_before_anything_else_prints(
    monkeypatch, capsys, healthy_item
):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    output = run_diagnose(monkeypatch, capsys, ITEM_ID)

    assert output.splitlines()[0] == f"::add-mask::{ITEM_ID}"
    assert output.count(ITEM_ID) == 1


def test_mask_reaches_github_without_waiting_for_more_output(monkeypatch):
    # Python buffers a piped stdout but not stderr, so an unflushed mask would
    # arrive after the traceback it exists to cover.
    pipe = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(pipe))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    mask_in_action_log(ITEM_ID)

    assert pipe.getvalue().decode() == f"::add-mask::{ITEM_ID}\n"


def test_workflow_never_puts_the_ids_where_github_prints_them():
    # GitHub prints each step's `env` and `run` text with expressions already
    # filled in, before any mask can exist. KEV-1513: this is how every run up
    # to October 2026 published the full ids.
    workflow = WORKFLOW_PATH.read_text()
    expressions = [part.split("}}")[0] for part in workflow.split("${{")[1:]]

    assert expressions, "Read no expressions, so this check would prove nothing"
    assert [text for text in expressions if "secrets." not in text] == []
