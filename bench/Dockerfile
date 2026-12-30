# The whole team for one task of the scoreboard: the server's code, its database, and what the tests of the tasks need.
FROM python:3.12-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends git postgresql \
 && rm -rf /var/lib/apt/lists/* \
 && ln -s /usr/lib/postgresql/*/bin/initdb /usr/lib/postgresql/*/bin/pg_ctl /usr/local/bin/
COPY --from=node:22-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:22-slim /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
WORKDIR /team
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd --create-home member
USER member
ENV DATABASE_URL=postgresql://member@127.0.0.1/postgres
CMD ["sh", "-c", "initdb -D /tmp/db -A trust >/tmp/db.log && pg_ctl -D /tmp/db -o '-c listen_addresses=127.0.0.1 -c unix_socket_directories=/tmp -c fsync=off' -l /tmp/db.log -w start >/dev/null && exec python bench/team.py"]
