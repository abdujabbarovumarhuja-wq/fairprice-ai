# --- 1) Сборка Xaridor-приложения (Vite). Результат — frontend/consumer-app/dist, раздаётся API по адресу /app/
FROM node:20-slim AS web
WORKDIR /src/frontend/consumer-app
COPY frontend/consumer-app/package.json frontend/consumer-app/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/consumer-app/ ./
# общий код портала магазинов лежит в frontend/shared (импорты ../../../shared/...)
COPY frontend/shared /src/frontend/shared
# моки подключаются через alias @mocks (../../backend/mocks/synthetic)
COPY backend/mocks/synthetic /src/backend/mocks/synthetic
# приложение лежит в /app/, API — на том же сайте (пустой VITE_API_URL = тот же адрес)
ENV VITE_BASE=/app/ VITE_API_URL=
RUN npm run build

# --- 1b) Сборка кабинета инспектора A3 (Vite). Результат — frontend/inspector/dist, раздаётся API по адресу /regulator/
FROM node:20-slim AS inspector-web
WORKDIR /src/frontend/inspector
COPY frontend/inspector/package.json frontend/inspector/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/inspector/ ./
COPY frontend/shared /src/frontend/shared
RUN npm run build

# --- 2) API (FastAPI). Базовый образ прежний: он уже работает на сервере (pango для PDF ставим ниже).
FROM mcr.microsoft.com/playwright/python:v1.47.0-jammy

WORKDIR /app
# pango + шрифты для WeasyPrint (PDF-протокол); DejaVu поддерживает oʻ/gʻ
RUN apt-get update && apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
COPY --from=web /src/frontend/consumer-app/dist /app/frontend/consumer-app/dist
COPY --from=inspector-web /src/frontend/inspector/dist /app/frontend/inspector/dist

ENV PYTHONUNBUFFERED=1
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/health', timeout=4).status == 200 else 1)"
CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
