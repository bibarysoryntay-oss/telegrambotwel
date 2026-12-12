FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY welcome_scout ./welcome_scout
COPY welcome_responder ./welcome_responder
COPY business_profile.md replies.yaml faq.md ./

# Не от root. Папку data на сервере update.sh отдаёт пользователю 1000.
RUN useradd --uid 1000 --create-home bot && mkdir -p /app/data && chown bot:bot /app/data
USER bot

EXPOSE 8080
CMD ["python", "-m", "welcome_responder"]
