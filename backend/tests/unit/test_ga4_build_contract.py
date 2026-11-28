"""La imagen estatica de frontend recibe el ID de GA4 y la CSP del mismo build."""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "build-images.yml"
COMPOSE = REPO_ROOT / "docker-compose.yml"
DOCKERFILE = REPO_ROOT / "frontend" / "Dockerfile"
GA4 = "VITE_GA4_MEASUREMENT_ID"


def test_ci_y_compose_pasan_ga4_como_build_arg_del_frontend() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    job = workflow["jobs"]["build"]
    frontend = next(
        item
        for item in job["strategy"]["matrix"]["include"]
        if item["service"] == "frontend"
    )
    assert frontend["context"] == "./frontend"

    steps = job["steps"]
    build = next(
        step
        for step in steps
        if str(step.get("uses", "")).startswith("docker/build-push-action@")
    )
    assert build["with"]["context"] == "${{ matrix.context }}"
    build_args = [arg.strip() for arg in build["with"]["build-args"].splitlines()]
    assert f"{GA4}=${{{{ vars.{GA4} }}}}" in build_args

    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    frontend_build = compose["services"]["frontend"]["build"]
    assert frontend_build["context"] == "./frontend"
    assert frontend_build["dockerfile"] == "Dockerfile"
    frontend_args = frontend_build["args"]
    assert frontend_args[GA4] == f"${{{GA4}:-}}"


def test_dockerfile_embebe_ga4_y_publica_la_csp_generada_en_la_imagen() -> None:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    argument = dockerfile.index(f"ARG {GA4}=")
    environment = dockerfile.index(f"ENV {GA4}=${{{GA4}}}")
    build = dockerfile.index("RUN npm run build")
    generate_csp = dockerfile.index(
        "RUN node configure-analytics-csp.mjs security-headers.conf "
        "/app/security-headers.generated.conf"
    )
    csp_destination = "/etc/nginx/security-headers.conf"
    copy_line = (
        f"COPY --from=build /app/security-headers.generated.conf {csp_destination}"
    )
    copy_csp = dockerfile.index(copy_line)
    lines = dockerfile.splitlines()
    copy_line_index = lines.index(copy_line)
    final_stage = max(
        index for index, line in enumerate(lines) if line.startswith("FROM ")
    )
    writes_to_csp = [
        line.strip()
        for line in lines
        if line.startswith(("COPY ", "ADD ")) and line.split()[-1] == csp_destination
    ]

    assert argument < environment < build < generate_csp < copy_csp
    assert dockerfile.count(csp_destination) == 1
    assert writes_to_csp == [copy_line]
    assert copy_line_index > final_stage


def test_ci_publica_digest_y_guarda_un_descriptor_unico_por_attempt() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    build = workflow["jobs"]["build"]
    steps = build["steps"]
    push = next(
        step
        for step in steps
        if str(step.get("uses", "")).startswith("docker/build-push-action@")
    )
    assert push.get("id")
    tags = push["with"]["tags"]
    assert "github.run_id" in tags and "github.run_attempt" in tags
    assert "${{ steps." + push["id"] + ".outputs.digest }}" in str(
        steps
    )
    labels = push["with"]["labels"]
    assert "org.opencontainers.image.revision=" in labels
    assert "com.shifty.release-id=" in labels

    releases = [
        (name, job)
        for name, job in workflow["jobs"].items()
        if name != "build" and job.get("needs") == "build"
    ]
    assert any(
        any(
            str(step.get("uses", "")).startswith("actions/download-artifact@")
            for step in job.get("steps", [])
        )
        and any(
            str(step.get("uses", "")).startswith("actions/upload-artifact@")
            for step in job.get("steps", [])
        )
        for _, job in releases
    ), "a downstream job must assemble and publish the complete digest descriptor"

    retention = workflow["jobs"]["retention"]["steps"]
    assert all(
        step.get("with", {}).get("delete-only-untagged-versions") == "true"
        for step in retention
        if str(step.get("uses", "")).startswith("actions/delete-package-versions@")
    ), "tagged digest recovery records must not be pruned by a rolling version cap"
