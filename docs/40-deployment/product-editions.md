# Build and Run the Xenix Editions

Each target in `release.toml` is built from one Git revision. The Windows editions share the PyInstaller and Velopack recipes and select separate desktop entries. Headless uses a Linux amd64 image with the shared analysis dependencies and HTTP server.

```sh
pdm run build-edition self-hosted
pdm run build-edition consumer
pdm run build-edition headless --export-image
```

The build defaults to `HEAD`. Commit changes first or select another Git revision using `--ref`. Each result goes under `dist/editions/<edition>/<commit-prefix>`, or an empty directory specified with `--output`. `build.json` reports the exact source commit, version, platform and image tag where applicable. The Build Xenix editions workflow can build any target independently and retain its artifacts without publishing them.

## Desktop builds

Use Windows with the pinned Python, PDM and .NET SDK. When available, the build reuses the validated Windows OCR catalog and archive in `dist/knowledge-ocr` or the directory passed with `--ocr-dir`. The Windows packaging scripts run the established packaged smoke before creating each installer. The existing signed-off self-hosted publication procedure remains [Windows Distribution](windows-distribution.md).

The self-hosted target retains its install ID, update channel and default data home. The consumer target uses `dev.lanzhijiang.xenix.consumer`, `win-x64-consumer-stable` and `XenixConsumer` for those identities. To build the consumer desktop against its deployed API, set `XENIX_CONSUMER_API_URL` to its HTTPS origin and `XENIX_CONSUMER_UPDATE_FEED` to its own stable feed. The fallback API origin is `http://127.0.0.1:8788` for local development. Those variables are public connection settings. Configure the [consumer backend](../../backend/README.md) to hold model and payment credentials.

For source development, `pdm run dev` starts the self-hosted workbench and `pdm run consumer` starts the consumer workbench. Use different `XENIX_APP_HOME` values when running them side by side. Account login is required again after closing the consumer desktop. Sessions, datasets and analysis results stay on the device.

## Headless

Install the Headless dependency group with `pdm sync --prod -G headless` and use `pdm run headless` for local development. Set a random `XENIX_HEADLESS_TOKEN` of at least 24 bytes. HTTP API docs are at `/docs`. Protected calls under `/v1` take the token in the `Authorization: Bearer ...` header.

```sh
docker load -i dist/editions/headless/<commit-prefix>/xenix-headless.tar.gz
docker run --name xenix-headless --env-file .env.headless -p 127.0.0.1:8787:8787 \
  -v xenix-headless-data:/var/lib/xenix xenix-headless:<version>-<commit-prefix>
```

Use a separate persistent volume for each workspace. The service opens one SQLite workspace and allows one server process per data directory. Bind mounts must be writable by container UID 10001. Terminate TLS at the reverse proxy when exposing it remotely. Configure its model provider with the existing `config/ai_settings.json` format under the data directory. The Linux image supports the shared analysis runtime. The separately built Windows OCR runtime has no Linux build in this workflow.

Create a project or conversation under `/v1`. Upload raw CSV, Parquet or Excel bytes to `POST /v1/datasets?filename=sales.csv` and pass returned dataset IDs when posting a conversation turn. Keep the same caller-generated `submission_id` when retrying the same turn. Retrieve saved results through conversation, job and artifact endpoints.
