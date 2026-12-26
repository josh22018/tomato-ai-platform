# Deploying to one VM

Needs an Ubuntu VM (2 vCPU, 4 GB RAM), ports 22, 80 and 443 open, and a domain whose A record points to the VM. Set the
DNS record first: Caddy needs it to get the HTTPS certificate.

## First time

```bash
# 1. Docker, from its official install script. Then log out and in again.
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER

# 2. The code. The repository is private, so sign in to GitHub first.
sudo apt-get update && sudo apt-get install -y gh
gh auth login
gh repo clone josh22018/tomato-ai-platform && cd tomato-ai-platform

# 3. Settings
scripts/create_env.sh
nano .env
```

Set these in `.env`:

| Name | Value |
|---|---|
| `SITE_ADDRESS` | Your domain, without `https://` |
| `GROQ_API_KEY`, `GEMINI_API_KEY` | Your keys. Set a spending cap in both provider consoles too |
| `EVAL_HOOKS_ENABLED` | `true`, because the judges need the two eval endpoints |
| `USD_TO_INR` | Today's exchange rate |
| `EVAL_TEAMS_BUDGET_INR` | Monthly limit for all eval teams together. The default is 2000 |

```bash
# 4. Start
docker compose up -d --build --wait gateway control_plane worker agent mcp_server caddy
```

Never use `docker-compose.test.yml` here: it replaces the real providers with a fake one.

## Check it

On your laptop, in the project folder. `ADMIN_PASSWORD` is the one from the VM's `.env`.

```bash
ADMIN_PASSWORD=... uv run python -m scripts.check_live https://your-domain
```

Every line should say PASS. One exception is fine: `gemini-2.5-flash-lite` may fail, because Google restricts it. Then
remove it from the routes in `/admin/teams`, to save a failed call.

## Connect an AI assistant (optional)

The MCP server answers questions such as "which team spent the most yesterday?". `MCP_API_KEY` is in the VM's `.env`.
For Claude Code:

```bash
claude mcp add --transport http tomato https://your-domain/mcp --header "Authorization: Bearer YOUR_MCP_API_KEY"
```

## Update

```bash
scripts/backup.sh
git pull
docker compose up -d --build --wait gateway control_plane worker agent mcp_server caddy
```

Migrations run by themselves. While the gateway restarts, Caddy holds new requests for up to 15 seconds.

## Backups

`scripts/backup.sh` saves the database to `backups/` and keeps the newest 7 files. To run it every night at 3:00, add
this line with `crontab -e`:

```
0 3 * * * $HOME/tomato-ai-platform/scripts/backup.sh >> $HOME/backup.log 2>&1
```

The files are on the same VM, so copy one to your laptop now and then. They do not contain the `.env` file or the
budget counters in Redis.

To restore, which **replaces the current data**:

```bash
docker compose stop gateway control_plane worker agent mcp_server
docker compose exec -T postgres pg_restore -U tomato -d tomato --clean --if-exists --single-transaction < backups/FILE.dump
docker compose up -d --wait gateway control_plane worker agent mcp_server caddy
```

## If something is wrong

| Problem | Look at |
|---|---|
| No HTTPS certificate | `docker compose logs caddy`. Usually the DNS record is wrong or port 80 is closed |
| Requests fail | `docker compose logs gateway`, or the request's fallback chain in `/admin` |
| The agent says "today's message limit" too early | Its limit counts messages by IP address. Restart it to reset: `docker compose restart agent` |
| No new traces | `docker compose logs worker` |
| Undo an update | `git checkout <old commit>`, then start again. If the update had a migration, restore the backup too |
