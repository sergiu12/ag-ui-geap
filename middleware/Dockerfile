FROM python:3.12-slim

WORKDIR /app

ARG EXTRAS="firestore,gcs"

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN if [ -n "$EXTRAS" ]; then \
      pip install --no-cache-dir ".[$EXTRAS]"; \
    else \
      pip install --no-cache-dir .; \
    fi

ENV PORT=8080
EXPOSE 8080

CMD ["sh", "-c", "uvicorn ag_ui_geap.app:create_app --factory --host 0.0.0.0 --port ${PORT}"]
