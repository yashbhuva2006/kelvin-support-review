FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 appuser \
    && mkdir /data && chown appuser:appuser /data
COPY --chown=appuser:appuser supportdesk ./supportdesk
COPY --chown=appuser:appuser data ./data
COPY --chown=appuser:appuser run.py .
USER appuser
ENV SUPPORT_DB=/data/support.sqlite3 SUPPORT_HOST=0.0.0.0 PORT=5000
EXPOSE 5000
CMD ["python", "run.py", "serve"]
