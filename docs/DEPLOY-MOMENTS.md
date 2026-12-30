# Turning on sharing

Players who agree can send the AI the moments they crashed from ([the contract](contracts/play-moments.md), "Sharing"). That needs a second Railway service beside the game: `nl-moments`, with a volume. Until you set it up, the game is a plain static site and `/api/` answers 404.

You need the game service already deployed from this repo.

| Service | Dockerfile path | Health check path | Restart policy |
|---|---|---|---|
| game | `Dockerfile` (found on its own: set no variable) | `/healthz` | On Failure |
| `moments` | `deploy/moments.Dockerfile` (`RAILWAY_DOCKERFILE_PATH`) | `/api/health` | On Failure |

The health check path and restart policy are under each service's **Settings** → **Deploy**.

## First: move the game service off `railway.json`

The repo used to hold a `railway.json` with the game's settings. It is gone, because Railway reads a root `railway.json` for every service built from the repo, over the dashboard's values, so `moments` would have built a second copy of the game. Railway also [stops reading such files on 2027-01-01](https://docs.railway.com/infrastructure-as-code#migrating-from-config-as-code).

Do this in order, **before** the commit without the file reaches the branch Railway deploys:

1. On the game service, under **Settings** → **Deploy**, set the health check path to `/healthz` and the restart policy to On Failure.
2. In the service settings, if a **Config File** path is set, clear it. Neither step starts a deployment.
3. Now push or merge the commit that removes `railway.json`, and deploy it.

In the wrong order, Railway's docs say:

- With a Config File path still set and the file gone, the build reports that the config file was not found.
- With no path set and the file deleted before the settings are entered, the next deploy drops the file's settings (here the health check and restart policy). Enter them and deploy again.

Do this before adding `moments`, so that it never sees the file.

## 1. Make a token

The token is what lets you, and only you, download the moments. On your machine:

```bash
openssl rand -hex 32
```

Keep it in a password manager. Do not commit it or paste it into an issue.

## 2. Add the service

In the Railway project that runs the game, in the same environment:

1. **Create** → **GitHub Repo** → this repository. Name the service `moments`.
2. Under **Variables**, add:

   | Variable | Value |
   |---|---|
   | `RAILWAY_DOCKERFILE_PATH` | `deploy/moments.Dockerfile` |
   | `MOMENTS_TOKEN` | the token from step 1 (at least 32 characters) |
   | `PORT` | `8090` |
   | `RAILWAY_RUN_UID` | `0` |
   | `MOMENTS_MAX` | optional; the most moments kept, 10000 if unset |

   `MOMENTS_FILE` is already `/data/moments.jsonl` in the image. Railway mounts volumes as root, so `RAILWAY_RUN_UID=0` lets the container hand `/data` to its own user before it starts; the server itself never runs as root.
3. Attach a **volume** to `moments` with the mount path `/data`. Without it, every redeploy loses the moments.
4. Under **Settings** → **Deploy**, set the health check path to `/api/health` and the restart policy to On Failure.
5. Do **not** give `moments` a public domain or a TCP proxy. Only the game reaches it, over private networking.
6. Deploy. The log shows `moments: 0 stored; ...` and `moments: listening on port 8090`.

## 3. Point the game at it

On the **game** service, add one variable and redeploy:

| Variable | Value |
|---|---|
| `MOMENTS_UPSTREAM` | `${{moments.RAILWAY_PRIVATE_DOMAIN}}:${{moments.PORT}}` |

nginx then forwards `/api/` to the sharing server, limits how often each visitor can post (using the `X-Real-IP` header Railway's edge sets) and logs nothing under `/api/`.

**What the privacy promise does not cover:** Railway's own edge sits in front of the game service and keeps request logs of its own. The game and the sharing server neither write nor control them, so "no address is stored" is true of this code, not of Railway. Keep the game service without a TCP proxy too, since that would skip the edge and let a caller set that header.

## 4. Check it

```bash
export MOMENTS_TOKEN=...   # from your password manager
deploy/smoke.sh https://<your-game>.up.railway.app on
```

This stores nothing. To download what players have shared:

```bash
printf 'header = "Authorization: Bearer %s"\n' "$MOMENTS_TOKEN" \
  | curl -sS -K - https://<your-game>.up.railway.app/api/moments
```

The token goes in through stdin, so it does not show in the process list.

## Turn it off

Delete `MOMENTS_UPSTREAM` from the game service and redeploy. `/api/` answers 404 again and the game hides the sharing choice. The `moments` service and its volume keep the data; stop or delete them when you have downloaded it (deleting the volume deletes the moments).

## Change the token

Set a new `MOMENTS_TOKEN` on `moments` and redeploy it. The old token stops working at once.

## When something is wrong

| What you see | Likely cause |
|---|---|
| `/api/health` is 404 | `MOMENTS_UPSTREAM` is unset, or not `host:port` (the game's log then says `/api/ is off`) |
| `/api/health` is 502 or 504 | `moments` is down, the name is wrong, or `PORT` differs |
| `moments` exits with `MOMENTS_TOKEN ...` | the token is missing or under 32 characters |
| `moments` exits with `moments file ...: Permission denied` | `RAILWAY_RUN_UID=0` is missing |
| Posts get 507 | the file holds `MOMENTS_MAX` lines: see below |

### A full or flooded store

The server only keeps moments that are valid, useful and new, but one person can make many of those on purpose and fill the store in hours. Signs: posts answer 507, or `moments`' log shows far more `stored one moment` lines than you have players.

**Look at it** with the download command from step 4: `... | wc -l` counts the lines, and saving the output to a file lets you read them. Moments that differ only by small steps in one or two numbers were made by a script.

**Empty it safely**, in this order (you need the [Railway CLI](https://docs.railway.com/cli/ssh) with an SSH key registered):

1. Save a copy: the download command from step 4, with `> moments-backup.jsonl` after it.
2. Delete `MOMENTS_UPSTREAM` from the game service and redeploy, so nothing new arrives.
3. `railway ssh --service moments`, then in that shell `: > /data/moments.jsonl`. To keep some moments, copy the good lines of your copy back instead.
4. Restart `moments`. Do not skip this: the running server still counts the old lines. The log then shows `moments: 0 stored`.
5. Set `MOMENTS_UPSTREAM` again and redeploy the game.

After a physics change the server keeps older moments but cannot check them. They still count towards `MOMENTS_MAX`, and the start-up log says how many there are.
