FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY sre_stl ./sre_stl
COPY packs ./packs
RUN uv sync --frozen --no-dev
ENV PATH="/srv/.venv/bin:$PATH"
# The service or job chooses its entry point with --command/--args.
CMD ["uvicorn", "sre_stl.gateway.app:app", "--host", "0.0.0.0", "--port", "8080"]
