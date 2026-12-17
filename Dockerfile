FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY proxmox_bot ./proxmox_bot

# servers.toml and labels.csv are mounted, never baked into the image; secrets come from --env-file:
#   docker run -d --env-file .env -e SERVERS_FILE=/data/servers.toml -e LABELS_CSV=/data/labels.csv \
#              -v "$(pwd)/data:/data" proxmox-bot
CMD ["python", "-m", "proxmox_bot"]
