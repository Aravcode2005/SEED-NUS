# IF/GO: MCP server (Streamable HTTP at /mcp) + JSON API + web UI, one process.
#   docker build -t ifgo .
#   docker run -p 8000:8000 -e PORT=8000 -e IFGO_ALLOWED_HOSTS='*' -v ifgo-data:/data ifgo

# 1) Build the web UI (optional for MCP, nice for the jury).
FROM node:22-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# 2) Python runtime.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PORT=8000 IFGO_DB=/data/ifgo.db IFGO_SCENARIO=empty
WORKDIR /app
COPY pyproject.toml README.md ./
COPY ifgo/ ifgo/
RUN pip install --no-cache-dir . && mkdir -p /data
COPY --from=ui /ui/dist frontend/dist
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz', timeout=2)"
CMD ["python", "-m", "ifgo.web"]
