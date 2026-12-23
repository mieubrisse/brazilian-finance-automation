"""
The connection-health checks: what stands between a broken bank connection and
a green run over missing data.

Every connection here reports `status: UPDATED` and `executionStatus: SUCCESS`,
the values Pluggy showed throughout the ten-week outage, so a check only passes
these tests by looking at the signals that actually discriminate.
"""

import traceback
from datetime import datetime, timezone

import pytest
import requests
from freezegun import freeze_time
from my_pluggy import check_connection_health
from schemas import ProblemSeverity

from tests.fakes import FAKE_PLUGGY_API_KEY, FakePluggy, ago, from_now

# Both the clock and the time staleness is measured up to; these tests exercise
# the threshold, not where the reference time comes from.
NOW = datetime(2026, 3, 10, 6, 15, tzinfo=timezone.utc)
ACCOUNT_ID = "fake-account-checking"
FAR_FUTURE_CONSENT = from_now(NOW, days=300)


@pytest.fixture
def pluggy(requests_mock) -> FakePluggy:
    return FakePluggy(requests_mock)


def check_health():
    with freeze_time(NOW):
        return check_connection_health(
            account_id=ACCOUNT_ID,
            api_key=FAKE_PLUGGY_API_KEY,
            staleness_reference_time=NOW,
        )


def get_severities(health) -> list[ProblemSeverity]:
    return [problem.severity for problem in health.problems]


def test_connection_refreshed_this_morning_is_healthy(pluggy):
    pluggy.add_account(
        ACCOUNT_ID,
        last_updated_at=ago(NOW, hours=10),
        consent_expires_at=FAR_FUTURE_CONSENT,
    )

    health = check_health()

    assert health.is_healthy
    assert health.problems == []


def test_connection_frozen_for_days_is_broken(pluggy):
    pluggy.add_account(
        ACCOUNT_ID,
        last_updated_at=ago(NOW, days=3, hours=1),
        consent_expires_at=FAR_FUTURE_CONSENT,
    )

    health = check_health()

    assert get_severities(health) == [ProblemSeverity.BROKEN]
    assert "last refreshed 3.0 days ago" in health.problems[0].description


def test_staleness_alarm_states_the_staleness_it_tripped_on(pluggy):
    # KEV-87: the alarm used to print `timedelta.days`, which truncates, so a
    # connection 2.2 days stale read "2 days ago" beside a 2-day limit -- an
    # alarm that appears to contradict its own threshold invites doubting it.
    last_updated_at = ago(NOW, days=2.2)
    pluggy.add_account(
        ACCOUNT_ID,
        last_updated_at=last_updated_at,
        consent_expires_at=FAR_FUTURE_CONSENT,
    )

    health = check_health()

    description = health.problems[0].description
    assert get_severities(health) == [ProblemSeverity.BROKEN]
    assert (
        "last refreshed 2.2 days ago (52.8 hours, past the 48-hour limit) "
        f"at '{last_updated_at.isoformat()}'"
    ) in description
    # Everything else the alarm carries stays.
    assert "status 'UPDATED' and execution status 'SUCCESS'" in description
    assert "not a contradiction" in description


def test_staleness_alarm_just_past_the_limit_reads_as_past_it(pluggy):
    # Twenty minutes over is still over; the stated figure must show it.
    pluggy.add_account(
        ACCOUNT_ID,
        last_updated_at=ago(NOW, days=2, minutes=20),
        consent_expires_at=FAR_FUTURE_CONSENT,
    )

    health = check_health()

    assert "(48.3 hours, past the 48-hour limit)" in health.problems[0].description


def test_connection_just_past_two_days_is_broken(pluggy):
    # The 2-day threshold was chosen deliberately (KEV-75): Pluggy's routine
    # collection reaches back only about a week, so every day of detection
    # latency eats into what it can still pick up. Loosening it should fail.
    pluggy.add_account(
        ACCOUNT_ID,
        last_updated_at=ago(NOW, days=2, hours=1),
        consent_expires_at=FAR_FUTURE_CONSENT,
    )

    health = check_health()

    assert get_severities(health) == [ProblemSeverity.BROKEN]


def test_connection_one_skipped_collection_is_still_healthy(pluggy):
    # A healthy connection that missed one daily collection must not alarm: a
    # check that cries wolf gets disabled, which happened here once already.
    pluggy.add_account(
        ACCOUNT_ID,
        last_updated_at=ago(NOW, days=1, hours=23),
        consent_expires_at=FAR_FUTURE_CONSENT,
    )

    health = check_health()

    assert health.is_healthy


