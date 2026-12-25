"""
What third-party code in the workflows can reach. The repository's secrets write
to a real budget and read real bank data, and a slip here changes nothing that a
run would show.
"""

import re
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).parent.parent / ".github" / "workflows"
READ_SECRETS = ["diagnose-pluggy.yml", "sync-to-ynab.yml"]


def test_every_action_is_pinned_to_a_commit():
    # Whoever controls an action's repository can move its tags, but not a commit.
    uses_lines = [
        f"{path.name}: {line.strip()}"
        for path in WORKFLOWS.glob("*.y*ml")
        for line in path.read_text().splitlines()
        if re.match(r"\s*(- )?uses:", line)
    ]
    pinned = re.compile(r"uses: [\w./-]+@[0-9a-f]{40}  # v\d+\.\d+\.\d+$")

    assert uses_lines, "Read no actions, so this check would prove nothing"
    assert [line for line in uses_lines if not pinned.search(line)] == []


@pytest.mark.parametrize("name", READ_SECRETS)
def test_a_workflow_hands_its_secrets_to_no_action(name):
    # Secrets in the job's `env` are handed to every step, actions included.
    workflow = (WORKFLOWS / name).read_text()
    before_the_steps, steps = workflow.split("\n    steps:\n")
    steps_with_secrets = [
        step for step in re.split(r"\n(?=      - )", steps) if "secrets." in step
    ]

    assert "secrets." not in before_the_steps
    assert steps_with_secrets, "Read no secrets, so this check would prove nothing"
    assert [step for step in steps_with_secrets if "uses:" in step] == []


def test_no_other_workflow_reads_a_secret():
    # One that starts to belongs in READ_SECRETS, so that the test above covers it.
    readers = [
        path.name for path in WORKFLOWS.glob("*.y*ml") if "secrets." in path.read_text()
    ]

    assert sorted(readers) == READ_SECRETS
