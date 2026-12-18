FROM openclaw-sandbox@sha256:cc1ccaf8acc36904bf62587103c8b6f9a024ec1b2911ac60a57b099bccd698cb
WORKDIR /opt/equipment
COPY *.py DATABASE_SCHEMA.sql ./
COPY --chown=1000:1000 framework/ ./framework/
COPY static/ ./static/
COPY --chown=1000:1000 container-data/ /data/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 1000:1000
ENTRYPOINT ["python3", "-B", "/opt/equipment/app.py"]
