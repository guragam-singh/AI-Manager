FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    git nodejs npm curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install public coding CLIs so they are available on PATH
RUN npm install -g @openai/codex opencode-ai \
    && npm cache clean --force

WORKDIR /app
COPY . .

RUN pip install --no-cache-dir . \
    && mkdir -p /app/data \
    && git config --global user.name "AI-Manager" \
    && git config --global user.email "ai-manager@example.com"

ENV AI_MANAGER_DATA_DIR=/app/data

EXPOSE 8000
CMD ["sh", "-c", "uvicorn ai_manager.server:app --host 0.0.0.0 --port ${PORT:-8000}"]
