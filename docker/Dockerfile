FROM python:3.11-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH" HOME=/tmp
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-cache
COPY . .
# The app needs to write only its data and its cache.
RUN useradd --no-create-home app && mkdir -p data .cache && chown app data .cache
USER app
EXPOSE 8501
CMD ["streamlit", "run", "ui/app.py", "--server.address=0.0.0.0", "--server.port=8501"]
