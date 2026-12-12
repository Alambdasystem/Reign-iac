FROM tailscale/tailscale:v1.104.7 AS tailscale

FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 REIGN_VAULT_DIR=/var/data/reign-vault
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home reign
COPY --from=tailscale /usr/local/bin/tailscale /usr/local/bin/tailscaled /usr/local/bin/
COPY reign/__init__.py reign/core_entrypoint.py reign/tailscale_runtime.py reign/testing_node.py /app/reign/
ENTRYPOINT ["python", "-m", "reign.core_entrypoint"]
CMD ["python", "-m", "reign.tailscale_runtime", "python", "-m", "reign.testing_node"]
