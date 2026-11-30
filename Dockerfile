FROM python:3.15-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
# Migrations are baked into the image; the init container applies them.
COPY migrations/ ./migrations/

# Run as a non-root user; the app never writes to disk, so it needs no volumes.
RUN useradd --create-home appuser
USER appuser

EXPOSE 8000

# One worker per Pod: scaling is done by Kubernetes, not by Uvicorn.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
