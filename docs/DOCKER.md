# Running in Docker

One image runs the whole project in three ways: the **pipeline** (an Update: build
the data, train, score), the **Streamlit app** and the **care team worklist API**.
It works the same on Windows (Docker Desktop), macOS and Linux, with no Python
install.

## What you need

- Docker Desktop (Windows, macOS) or Docker Engine with the compose plugin (Linux).
- A `.env` file in the project folder with an access key for the worklist:

  ```
  API_KEY=choose-a-long-random-string
  ```

- Source files. By default the prepared 1,000-patient extract in
  `data_1000/2023-2025_omop54_remapped/` is used (see `prep/README.md`). To use
  another folder, add a line to `.env`, for example
  `SOURCE_FOLDER=./data_100000/2023-2025_omop54_remapped`. Always name one
  folder of files, not `data_1000` or `data_100000` themselves: they hold several
  versions of the same patients, and the pipeline stops if it sees them twice.

## First run

From the project folder:

```
docker compose build                  # build the image (a few minutes, once)
docker compose run --rm pipeline      # an Update: Bronze, Silver, Gold, model, scores
docker compose up -d app api          # start the app and the worklist
```

Then open:

| Address | What |
|---|---|
| http://localhost:8501 | Streamlit app (pipeline, data check, results, patients) |
| http://localhost:8000 | Care team worklist (paste the API_KEY) |
| http://localhost:8000/docs | API documentation |

The **Update risk scores** button in the app also works: it runs the same pipeline
inside the app's container. After an Update, press **Reload model** on the
worklist page.

## Everyday commands

| Task | Command |
|---|---|
| Run an Update | `docker compose run --rm pipeline` |
| See logs | `docker compose logs -f app api` |
| Stop | `docker compose down` |
| Rebuild after changing code or requirements.txt | `docker compose build && docker compose up -d app api` |
| Run the tests | `docker compose run --rm pipeline python -m pytest` |
| Promote a model version | `docker compose run --rm pipeline python model_store.py promote 3` |

## Where things are kept

Nothing is stored in the image. Everything that persists is in named Docker
volumes, so it survives `docker compose down` and image rebuilds:

| Volume | Holds |
|---|---|
| `data` | Bronze, Silver and Gold databases, reports, logs, run history, **worklist.db** |
| `mlflow` | MLflow runs and the model registry (champion / challenger) |
| `mlruns` | The saved model files |

The source files are mounted read-only from your folder (`SOURCE_FOLDER`).

The Docker setup has its own data and model registry, separate from the Windows
`.venv` setup in `data\`, `mlflow.db` and `mlruns\`. The two don't share models
or the worklist.

**Back up the worklist** (the care team's decisions):

```
docker compose cp api:/app/data/worklist.db ./worklist-backup.db
```

`docker compose down -v` deletes the volumes, including the worklist. Don't use
`-v` unless you mean to start again from nothing.

## Security

- Both ports are published on **127.0.0.1 only**, so only this computer can reach
  them. The Streamlit app has no sign-in and shows patient-level data, so keep it
  that way unless you put it behind a sign-in proxy.
- `.env` is passed to the containers at run time and is never copied into the
  image (see `.dockerignore`).
- The containers run as an ordinary user, not root.

## Plain-English explanations (Ollama)

The worklist's **Explain in plain English** uses Ollama on the host computer, at
`http://host.docker.internal:11434`. On Windows and macOS (Docker Desktop) this works
with Ollama's defaults. On Linux, start Ollama listening on all interfaces
(`OLLAMA_HOST=0.0.0.0 ollama serve`). Pick the model with `OLLAMA_MODEL=` in `.env`.
Without Ollama, standard wording is shown instead.

## Troubleshooting

| Problem | Fix |
|---|---|
| `env file .env not found` | Create `.env` with an `API_KEY=` line (see above). |
| Worklist says the API key isn't configured | Add `API_KEY=` to `.env`, then `docker compose up -d api`. |
| `Source folder not found at /sources` | `SOURCE_FOLDER` points at a folder that doesn't exist. |
| `pipeline.sh: $'\r': command not found` | Git converted the script to Windows line endings. `.gitattributes` prevents this for new clones; for an existing one run `git rm --cached -r . && git reset --hard`. |
| App or worklist shows no scores | Run `docker compose run --rm pipeline` first. |
