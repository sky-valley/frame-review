FROM docker.io/library/python:3.13-slim AS dependencies
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /bin/uv
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

FROM dependencies AS checks
ENV PATH=/app/.venv/bin:$PATH
COPY frame_review/ ./frame_review/
COPY tests/ ./tests/
RUN python -m unittest discover -s tests

FROM docker.io/library/python:3.13-slim
WORKDIR /app
ENV PATH=/app/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    FRAME_REVIEW_DATA=/data FASTMCP_HOME=/data/.fastmcp
COPY --from=checks /app/.venv /app/.venv
COPY --from=checks /app/frame_review /app/frame_review
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "frame_review.webapp:app", "--host", "0.0.0.0", "--port", "8080", "--no-proxy-headers", "--no-access-log", "--timeout-graceful-shutdown", "8"]
