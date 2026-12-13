FROM python:3.12-slim AS runtime

WORKDIR /app

ENV HERMES_MODEL=deepseek-v4.1-flash \
    HERMES_BASE_URL=https://api-ai.mai.ru/v1 \
    HERMES_REASONING_EFFORT=low

COPY pyproject.toml .
RUN pip install --no-cache-dir "setuptools>=75" wheel
# Install Backend and the Hermes adapter together so pip checks their shared dependencies.
RUN pip install --no-cache-dir --no-build-isolation ".[hermes]" && pip check

RUN useradd --uid 10001 --create-home hermes \
    && install -d -o hermes -g hermes /home/hermes/.hermes /run/mai-acp /run/mai-egress /run/mai-mcp /workspace

FROM runtime AS hermes
# Keep the shipped profile independent of the writable Hermes state volume.
COPY hermes-profile /opt/hermes-profile
COPY app/chat_links.py /opt/hermes-profile/plugins/model-providers/custom/chat_links.py
COPY app/__init__.py app/hermes_isolation.py app/safe_acp.py ./app/

FROM runtime AS hermes-egress
COPY app/__init__.py app/hermes_egress.py ./app/

FROM runtime AS backend
COPY app ./app
COPY alembic ./alembic
COPY fixtures ./fixtures
COPY alembic.ini .

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
