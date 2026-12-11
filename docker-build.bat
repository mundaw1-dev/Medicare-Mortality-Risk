docker --version
docker compose version
pause
docker compose build
docker compose run --rm pipeline
docker compose up -d app api
pause
docker compose logs -f api        # see what the worklist API is doing (Ctrl+C to stop watching)
docker compose ps                 # is each service running and healthy?
docker compose down               # stop everything (your data stays in the volumes)
pause