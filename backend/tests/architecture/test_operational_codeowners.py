from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
CODEOWNERS_PATH = REPOSITORY_ROOT / ".github" / "CODEOWNERS"
OWNERS = {"@mateoscns", "@EnriqueMartinez26"}
CRITICAL_PATHS = {
    "/scripts/lib/common.sh",
    "/scripts/release-assets.sh",
    "/scripts/backup.sh",
    "/scripts/backup-check.sh",
    "/backend/scripts/backup_db.py",
    "/backend/scripts/restore_backup.py",
    "/backend/scripts/backup_restore_drill.py",
    "/deploy/systemd/shifty-backup.service",
    "/deploy/systemd/shifty-backup.timer",
    "/deploy/rabbitmq/rabbitmq.conf",
    "/nginx/nginx.conf",
    "/nginx/nginx.prod.conf",
    "/frontend/nginx.conf",
}


def _matches(pattern: str, path: str) -> bool:
    normalized_pattern = pattern.lstrip("/")
    normalized_path = path.lstrip("/")
    if normalized_pattern.endswith("/"):
        return normalized_path.startswith(normalized_pattern)
    return fnmatchcase(normalized_path, normalized_pattern)


def _effective_owners(rules: list[tuple[str, set[str]]], path: str) -> set[str]:
    owners: set[str] = set()
    for pattern, rule_owners in rules:
        if _matches(pattern, path):
            owners = rule_owners
    return owners


def test_later_matching_codeowners_rule_takes_precedence() -> None:
    rules = [
        ("/scripts/", OWNERS),
        ("/scripts/backup*.sh", OWNERS),
        ("/scripts/*", {"@mateoscns"}),
    ]

    assert _effective_owners(rules, "/scripts/backup.sh") == {"@mateoscns"}


def test_operational_release_nginx_and_backup_paths_have_code_owners() -> None:
    rules: list[tuple[str, set[str]]] = []
    for line in CODEOWNERS_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        rules.append((fields[0], set(fields[1:])))

    assert all(_effective_owners(rules, path) == OWNERS for path in CRITICAL_PATHS)
