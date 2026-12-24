FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY migrations ./migrations
COPY wsgi.py .

RUN useradd --create-home appuser && mkdir -p /app/instance && chown appuser /app/instance
USER appuser

# Last, so a new commit does not reinstall the unchanged dependencies above.
ARG SOURCE_COMMIT=uncommitted
LABEL org.opencontainers.image.revision=$SOURCE_COMMIT

EXPOSE 8000
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "3", "--preload", "--access-logfile", "-", "wsgi:app"]
