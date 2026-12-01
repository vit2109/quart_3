# Repository Guidelines

## Project Structure

`main.py` starts the FastAPI app and serves the browser UI. Put HTTP handlers in `api/v1/endpoints/`, workflow logic in `application/use_cases/`, and entities and repository interfaces in `domain/`. Use `infrastructure/` for persistence, file storage, AI models, and knowledge indexing. Shared configuration lives in `core/`, and database migrations live in `alembic/versions/`. The frontend lives in `static/`, with its HTML, CSS, ES modules, and vendored Chart.js. Tests and their sample data live in `tests/` and `tests/data/`.

## Build, Test, and Development

- Copy `.env.example` to `.env` if you need local configuration. Use Python 3.14 and run `uv sync --extra dev` to install dependencies and test tools.
- Run `uv run python main.py` to serve the UI at `http://127.0.0.1:8001` with the example configuration. Run `docker compose up --build` for the containerized app on port 8000.
- For a Windows executable, run `uv sync --extra build`, `uv run python scripts/prepare_embedding_model.py`, then `uv run pyinstaller --noconfirm --clean quart.spec`. The output is `dist/SC-Reports.exe`.

## Coding Style

Use four spaces and `snake_case` for Python functions and modules, and `PascalCase` for classes. Follow the frontend's two-space indentation, `camelCase` functions, and kebab-case filenames such as `chart-options.js`. Reuse shared request and DOM helpers in `static/js/quart-core.js`.

## Testing

Run `uv run pytest -q` for the Python suite, which uses pytest and pytest-asyncio. Name tests `test_*.py` and `test_*` functions. Reuse fixtures from `tests/conftest.py` and isolate file writes with `tmp_path`. Name frontend tests `*.test.cjs` and run `node --experimental-vm-modules --test tests/frontend.test.cjs tests/knowledge-frontend.test.cjs`. Cover the behavior changed by the patch with a focused regression test.

## Commits and Pull Requests

Follow the history's short, descriptive commit subjects. Most recent subjects are in Russian, with some in English. In pull requests, summarize the behavior change, list tests run, link related issues when available, and include screenshots for visible UI changes. Keep `.env`, local models, uploads, and generated reports out of commits.
