# Contributing

Read the [setup guide](docs/SETUP_GUIDE.md) and
[quality standards](docs/QUALITY_STANDARDS.md) before making changes. Keep
changes focused and include tests for behavioral changes. Preserve tenant
isolation, authorization, and payment invariants.

## Local checks

From `backend/`:

```sh
uv sync --frozen --group dev
uv run --frozen --group dev pytest
```

From `frontend/`:

```sh
npm ci
npm run check
npm test
npm run build
```

Use the repository's normal hooks and CI. Report any checks that could not be
run in the pull request; do not treat a local pass as a substitute for CI.
See [decisions](docs/DECISIONES.md) for recorded product decisions.
