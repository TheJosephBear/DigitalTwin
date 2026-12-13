# Digital twin - Server
This repository contains the Flask server that powers the main functionality of the Digital Twin project. The server is responsible for hosting Unity builds and providing API endpoints for data management.

## Running the application locally
Run the start scripts `run.bat`, `run.ps1` or `run.sh`, depending on your shell.
Or you can run the App.py in Visual Studio Code or type the following command in your terminal:
```bash
cd DigitalTwinWebsite/code
python App.py --local
```

The application expects `.env.local` file like in `env.example`.

### Running the Docker stack locally
To run the same nginx → flask → mongodb stack as the server, at http://127.0.0.1:8050:
```bash
docker compose --env-file .env.local-docker up -d --build
```
`.env.local-docker` holds the `.env.local` values with these changes:
- `MONGO_URI` points at the `mongodb` service with the root login (`mongodb://<user>:<password>@mongodb:27017/`).
- `MONGO_DATA_DIR=./data/mongodb-local` gives this stack its own database folder. MongoDB creates the users from the
  env file only when that folder is empty.
- `EDITOR_BUILD_DIR` is the Unity project's WebGL build folder, e.g. `F:/Programming/DigitalTwin-UnityProjectEditor/EditorBuild`.
  If `static/Unity/EditorBuild` is a junction or symlink to that folder, containers can't follow it (they only see the
  mounted folders), so compose mounts the build folder itself over that path.
- `NETDATA_HOST_ROOT_MOUNT=./netdata:/host/root:ro`: Docker Desktop can't mount the root of its Linux VM, which the
  `netdata` service mounts on the server for the disk space charts; this puts a stand-in folder there. Netdata then
  shows Docker Desktop's VM, not Windows (see [Monitoring](#monitoring)). Its dashboard listens inside that VM, so
  http://localhost:19999 opens in Windows only with Docker Desktop's host networking on (Settings → Resources →
  Network).

