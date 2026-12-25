# Where a coding tool works. It sees one copy of a repository and nothing else of the computer.
FROM node:22-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates python3 python3-pytest \
 && rm -rf /var/lib/apt/lists/*
# One package per tool, with a fixed version. "none" leaves the image without a tool.
ARG TOOL_PACKAGE=none
RUN [ "$TOOL_PACKAGE" = none ] || (npm install -g "$TOOL_PACKAGE" && npm cache clean --force)
RUN mkdir -p /work /home/node/keep && chown node:node /work /home/node/keep
USER node
WORKDIR /work
