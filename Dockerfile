FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
RUN adduser --disabled-password --gecos "" appuser
COPY requirements.lock /app/
RUN pip install --no-cache-dir -r requirements.lock
COPY . /app/
RUN python manage.py collectstatic --noinput
USER appuser

CMD ["gunicorn", "expense_platform.wsgi:application", "--bind", "0.0.0.0:8000"]
