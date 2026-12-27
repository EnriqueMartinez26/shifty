# Shifty - Setup & Development Guide

This guide explains how to set up the development environment for Shifty on Windows.

## 📋 Prerequisites

- **Python 3.14.6** (repository local pin; Docker and CI use Python 3.14.7)
- **Node.js 26.5.0**
- **npm 11.17.0**
- **uv 0.11.29**
- **PostgreSQL 16+**
- **Memurai** (Native Redis for Windows, for the host workflow)
- **Docker with Compose** (for the container workflow)

## 🔧 Backend Setup

1. **Environment Variables**:
   Copy `.env.example` to the repository root `.env` and configure local-only credentials. Compose requires `SECRET_KEY`, `FIELD_ENCRYPTION_KEY`, `POSTGRES_PASSWORD`, `APP_DB_PASSWORD`, and `RABBITMQ_DEFAULT_PASS`. Do not commit the file.
   ```bash
   cp .env.example .env
   ```

2. **Docker-first startup**:
   For a fresh local database, build the images, start the dependencies, apply migrations, and start the stack. Do not point this workflow at a shared or production database.
   ```bash
   docker compose build
   docker compose up -d --wait db redis_cache redis_state rabbitmq
   docker compose run --rm --no-deps backend alembic upgrade head
   docker compose up -d
   ```

3. **uv-first local backend workflow**:
   If you want to run the backend directly on the host, use `uv` from the `backend` directory.
   ```bash
   cd backend
   uv sync --frozen
   uv run python run_migrations.py
   uv run python main.py
   ```
   The API will be available at `http://localhost:8000`.

## 🎨 Frontend Setup

1. **Installation**:
   ```bash
   cd frontend
   npm ci
   ```

2. **Development Mode**:
   ```bash
   npm run dev
   ```
   The application will be available at `http://localhost:3000`.

   CI currently tests a Node.js 24.18.0/npm 11.16.0 compatibility lane alongside Node.js 26.5.0/npm 11.17.0. Check `.github/workflows/quality.yml` for the current versions.

## 🛠️ Common Commands

- **Run Tests**: `uv run --frozen --group dev pytest` inside the `backend` folder after `uv sync --frozen --group dev`.
- **Check Linting**: `npm run lint:strict` inside the `frontend` folder.
- **Build Frontend**: `npm run build`.

## ⚠️ Windows Specific Notes

- Always use `run_migrations.py` instead of `alembic upgrade head` to handle the `WinError 64` bug.
- Ensure Memurai service is running before starting the backend directly on Windows.
- Keep `.env` at the repository root so Docker and the `uv` workflow resolve the same configuration.
