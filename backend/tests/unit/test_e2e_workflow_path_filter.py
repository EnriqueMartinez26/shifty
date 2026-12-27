from __future__ import annotations

from pathlib import Path

import yaml

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW_PATH = REPOSITORY_ROOT / ".github" / "workflows" / "e2e.yml"


def test_frontend_source_container_and_serve_changes_trigger_e2e() -> None:
    workflow = yaml.load(
        WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )
    pull_request = workflow["on"]["pull_request"]
    paths = set(pull_request["paths"])

    assert {
        "frontend/src/**",
        "frontend/Dockerfile",
        "frontend/nginx.conf",
    } <= paths
