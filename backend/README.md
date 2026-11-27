# Nexoro backend

FastAPI service (API + future AI runtime). Python 3.12, managed with [uv](https://docs.astral.sh/uv/).

```bash
uv sync                                   # create .venv and install locked dependencies
uv run uvicorn app.main:app --reload --port 8000
uv run pytest                             # tests
python tools/registry_check.py             # after changing REVISIONS or migration registration (needs NEXORO_IT_PG_BIN)
uv run ruff check . ; uv run ruff format --check .   # lint + format check
uv run mypy                               # type check
```

Configuration comes from environment variables (or a local `.env` copied from `.env.example`).
Never commit `.env`.
