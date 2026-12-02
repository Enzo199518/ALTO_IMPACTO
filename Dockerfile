FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
# La clave es solo para el build (collectstatic); en ejecución se usa la del .env.
RUN DJANGO_SECRET_KEY=solo-para-build python manage.py collectstatic --noinput \
    && useradd --create-home --uid 1000 appuser \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8023

# Un solo proceso: la lectura de S0019_DATA corre en un hilo del mismo proceso (alto/views.py).
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8023", "--workers", "1", "--threads", "8", "--timeout", "300"]
