FROM python:3.13-slim

# Runs as this user, not root. docker-compose.yml sets the IDs from APP_UID / APP_GID in .env. The bind-mounted
# code/projects folder must belong to it: `docker-compose exec --user root flask chown -R app:app /app/code/projects`
# once (README, server setup step 2).
ARG APP_UID=1000
ARG APP_GID=1000
RUN groupadd --gid ${APP_GID} app && useradd --uid ${APP_UID} --gid app --create-home --shell /usr/sbin/nologin app

WORKDIR /app

# Install netcat for the wait-for-it script
RUN apt-get update && apt-get install -y --no-install-recommends netcat-traditional && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements.txt
RUN pip install --no-cache-dir --upgrade pip && pip install --no-cache-dir -r requirements.txt

COPY . .

# Add a wait script to your Flask app
COPY wait-for-it.sh /usr/local/bin/wait-for-it.sh
RUN chmod +x /usr/local/bin/wait-for-it.sh

WORKDIR /app/code

# Writable without a bind mount too (tests, a bare `docker run`); compose mounts the host folder over it
RUN mkdir -p projects && chown app:app projects

USER app

# python:slim has no curl or wget
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/healthz', timeout=4)"]

# 4 processes x 16 threads: a slow model download holds one thread, not a whole worker, so pages and API calls
# don't queue behind downloads. --timeout is how long a worker may go silent before it is restarted.
# No gunicorn access log: it would only see nginx's address; Flask logs each request with the visitor's (LOG_REQUESTS).
CMD ["gunicorn", \
     "-w", "4", \
     "--threads", "16", \
     "--timeout", "120", \
     "-b", "0.0.0.0:5000", \
     "--error-logfile", "-", \
     "--log-level", "info", \
     "--capture-output", \
     "App:app"]
# CMD ["sh", "-c", "wait-for-it.sh mongodb:27017 -- gunicorn -w 4 -b 0.0.0.0:5000 app:app"]
# CMD ["flask", "run", "--host=0.0.0.0", "--port=5000", "--debug"]