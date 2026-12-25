# Where a coding tool works. It sees one copy of a repository and nothing else of the computer.
FROM node:22-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates curl unzip python3 python3-pytest \
 && rm -rf /var/lib/apt/lists/*
ENV PATH="/home/node/.local/bin:${PATH}"
# A tool comes from npm, with a fixed version, or from the installer of its maker. "none" leaves that out.
ARG TOOL_PACKAGE=none
RUN [ "$TOOL_PACKAGE" = none ] || (npm install -g "$TOOL_PACKAGE" && npm cache clean --force)
RUN mkdir -p /work /home/node/keep && chown node:node /work /home/node/keep
USER node
ARG TOOL_INSTALL=true
RUN bash -o pipefail -c "$TOOL_INSTALL"
WORKDIR /work
