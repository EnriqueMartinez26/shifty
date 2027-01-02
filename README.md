# Shifty

Shifty is a multi-tenant appointment management platform with a public booking
flow, a staff dashboard, and Mercado Pago payments.

## Repository

- `backend/`: FastAPI, SQLAlchemy, Alembic, Celery, and PostgreSQL.
- `frontend/`: React and TypeScript, organized into domain, application,
  infrastructure, and presentation layers.
- `docs/`: setup, architecture, operations, and product decisions.

## Local development

Use the [setup guide](docs/SETUP_GUIDE.md) for prerequisites and Windows-specific
instructions. Copy `.env.example` to `.env`, configure local-only credentials,
then follow the guide to build, migrate the fresh local database, and start the stack.
The local API and frontend are exposed on ports 8000 and 3000 respectively.
Do not commit `.env` or credentials.

## Maintenance

- [Contributing](CONTRIBUTING.md)
- [Security reporting](SECURITY.md)
- [Documentation index](docs/README.md)
- [Quality standards](docs/QUALITY_STANDARDS.md)
- [Deployment runbook](docs/DEPLOY_RUNBOOK.md) (operations reference)
