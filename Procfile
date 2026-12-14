web: uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips=${ESCALA_PROXY_IPS:-127.0.0.1}
