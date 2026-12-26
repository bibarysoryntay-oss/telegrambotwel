FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY tasks_site/requirements.txt tasks_site/requirements.txt
RUN pip install --no-cache-dir -r tasks_site/requirements.txt
COPY tasks_site tasks_site
# Запуск от root только чтобы отдать себе диск; дальше процесс работает без его прав.
CMD ["python", "-m", "tasks_site"]
