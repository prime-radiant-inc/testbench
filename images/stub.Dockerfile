# A stand-in agent and provider for testing runs without a real CLI or model.
# Build context is the images directory.
FROM python:3.12-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1001 agent \
    && useradd --uid 1001 --gid 1001 --create-home agent \
    && git config --system user.name "Eval Agent" \
    && git config --system user.email "eval@example.invalid"
COPY --chmod=755 stub-agent.py /usr/local/bin/stub-agent
COPY --chmod=755 stub-upstream.py /usr/local/bin/stub-upstream
USER agent
