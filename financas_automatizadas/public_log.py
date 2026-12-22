"""
Keeps Pluggy identifiers, and errors nobody here worded, out of what this
pipeline prints.

This repository is public, so its Action logs are world-readable the moment a
line is printed, and GitHub hides only the values it knows to be secrets. Item
ids are not among those: they are read off Pluggy's account records at run time,
or listed several to one secret, which GitHub masks only as a whole.
"""

import os
import re

# Enough of an id to match a row against the dashboard with confidence, without
# publishing a usable identifier to a public log.
ID_PREFIX_LENGTH = 8
ID_SUFFIX_LENGTH = 4

# Every Pluggy id is a UUID.
PLUGGY_ID_PATTERN = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)

# The exception: Pluggy's reference for one failed request. It names no bank
# connection, and Pluggy support needs it whole to trace the failure.
NOT_AN_ERROR_REFERENCE = r'(?<!"errorId":")(?<!"errorId": ")'
ID_IN_TEXT_PATTERN = re.compile(
    NOT_AN_ERROR_REFERENCE + PLUGGY_ID_PATTERN.pattern, re.IGNORECASE
)


def abbreviate(identifier: str) -> str:
    if len(identifier) <= ID_PREFIX_LENGTH + ID_SUFFIX_LENGTH:
        return identifier
    return f"{identifier[:ID_PREFIX_LENGTH]}...{identifier[-ID_SUFFIX_LENGTH:]}"


def abbreviate_ids_in(text: str) -> str:
    """
    Abbreviates every Pluggy id inside a larger text.

    For text this code did not compose: a Pluggy response body, or an HTTP
    library error, which quotes the URL it failed on, id included.
    """
    return ID_IN_TEXT_PATTERN.sub(
        lambda match: abbreviate(match.group()), text
    )


def describe_error(error: Exception, action: str) -> str:
    """
    Says what stopped `action` ("sync the account"), in words safe for this log.

    Every RuntimeError this repo raises is worded for a public log. The text of
    anything else can quote an amount: `requests` reports a corrupt answer by
    quoting part of its body. So only its kind is named.
    """
    if isinstance(error, RuntimeError):
        return str(error)
    return f"Could not {action} ({type(error).__name__})."


def mask_in_action_log(identifier: str) -> None:
    """
    Asks GitHub to blank this value out of everything the job prints from here on.

    A backstop to abbreviating, for output nobody foresaw, such as a traceback.
    It cannot reach back: whatever an earlier line or step header printed stays.
    Flushed because the request has to reach GitHub before the output it covers.
    """
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{identifier}", flush=True)
