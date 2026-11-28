FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Kolkata

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system app \
    && useradd --system --gid app --create-home app

COPY nse_desk/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY --chown=app:app run_nse_desk.py sector_rotation.py /app/
COPY --chown=app:app nse_desk/app /app/nse_desk/app
RUN mkdir -p /app/nse_desk/data \
    && chown -R app:app /app/nse_desk

USER app

EXPOSE 8000

CMD ["python", "run_nse_desk.py"]
