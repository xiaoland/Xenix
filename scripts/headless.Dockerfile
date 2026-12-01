# syntax=docker/dockerfile:1
FROM python:3.14.2-slim-bookworm AS dependencies
WORKDIR /app
ENV PDM_CHECK_UPDATE=false
ARG XENIX_DEPENDENCY_GROUPS=headless
RUN python -m pip install --no-cache-dir "pdm==2.26.6" "hishel<2" "unearth<0.19" \
    && python -m venv /opt/xenix
COPY pyproject.toml pdm.lock ./
RUN pdm use -f /opt/xenix/bin/python \
    && pdm sync --prod -G "$XENIX_DEPENDENCY_GROUPS" --no-self
COPY src /app/src
COPY scripts/agent_skills.py /app/scripts/agent_skills.py
RUN /opt/xenix/bin/python scripts/agent_skills.py generate

FROM python:3.14.2-slim-bookworm
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --create-home xenix \
    && mkdir -p /var/lib/xenix \
    && chown xenix:xenix /var/lib/xenix
WORKDIR /app
COPY --from=dependencies /opt/xenix /opt/xenix
COPY --from=dependencies /app/src /app/src
ARG XENIX_ENTRY=xenix.headless
ENV PATH="/opt/xenix/bin:${PATH}" PYTHONPATH=/app/src PYTHONUNBUFFERED=1 \
    XENIX_APP_HOME=/var/lib/xenix XENIX_HEADLESS_ENTRY=$XENIX_ENTRY
USER xenix
EXPOSE 8787
VOLUME ["/var/lib/xenix"]
ENTRYPOINT ["sh", "-c", "exec python -m \"$XENIX_HEADLESS_ENTRY\" \"$@\"", "xenix-headless"]
CMD ["--host", "0.0.0.0", "--port", "8787"]
