from __future__ import annotations

from pathlib import Path

import yaml

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW_PATH = REPOSITORY_ROOT / ".github" / "workflows" / "e2e.yml"
EXPECTED_STACK_PATHS = {
    "!backend/**/*.md",
    "frontend/.dockerignore",
    "frontend/.npmrc",
    "frontend/configure-analytics-csp.mjs",
    "frontend/Dockerfile",
    "frontend/index.html",
    "frontend/nginx.conf",
    "frontend/public/**",
    "frontend/scripts/**",
    "frontend/security-headers.conf",
    "frontend/sentry-tunnel.sh",
    "frontend/src/**",
    "frontend/store.html",
    "frontend/tsconfig*.json",
    "frontend/vite.config.ts",
    "deploy/rabbitmq/rabbitmq.conf",
    "nginx/Dockerfile",
    "nginx/nginx.conf",
}


def test_e2e_filter_covers_stack_inputs_without_broad_document_filters() -> None:
    workflow = yaml.load(
        WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )
    paths = workflow["on"]["pull_request"]["paths"]

    assert EXPECTED_STACK_PATHS <= set(paths)
    assert {"frontend/**", "docs/**"}.isdisjoint(paths)
    assert paths.index("backend/**") < paths.index("!backend/**/*.md")
