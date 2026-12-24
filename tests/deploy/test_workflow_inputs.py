"""Values a person or an event supplies never become part of a workflow's script.

GitHub pastes ``${{ … }}`` into a ``run`` block before the shell reads it. Through
``env`` the same value reaches the script as data.
"""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
SUPPLIED = re.compile(r"\$\{\{[^}]*\b(inputs\.|github\.event\.|github\.head_ref)")


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_no_script_is_built_from_a_supplied_value(path):
    for name, job in yaml.safe_load(path.read_text())["jobs"].items():
        for step in job.get("steps", []):
            assert not SUPPLIED.search(step.get("run", "")), f"{name}: {step['run']}"


def test_the_judged_evals_arms_are_the_ones_that_exist():
    workflow = yaml.safe_load((ROOT / ".github/workflows/assistant-eval.yml").read_text())
    # YAML 1.1 reads the key `on` as true.
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    arms = yaml.safe_load((ROOT / "api/tests/evals/arms.yaml").read_text())
    assert set(inputs["arm_a"]["options"]) == set(inputs["arm_b"]["options"]) == set(arms)
