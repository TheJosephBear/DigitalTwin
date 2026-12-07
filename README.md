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