def test_connection_that_never_synced_is_broken(pluggy):
    pluggy.add_account(
        ACCOUNT_ID,
        last_updated_at=None,
        consent_expires_at=FAR_FUTURE_CONSENT,
    )

    health = check_health()

    assert get_severities(health) == [ProblemSeverity.BROKEN]
    assert "never completed a sync" in health.problems[0].description


def test_error_reported_by_pluggy_is_broken_even_when_fresh(pluggy):
    pluggy.add_account(
        ACCOUNT_ID,
        last_updated_at=ago(NOW, hours=10),
        consent_expires_at=FAR_FUTURE_CONSENT,
        error={"code": "FAKE_ERROR_CODE", "message": "Fake connector failure"},
    )

    health = check_health()

    assert get_severities(health) == [ProblemSeverity.BROKEN]
    assert "Pluggy reports an error" in health.problems[0].description


def test_expired_consent_is_broken(pluggy):
    pluggy.add_account(
        ACCOUNT_ID,
        last_updated_at=ago(NOW, hours=10),
        consent_expires_at=ago(NOW, hours=1),
    )

    health = check_health()

    assert get_severities(health) == [ProblemSeverity.BROKEN]
    assert "Meu Pluggy authorization -- expired" in health.problems[0].description


def test_consent_expiring_within_two_weeks_is_a_warning(pluggy):
    pluggy.add_account(
        ACCOUNT_ID,
        last_updated_at=ago(NOW, hours=10),
        consent_expires_at=from_now(NOW, days=10),
    )

    health = check_health()

    assert get_severities(health) == [ProblemSeverity.WARNING]
    assert not health.is_healthy


def test_connection_with_no_consent_expiry_is_a_warning(pluggy):
    # Every connection here is a MeuPluggy item, whose authorization always
    # expires. A null expiry means the check cannot see the deadline, not that
    # there is none (KEV-94), so it must not pass silently.
    pluggy.add_account(
        ACCOUNT_ID,
        last_updated_at=ago(NOW, hours=10),
        consent_expires_at=None,
    )

    health = check_health()

    assert get_severities(health) == [ProblemSeverity.WARNING]
    assert "no consent expiry" in health.problems[0].description


# The shape production reports (KEV-94): both MeuPluggy items carried this
# exact consentExpiresAt in the diagnose runs of 2026-09-28 and 2026-10-23 --
# the Meu Pluggy authorization Pluggy support dated 20/03/2027. The sync is
# scheduled for 06:00Z.
MEU_PLUGGY_AUTHORIZATION_EXPIRY = datetime(
    2027, 3, 20, 6, 48, 42, tzinfo=timezone.utc
)


@pytest.mark.parametrize(
    ("scheduled_run_time", "expected_severities"),
    [
        # 14 days and 48 minutes out: just outside the warning window.
        (datetime(2027, 3, 6, 6, 0, tzinfo=timezone.utc), []),
        # The first scheduled run to warn, 13 days ahead.
        (
            datetime(2027, 3, 7, 6, 0, tzinfo=timezone.utc),
            [ProblemSeverity.WARNING],
        ),
        # The run after the authorization lapses.
        (
            datetime(2027, 3, 21, 6, 0, tzinfo=timezone.utc),
            [ProblemSeverity.BROKEN],
        ),
    ],
    ids=["2027-03-06-quiet", "2027-03-07-warns", "2027-03-21-broken"],
)
def test_meu_pluggy_authorization_expiry_fires_on_schedule(
    pluggy, scheduled_run_time, expected_severities
):
    pluggy.add_account(
        ACCOUNT_ID,
        last_updated_at=ago(scheduled_run_time, hours=5),
        consent_expires_at=MEU_PLUGGY_AUTHORIZATION_EXPIRY,
    )

    with freeze_time(scheduled_run_time):
        health = check_connection_health(
            account_id=ACCOUNT_ID,
            api_key=FAKE_PLUGGY_API_KEY,
            staleness_reference_time=scheduled_run_time,
        )

    assert get_severities(health) == expected_severities


def test_account_id_that_no_longer_resolves_fails_loudly(pluggy):
    # The failure behind the ten-week outage: transactions for an account id
    # Pluggy cannot resolve come back as an empty list with HTTP 200, so only
    # this lookup catches it.
    pluggy.add_deleted_account(ACCOUNT_ID)

    with pytest.raises(RuntimeError, match="ACCOUNT_<n>_PLUGGY_ID"):
        check_health()


