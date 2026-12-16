# Stage 1: build the React + Vite frontend
FROM node:20-alpine AS frontend
WORKDIR /app/frontend

COPY frontend/package*.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build

# Stage 2: Python FastAPI backend + built frontend + prebuilt sample index
FROM python:3.12-slim
WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY api/ ./api/
COPY src/ ./src/
COPY scripts/build_all.py ./scripts/build_all.py
COPY data/arxiv_cs_sample.jsonl ./data/arxiv_cs_sample.jsonl
COPY data/embeddings/ ./data/embeddings/
COPY --from=frontend /app/frontend/dist ./frontend/dist

# Build the 1,000-paper demo index + filtered GloVe embeddings into /app/index, then drop the raw bundle
RUN python scripts/build_all.py && rm -rf /app/data/embeddings

EXPOSE 8000

# IMPORTANT: single worker only (in-memory Trie, ingestor, and index state)
CMD ["sh", "-c", "uvicorn api.main:app --host 0.0.0.0 --port ${PORT}"]
