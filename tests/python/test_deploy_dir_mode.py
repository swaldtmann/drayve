"""The deploy directory holds .env and rendered configs: no access for other local accounts."""

from pathlib import Path

import yaml

TASKS = Path(__file__).parents[2] / "ansible/roles/common/tasks/main.yml"


def _modes():
    """Map every path of the 'Create directory structure' tasks to its mode."""
    modes = {}
    for task in yaml.safe_load(TASKS.read_text()):
        if task["name"] != "Create directory structure":
            continue
        for item in task["loop"]:
            modes[item["path"]] = item["mode"]
    return modes


def test_deploy_dir_is_closed_for_others():
    assert _modes()["{{ drayve_deploy_dir }}"] == "0750"


def test_other_base_dirs_stay_readable():
    modes = _modes()
    assert modes["{{ drayve_root }}"] == "0755"
    assert modes["{{ drayve_config_dir }}"] == "0755"
