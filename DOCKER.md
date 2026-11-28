# Docker deployment

This image runs the NSE paper-trading web app. It does not connect to a broker or place real orders. The SQLite database is stored in a named Docker volume so it survives container replacement.

## Build and run locally (PowerShell)

1. Copy the sample environment file and edit `.env`:

   ```powershell
   Copy-Item .env.example .env
   ```

   Set `DOCKERHUB_USERNAME` and replace `TRADINGVIEW_WEBHOOK_SECRET` with a strong random value. For example, generate one with:

   ```powershell
   python -c "import secrets; print(secrets.token_hex(32))"
   ```

2. Build and start the app:

   ```powershell
   docker compose up --build -d
   docker compose ps
   docker compose logs -f paper-trader
   ```

3. Open `http://localhost:8000`.

The published port is bound to localhost by default. Keep it that way unless you put the app behind an authenticated HTTPS reverse proxy; the app's dashboard and several operational endpoints do not currently require user login.

## Push the image to Docker Hub

After setting `DOCKERHUB_USERNAME` in `.env`, sign in and push:

```powershell
docker login
docker compose build
docker compose push
```

On the server, provide the same `compose.yaml` and a server-side `.env` with a strong webhook secret, then run:

```powershell
docker compose pull
docker compose up -d
```

Back up the `paper_trader_data` volume regularly. `docker compose down` preserves it; do not use `docker compose down -v` unless you intend to delete the database.
