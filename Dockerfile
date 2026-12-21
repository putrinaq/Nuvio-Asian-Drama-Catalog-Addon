FROM python:3.12-slim

# Optional for the addon: lets it skip logos too dark to read.
RUN pip install --no-cache-dir "Pillow==11.*"

WORKDIR /app
COPY drama_addon.py logo.jpg ./
COPY web ./web

# Saved details live in /data. The addon doesn't run as root.
RUN useradd --system --no-create-home addon && mkdir /data && chown addon /data
USER addon
VOLUME /data

ENV LISTEN_HOST=0.0.0.0 LISTEN_PORT=5341 STATE_DIRECTORY=/data
EXPOSE 5341
HEALTHCHECK --interval=1m --timeout=5s --start-period=10s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5341/drama/manifest.json', timeout=4)"]
CMD ["python", "-I", "drama_addon.py"]
