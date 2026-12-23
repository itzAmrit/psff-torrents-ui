# psff-torrents-ui

Standalone torrent control UI extracted from `tsff-ui`.

This repo contains the static fallback torrent frontend. It is meant to sit in front of qBittorrent plus the TSFF sync agent.

This repo is the source of truth for the custom torrent UI served at `torrents.paidshitforfree.com/fallback/`.

## What this app needs

- qBittorrent Web API under `/api/v2/...`
- TSFF GCS sync agent under `/api/gcs-sync/...`
- Writable downloads surface under `/__downloads__/...`

The UI uses all of those directly from the browser, so the reverse proxy on the same host must expose them.

## Telegram audiobook status

The Telegram audiobooks panel reads aggregate sync status through a local
read-only proxy. It refreshes every 30 seconds while expanded and visible.
The proxy requires a read-only status token at
`/run/secrets/telegram-status-token`. Derive it on the API VM using
HMAC-SHA256 with the Telegram control token as the key and
`telegram-status-v1` as the message, encoded as lowercase hex. Provision the
derived value privately on the torrents VM and mount it read-only. Never send
the control token to the browser or torrents UI. The API must support
`GET /telegram/audiobooks/status`. Missing configuration displays Unavailable.

The production `/api/v2/...` path is served by the bundled control plane. It
keeps the browser-compatible qBittorrent API, aggregates torrent state from
the Europe, Asia, and US nodes, and routes actions to the node that owns each
torrent hash. qBittorrent configuration remains local to each node; the
control plane is the shared source of routing state.

## yt-dlp downloads

The UI image includes a small local worker around the `yt-dlp` CLI. It accepts
downloads at `POST /yt-dlp/download`, writes them beneath the mounted
`/srv/downloads` directory, and exposes live jobs at `GET /yt-dlp/jobs/`.
Individual jobs support `GET` and `DELETE` at `/yt-dlp/jobs/:id`.

## transfer.it downloads

The same worker also accepts public transfer.it links at
`POST /transfer-it/download`. The worker uses transfer.it's MEGA-backed API
client (including encrypted streaming and optional transfer passwords), writes
the transfer temporarily beneath `/srv/downloads`, requests a bucket sync from
the local sync agent, and removes only the successfully synced files. If the
bucket sync is disabled or fails, the files are kept on the VM and the job is
marked failed for manual recovery. If a healthy sync simply takes longer than
the foreground wait, the job remains in `syncing` and continues monitoring in
the background; it is only marked complete after remote verification and VM
cleanup. The destination picker still chooses the folder inside the
bucket-backed `/downloads` tree.

The browser polls the jobs endpoint every two seconds and shows percentage,
speed, ETA, destination, completion or failure state, and a cancel action.

## Torrent file imports

Uploaded `.torrent` files are paused by default. This prevents qBittorrent from
fetching missing pieces from peers when the matching payload is being restored
from GCS or verified on the VM. After the local files are present and verified,
resume the torrent from the UI. The upload form has an explicit
`Start uploaded torrents immediately` option for a genuinely new torrent that
should download from peers; magnet-link imports keep their normal behavior.

## Run the UI only

```bash
docker build -t psff-torrents-ui .
docker run --rm -p 8080:80 psff-torrents-ui
```

That serves the frontend, but most actions will fail until the backend routes exist.

## Backend wiring

Use [`backend-example.nginx.conf`](./backend-example.nginx.conf) as the starting point for a host that should expose:

- the torrent UI at `/`
- qBittorrent at `/api/`
- the GCS sync agent at `/api/gcs-sync/`
- downloads/file operations at `/__downloads__/`

Replace:

- `http://qbittorrent:8080` with your qBittorrent upstream
- `http://127.0.0.1:9099` with your sync-agent upstream if different
- `/srv/downloads/` with your actual downloads path

## Quick docker-compose

```bash
docker compose -f docker-compose.example.yml up --build -d
```

## Docker Artifact

The production UI is packaged as its own Docker image:

```bash
europe-west1-docker.pkg.dev/images-512519/psff-images/psff-torrents-ui:<tag>
```

The container serves static assets on port `80`. On the VM, nginx stays responsible for exposing `/`, `/api/`, `/api/gcs-sync/`, and `/__downloads__/`.

## Deployment

Primary flow:

1. push to `main`
2. Cloud Build builds `us-central1-docker.pkg.dev/$PROJECT_ID/psff-images/psff-torrents-ui`
3. Cloud Build pushes:
   - `latest`
   - `sha-<shortSha>`
4. Cloud Build publishes a deploy request to the `psff-gitops-deploys` Pub/Sub topic
5. the `psff-gitops` Pub/Sub deploy trigger updates `versions.torrents-ui.env`
6. `psff-gitops` deploys the new tag onto `tsff-ui-vm`

Cloud Build config:

- [cloudbuild.yaml](/Users/null/Downloads/Codes/live/psff-torrents-ui/cloudbuild.yaml)

GitHub Actions is manual fallback only via:

- [.github/workflows/cloud-build-handoff.yml](/Users/null/Downloads/Codes/live/psff-torrents-ui/.github/workflows/cloud-build-handoff.yml)
