# yt-dlp ko Python 3.11+ aur Node 22+ chahiye (purane versions par YouTube nahi chalta)
FROM node:22-bullseye-slim AS node
FROM python:3.11-slim

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    git \
    curl \
    fonts-dejavu-core \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# glibc ke multiple memory arenas Python threads mein 100+ MB bekaar le lete hain
ENV MALLOC_ARENA_MAX=2

WORKDIR /app
COPY . /app/

RUN pip install --no-cache-dir -U pip \
    && pip install --no-cache-dir -r requirements.txt

# Har start par yt-dlp update (YouTube roz badalta hai) aur versions Logs mein dikhao.
# Bot sirf Aditya package ke through chalta hai — folder ke bina start nahi hoga
CMD ["sh", "-c", "pip install -q -U 'yt-dlp[default]' || true; echo \"node: $(node --version) | yt-dlp: $(python3 -c 'import yt_dlp.version as v; print(v.__version__)')\"; python3 -m Aditya"]
