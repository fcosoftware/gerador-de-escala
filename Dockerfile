# Gerador de Escala de Folga — imagem de produção (1 worker: estado em memória + trava)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ESCALA_HOST=0.0.0.0 \
    ESCALA_PORT=8000

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .
COPY escala ./escala
COPY static ./static
COPY templates ./templates

RUN mkdir -p /app/dados \
 && useradd --create-home --uid 10001 appuser \
 && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT','8000'), timeout=3)"

# Um único worker: a escala fica em memória compartilhada entre abas
# ESCALA_PROXY_IPS=* só se o edge reescrever X-Forwarded-For; padrão = proxy local
CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-${ESCALA_PORT:-8000}} --workers 1 --proxy-headers --forwarded-allow-ips=${ESCALA_PROXY_IPS:-127.0.0.1}"]
