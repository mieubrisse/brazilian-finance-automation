"""
A failed login to Pluggy, in both programs that log in. Its answer holds the API
key, which GitHub does not mask, and everything printed is public.
"""

import traceback

import diagnose
import main
import pytest
import requests

AUTH_URL = "https://api.pluggy.ai/auth"

# Looks like the start of a real key. Synthetic, like everything here.
API_KEY = "eyJhbGciOiJmYWtlIn0.fake-login-key"


@pytest.fixture(autouse=True)
def pluggy_credentials(monkeypatch):
    monkeypatch.setenv("PLUGGY_CLIENT_ID", "fake-client-id")
    monkeypatch.setenv("PLUGGY_CLIENT_SECRET", "fake-client-secret")


@pytest.mark.parametrize("program", [main, diagnose], ids=["sync", "diagnose"])
@pytest.mark.parametrize(
    ("login_answer", "failure_kind"),
    [
        (
            # What `requests` raises for a corrupt body: it quotes part of it.
            {
                "exc": requests.exceptions.ChunkedEncodingError(
                    f"InvalidChunkLength(got length b'{API_KEY}', 0 bytes read)"
                )
            },
            "Could not log in to Pluggy (ChunkedEncodingError)",
        ),
        ({"text": f'{{"apiKey": "{API_KEY}'}, "(JSONDecodeError)"),
        ({"json": [API_KEY]}, "(AttributeError)"),
        ({"json": {"accessToken": API_KEY}}, "held no API key under 'apiKey'"),
        ({"json": {"apiKey": {"value": API_KEY}}}, "held no API key under 'apiKey'"),
        (
            {"status_code": 500, "json": {"apiKey": API_KEY}},
            "Pluggy returned HTTP 500 when logging in",
        ),
    ],
    ids=[
        "cut off",
        "not JSON",
        "not an object",
        "key under another name",
        "key not text",
        "refused",
    ],
)
def test_failed_login_ends_the_run_without_printing_the_key(
    capsys, requests_mock, program, login_answer, failure_kind
):
    requests_mock.post(AUTH_URL, **login_answer)

    # Uncaught, so Python prints the traceback and exits 1: the run is red.
    with pytest.raises(RuntimeError) as failure:
        program.main()

    captured = capsys.readouterr()
    printed = (
        captured.out
        + captured.err
        + "".join(traceback.format_exception(failure.value))
    )
    assert failure_kind in printed
    assert API_KEY not in printed