## Links to associated projects
[Digital twin - client](https://github.com/TheJosephBear/DigitalTwin-Client) <br>-
[Digital twin - editor](https://github.com/TheJosephBear/DigitalTwin-UnityProjectEditor) <br>
[Digital twin - viewer](https://github.com/TheJosephBear/DigitalTwin-UnityProjectViewer) <br>

## Production Deployment

### 1. Upload changes to server (Git-FTP)
To upload changed files to the server:
```bash
git ftp push
```
> **Note**: For initial upload/setup, run `git ftp init` (or `git ftp catchup` if files already exist on the server).

### 2. Server setup & Docker
1. **Create `.env` file** in the project root:
   ```bash
   MONGO_USERNAME='username'
   MONGO_PASSWORD='password'
   MONGO_DBNAME='digitalTwin'
   MONGO_URI=mongodb://${MONGO_USERNAME}:${MONGO_PASSWORD}@mongodb:27017/
   SECRET_KEY='secret'
   LOG_LEVEL='INFO'
   ```

2. **Let the Flask container write the projects folder**. Flask doesn't run as root but as `APP_UID`:`APP_GID`
   from `.env` (1000:1000 if unset), and the bind-mounted `DigitalTwinWebsite/code/projects` must belong to that user.
   Set them to your own account on the server, so the project files are yours on the host too: you can then delete,
   back up and restore them without sudo. Add the output of `id -u` and `id -g` to `.env`:
   ```bash
   APP_UID=1001
   APP_GID=1001
   ```
   The IDs are built into the image, so a change takes effect with `docker-compose up --build -d` (step 3).
   Then hand the folder to that user, through a root shell in the running container (no sudo needed;
   `app` is the container's user, with the IDs it was built with):
   ```bash
   docker-compose exec --user root flask chown -R app:app /app/code/projects
   ```
   Run it again whenever files in the folder end up owned by someone else (e.g. unpacked as root): creating or saving
   a project then fails with `Permission denied` in the Flask log.

3. **Deploy using production compose file**:
   ```bash
   docker-compose up --build -d
   ```
   Note: `.env` file is implicit, for specifying use `--env-file .env`

   **docker-compose 1.29.2 on the server can't recreate containers.** With Docker Engine 25 or newer it stops the old
   container, then fails with `KeyError: 'ContainerConfig'` and leaves the service down (the stopped container
   renamed to `<id>_digitaltwin_<service>_1`). It does this for every container whose image or settings changed.
   Remove the container first, then start it; one service at a time keeps the others running:
   ```bash
   docker-compose rm -sf <service>
   docker-compose up -d --build --no-deps <service>
   ```
   After a failed `up`, `docker rm <id>_digitaltwin_<service>_1` and the two commands above bring it back. The data
   of MongoDB is in `data/mongodb` and survives this. Docker Compose v2 (`docker compose`: the
   `docker-compose-plugin` package from Docker's repository, `docker-compose-v2` from Ubuntu's) doesn't have the bug.

To only refresh the Flask container without touching MongoDB, run:

```bash
docker-compose rm -fs flask
docker-compose up -d --build --no-deps flask
```

The stack is `nginx` → `flask` → `mongodb`. The VPS-wide web server (Apache 2.4, TLS) proxies the domain to
`127.0.0.1:8050`, which is the `nginx` service: it serves the WebGL build and the project files itself and passes
everything else to Flask (config in `nginx/conf.d/`).

What the Apache vhost needs (tested from outside on 2026-12-04):

| Setting | Why | Live |
| --- | --- | --- |
| `ProxyPreserveHost On` | links Flask generates use the domain | set |
| X-Forwarded-For (mod_proxy adds it unless `ProxyAddHeaders Off`) | client address in the logs | default |
| X-Forwarded-Proto | not needed: our nginx assumes `https` when it's missing, since Apache redirects http to https | not sent |
| no `LimitRequestBody` below the biggest model | uploads | no limit seen up to 4 GB |
| `ProxyTimeout` / `Timeout` of a few minutes | slow requests | over 66 s seen |

After changing `nginx/conf.d/`, reload it with `docker-compose exec nginx nginx -s reload`.

To follow live logs for the Flask container, run:

```bash
docker-compose logs -f flask
```

4. **Populate projects into MongoDB in Docker**:
   To scan the projects folder and populate MongoDB (with an optional `--owner <owner_id>`):
   ```bash
   ./fill_mongo_projects_docker.sh
   # or with a custom owner:
   ./fill_mongo_projects_docker.sh --owner <user_id>
   ```

5. **Back up and restore**. The data is in two places: MongoDB (users, project records, surveys) and the files in
   `DigitalTwinWebsite/code/projects` (models, images, saves). The backup script writes both into
   `backups/<date_time>/` (`mongo.archive.gz` from `mongodump`, `projects.tar.gz`). The stack must be running.
   ```bash
   ./backup_mongo_docker.sh                  # add --no-projects for the database only
   ./restore_mongo_docker.sh backups/2026-12-06_191403              # database only
   ./restore_mongo_docker.sh backups/2026-12-06_191403 --projects   # and the project files
   ```
   The restore checks the archive first, then asks before it replaces each collection in the backup
   (`mongorestore --drop`); `--yes` skips the question. Project files with the same name are overwritten, other files
   are kept. On Windows use the `.ps1` or `.bat` versions (`-EnvFile`, `-NoProjects`, `-Projects`, `-Yes`); for the
   local Docker stack pass `--env-file .env.local-docker` / `-EnvFile .env.local-docker`. `backups/` is git-ignored:
   copy backups off the server as well.

## Logs

The Docker stack keeps its logs in day files on the host, in `logs/` next to `docker-compose.yml` (git-ignored):

| File | Written by | What's in it |
| --- | --- | --- |
| `logs/nginx/access-YYYY-MM-DD.log` | nginx | every request, including the WebGL build and the project files nginx sends itself |
| `logs/flask/app-YYYY-MM-DD.log` | Flask, gunicorn | the requests Flask answers, security events, errors with tracebacks, worker restarts |

The day is in UTC. The `logs` service creates the folders, hands them to the users that write them (`APP_UID`:`APP_GID`
for Flask, 101:101 for nginx's workers) and deletes files not written for `LOG_RETENTION_DAYS` days (default 30),
once an hour (`logs-cleanup.sh`). That is the retention to state in the privacy policy. The files nginx creates
belong to user 101: read them as yourself, delete them with sudo or let the `logs` service do it.

`docker-compose logs -f flask` (or `nginx`, `mongodb`) shows the same lines live. Docker keeps that copy only as a
short buffer: at most `LOG_MAX_FILE` files of `LOG_MAX_SIZE` per container (default 3 x 10 MB), the oldest deleted
when they are full. A change to it takes effect for recreated containers (`docker-compose up -d`).

What is logged about visitors is chosen in `.env`; the defaults (set in `docker-compose.yml`) keep everything but the
debugging detail. Before release, turn off what isn't needed and describe the rest in the privacy policy.

| Variable | Default | What it keeps |
| --- | --- | --- |
| `LOG_CLIENT_IP` | `full` | the visitor's IP address in Flask's lines: `full`, `masked` (last part zeroed: `1.2.3.0`, IPv6 `/48`) or `off` |
| `LOG_REQUESTS` | `1` | one line per request Flask answers: method, path, status, time taken |
| `LOG_QUERY_STRING` | `1` | the query string in those lines (`?project_name=...`) |
| `LOG_USER_AGENT` | `1` | the browser's User-Agent in those lines |
| `LOG_USER_ID` | `1` | the logged-in user's ID in request lines and security events |
| `LOG_USERNAMES` | `1` | the login name typed at login and registration, also when the login fails |
| `LOG_SECURITY_EVENTS` | `1` | `security event=...` lines: logins, registrations, logouts, refused access (401/403), session cookies that don't verify (another server's, edited or expired: deleted with the response), invalid parameters, changes to projects, survey uploads and downloads |
| `LOG_DEBUG_DATA` | `0` | extra detail for debugging: form values of a project edit, uploaded file names, the user's project list |
| `LOG_TRACEBACKS` | `1` | the full traceback of errors the services catch |
| `LOG_RETENTION_DAYS` | `30` | how many days the day files in `logs/` are kept |
| `LOG_MAX_SIZE`, `LOG_MAX_FILE` | `10m`, `3` | the buffer behind `docker-compose logs` (above) |

`0` turns a setting off. Run without Docker (`python App.py --local`), Flask logs only to the console, with every
setting on unless `.env.local` says otherwise; set `LOG_DIR` there to get day files too. nginx's format is chosen at
the two `access_log` lines in `nginx/conf.d/default.conf`: `full`, `masked` or `noip`, the same choice as
`LOG_CLIENT_IP`. Both logs give each request an ID (`rid=` in nginx's line, `[...]` at the start of Flask's lines), so
the lines of one request can be matched. Passwords, session cookies and uploaded file contents are never logged.

## Monitoring

The `netdata` service ([Netdata](https://learn.netdata.cloud/)) samples the server every second:

- CPU, memory, disk and network of the whole server, and of each container (`flask`, `nginx`, `mongodb`)
- nginx's requests from `logs/nginx`: requests per second, status codes, response times (`netdata/go.d/web_log.conf`)
- MongoDB's operations, connections and memory, once `NETDATA_MONGO_URI` is set (below)

It runs on the host network and listens on `127.0.0.1:19999` only, so the dashboard isn't reachable from outside.
Open it through an SSH tunnel from your own computer, then browse to http://localhost:19999:
```bash
ssh -L 19999:127.0.0.1:19999 <user>@<server>
```
Netdata offers a Netdata Cloud sign-in: choose "Skip and use the dashboard anonymously". Without an account, the
Metrics tab (all the charts) and Alerts work; Live and Logs ask to connect the agent to Netdata Cloud, and we don't
need them (Logs reads the systemd journal, not `logs/`).

Its settings are in `netdata/` (mounted read-only; `docker-compose restart netdata` after a change). Netdata keeps the
samples on disk in three resolutions: every second for 14 days, every minute for about 3 months, every hour for a
year, at most about 1.5 GiB together (`netdata/netdata.conf`, in Docker volumes `netdata-lib` and `netdata-cache`). It
uses about 100-250 MB of RAM and a few percent of one CPU core. It keeps no visitor data: from the nginx log it
keeps only counts. Anonymous usage statistics to Netdata are off (`DO_NOT_TRACK`).

The nginx charts read the access log in the format of `nginx/conf.d/default.conf`: if you change that format, change
the pattern in `netdata/go.d/web_log.conf` too.

**MongoDB charts.** Netdata needs a MongoDB user that can only read the server's statistics. Once:

1. Add its password to `.env`, letters and digits only since it goes into a URI:
   ```bash
   echo "NETDATA_MONGO_PASSWORD=$(openssl rand -hex 24)" >> .env
   ```
2. Create the user. The command reads `.env` in a subshell for the password; the root login comes from the `mongodb`
   container's own environment (for the local stack, put `.env.local-docker` in both places and add
   `--env-file .env.local-docker` after `docker-compose`):
   ```bash
   (set -a; . ./.env; set +a; docker-compose exec -T -e NETDATA_MONGO_PASSWORD="$NETDATA_MONGO_PASSWORD" mongodb sh -c 'mongosh -u "$MONGO_INITDB_ROOT_USERNAME" -p "$MONGO_INITDB_ROOT_PASSWORD" --quiet --eval "db.getSiblingDB(\"admin\").createUser({user: \"netdata\", pwd: process.env.NETDATA_MONGO_PASSWORD, roles: [{role: \"clusterMonitor\", db: \"admin\"}]})"')
   ```
   It prints `{ ok: 1 }`. To change the password later, change it in `.env` and run the same command with
   `updateUser(\"netdata\", {pwd: process.env.NETDATA_MONGO_PASSWORD})` in place of `createUser(...)`, then step 3.
3. Recreate the service, which builds its connection from the password (removed first: see the docker-compose 1.29.2
   note in "Server setup & Docker"):
   ```bash
   docker-compose rm -sf netdata
   docker-compose up -d --no-deps netdata
   ```
   The MongoDB charts appear within a minute: Netdata tries again every 30 s while the user is missing.

**Load tests.** Run Locust (`loadtest/`) from another computer than the server, or its own CPU use shows up in the
charts. The charts every second show short spikes that a test's averages hide; pick the test's time range at the top
of the dashboard.