def test_unresolved_account_id_blames_pluggy_before_advising_a_reconnect(pluggy):
    # KEV-1912: a fault at Pluggy gives the same 404, and reconnecting during
    # one voids duplicate protection for nothing.
    pluggy.add_deleted_account(ACCOUNT_ID)

    with pytest.raises(RuntimeError) as failure:
        check_health()

    message = str(failure.value)
    assert "Rule out a fault at Pluggy BEFORE reconnecting" in message
    assert message.index("fault at Pluggy") < message.index("reconnect the bank at")


def test_connection_lookup_failure_fails_loudly(pluggy, requests_mock):
    pluggy.add_account(ACCOUNT_ID, last_updated_at=ago(NOW, hours=10))
    requests_mock.get(
        f"https://api.pluggy.ai/items/fake-item-for-{ACCOUNT_ID}",
        status_code=500,
        text="Internal Server Error",
    )

    with pytest.raises(RuntimeError, match="HTTP 500"):
        check_health()


# A connection id in Pluggy's real format. Synthetic, like everything here.
ITEM_ID = "0f0f0f0f-1111-4222-8333-44445555abcd"
ABBREVIATED_ITEM_ID = "0f0f0f0f...abcd"


def get_lookup_failure_text(pluggy, requests_mock, **item_response) -> str:
    """How the run log would show a failed lookup of ITEM_ID, chained errors too."""
    requests_mock.get(
        f"https://api.pluggy.ai/accounts/{ACCOUNT_ID}",
        json={"id": ACCOUNT_ID, "itemId": ITEM_ID},
    )
    requests_mock.get(f"https://api.pluggy.ai/items/{ITEM_ID}", **item_response)

    with pytest.raises(RuntimeError) as failure:
        check_health()
    return "".join(traceback.format_exception(failure.value))


def test_connection_lookup_failure_names_it_without_its_full_id(pluggy, requests_mock):
    # KEV-1513: item ids are not repository secrets, so GitHub would print one
    # in full in this public repository's log. Pluggy's body can quote it too.
    failure_text = get_lookup_failure_text(
        pluggy,
        requests_mock,
        status_code=404,
        json={"message": f"Item {ITEM_ID.upper()} not found"},
    )

    assert "HTTP 404" in failure_text
    assert f"fetching bank connection '{ABBREVIATED_ITEM_ID}'" in failure_text
    assert ITEM_ID not in failure_text.lower()
    assert "not found" not in failure_text


def test_unreachable_connection_lookup_names_it_without_its_full_id(
    pluggy, requests_mock
):
    # The message `requests` really gives: it quotes the URL, id included.
    failure_text = get_lookup_failure_text(
        pluggy,
        requests_mock,
        exc=requests.ConnectionError(
            f"Max retries exceeded with url: /items/{ITEM_ID}"
        ),
    )

    assert "(ConnectionError)" in failure_text
    assert f"fetching bank connection '{ABBREVIATED_ITEM_ID}'" in failure_text
    assert ITEM_ID not in failure_text


@pytest.mark.parametrize(
    ("corrupt_answer", "error_kind"),
    [
        (
            {
                "exc": requests.exceptions.ChunkedEncodingError(
                    "InvalidChunkLength(got length b'fake-item-detail', 0 bytes read)"
                )
            },
            "ChunkedEncodingError",
        ),
        ({"text": "<html>fake-item-detail</html>"}, "JSONDecodeError"),
    ],
    ids=["cut off", "not JSON"],
)
def test_corrupt_connection_lookup_is_named_but_not_quoted(
    pluggy, requests_mock, corrupt_answer, error_kind
):
    failure_text = get_lookup_failure_text(pluggy, requests_mock, **corrupt_answer)

    assert f"fetching bank connection '{ABBREVIATED_ITEM_ID}'" in failure_text
    assert f"({error_kind})" in failure_text
    assert "fake-item-detail" not in failure_text


def test_error_reported_by_pluggy_is_stated_without_full_ids(pluggy):
    pluggy.add_account(
        ACCOUNT_ID,
        last_updated_at=ago(NOW, hours=10),
        consent_expires_at=FAR_FUTURE_CONSENT,
        error={"message": f"Item {ITEM_ID} failed"},
    )

    description = check_health().problems[0].description

    assert f"Item {ABBREVIATED_ITEM_ID} failed" in description
    assert ITEM_ID not in description
