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

2. **Deploy using production compose file**:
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
| `RequestHeader set X-Forwarded-Proto "https"` | iframe links are `https://` | can't be seen from outside until this stack is deployed: check `/generate_iframe` |
| no `LimitRequestBody` below the biggest model | uploads | no limit seen up to 4 GB |
| `ProxyTimeout` / `Timeout` of a few minutes | slow requests | over 66 s seen |

After changing `nginx/conf.d/`, reload it with `docker-compose exec nginx nginx -s reload`.

To follow live logs for the Flask container, run:

```bash
docker-compose logs -f flask
```

3. **Populate projects into MongoDB in Docker**:
   To scan the projects folder and populate MongoDB (with an optional `--owner <owner_id>`):
   ```bash
   ./fill_mongo_projects_docker.sh
   # or with a custom owner:
   ./fill_mongo_projects_docker.sh --owner <user_id>
   ```
