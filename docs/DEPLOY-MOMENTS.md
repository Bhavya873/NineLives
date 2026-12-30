# Turning on sharing

Players who agree can send the AI the moments they crashed from ([the contract](contracts/play-moments.md), "Sharing"). That needs a second Railway service beside the game: `nl-moments`, with a volume. Until you set it up, the game is a plain static site and `/api/` answers 404.

You need the game service already deployed from this repo.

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
4. Under **Settings** → **Deploy**, set the health check path to `/api/health`.
5. Do **not** give `moments` a public domain or a TCP proxy. Only the game reaches it, over private networking.
6. Deploy. The log shows `moments: 0 stored; ...` and `moments: listening on port 8090`.

## 3. Point the game at it

On the **game** service, add one variable and redeploy:

| Variable | Value |
|---|---|
| `MOMENTS_UPSTREAM` | `${{moments.RAILWAY_PRIVATE_DOMAIN}}:${{moments.PORT}}` |

nginx then forwards `/api/` to the sharing server, limits how often each visitor can post (using the `X-Real-IP` header Railway's edge sets) and logs nothing under `/api/`. Keep the game service without a TCP proxy too, since that would skip the edge and let a caller set that header.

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
| Posts get 507 | the file holds `MOMENTS_MAX` lines; download it, then raise the limit or empty the file |

After a physics change the server keeps older moments but cannot check them. They still count towards `MOMENTS_MAX`, and the start-up log says how many there are.
