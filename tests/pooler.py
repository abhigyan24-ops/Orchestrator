"""A stand-in for the connection pooler that Neon puts in front of PostgreSQL.

It works like PgBouncer in transaction mode. Its connections to PostgreSQL stay open when a client leaves, and every
transaction gets one that is free. It knows a prepared query by its text and never prepares the same text twice on one
connection. So a server that has just started meets the queries of the server before it, as they were prepared back then.
"""
import asyncio
import struct
from contextlib import asynccontextmanager
from typing import AsyncIterator
from urllib.parse import urlsplit

ASKS_FOR_ENCRYPTION = struct.pack("!I", 80877103)
ASKS_FOR_PASSWORD = (3, 5, 10, 11)                          # the steps of a login that the client has to answer
LAST_ANSWER = {b"H": b"TnE", b"S": b"Z", b"Q": b"Z"}        # what ends the answers to Flush, Sync and a plain query


async def _start(reader) -> bytes:
    size = await reader.readexactly(4)
    return size + await reader.readexactly(struct.unpack("!I", size)[0] - 4)


async def _read(reader) -> tuple[bytes, bytes]:
    kind, size = struct.unpack("!cI", await reader.readexactly(5))
    return kind, await reader.readexactly(size - 4)


def _message(kind: bytes, body: bytes = b"") -> bytes:
    return struct.pack("!cI", kind, len(body) + 4) + body


class _Connection:
    """One connection to PostgreSQL. It outlives the clients that use it."""

    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.names: dict[bytes, bytes] = {}                 # the text of a query -> its name on this connection

    async def log_in(self, start: bytes, reader, writer) -> None:
        """The client does it, so the pooler never needs to know a password."""
        self.writer.write(start)
        kind = b""
        while kind != b"Z":
            kind, body = await _read(self.reader)
            writer.write(_message(kind, body))
            if kind == b"R" and struct.unpack("!I", body[:4])[0] in ASKS_FOR_PASSWORD:
                self.writer.write(_message(*await _read(reader)))

    async def name(self, query: bytes) -> bytes:
        """What the query is called here. A new one is prepared first."""
        if query not in self.names:
            self.names[query] = b"query%d" % len(self.names)
            self.writer.write(_message(b"P", self.names[query] + b"\0" + query) + _message(b"H"))
            kind, body = await _read(self.reader)
            assert kind == b"1", body
        return self.names[query]

    async def transaction(self, kind: bytes, body: bytes, queries: dict[bytes, bytes], reader, writer) -> None:
        """Pass everything on, in both directions, until no transaction is open. `queries` holds the texts behind the client's own names."""
        while True:
            if kind == b"P" and body[0]:
                name, query = body.split(b"\0", 1)
                queries[name] = query
                await self.name(query)
                writer.write(_message(b"1"))                # "prepared", even if somebody else did it long ago
            elif kind == b"C" and body[0] == ord("S"):
                writer.write(_message(b"3"))                # "forgotten", but the next client may bring the same text
            else:
                if kind == b"B":
                    portal, name, values = body.split(b"\0", 2)
                    body = b"\0".join([portal, await self.name(queries[name]) if name else name, values])
                elif kind == b"D" and body[0] == ord("S") and body[1]:
                    body = b"S" + await self.name(queries[body[1:-1]]) + b"\0"
                self.writer.write(_message(kind, body))
            if kind in LAST_ANSWER:
                answer = b""
                while not answer or answer not in LAST_ANSWER[kind]:
                    answer, state = await _read(self.reader)
                    writer.write(_message(answer, state))
                if (answer, state) == (b"Z", b"I"):
                    return
            kind, body = await _read(reader)


@asynccontextmanager
async def pooler(database: str) -> AsyncIterator[str]:
    """The address of a pooler in front of the database with this address."""
    address, connections, free = urlsplit(database), [], []

    async def serve(reader, writer):
        try:
            start = await _start(reader)
            if start[4:] == ASKS_FOR_ENCRYPTION:
                writer.write(b"N")
                start = await _start(reader)
            new = _Connection(*await asyncio.open_connection(address.hostname, address.port or 5432))
            connections.append(new)
            await new.log_in(start, reader, writer)
            free.append(new)                                # one for each client, so a transaction never has to wait
            queries: dict[bytes, bytes] = {}
            while (first := await _read(reader))[0] != b"X":
                connection = max(free, key=lambda c: len(c.names))      # always the worst case: the one that remembers the most
                free.remove(connection)
                await connection.transaction(*first, queries, reader, writer)
                free.append(connection)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass                                            # the client is gone. A connection with an open transaction is not used again
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    login, port = address.netloc.rpartition("@")[0], server.sockets[0].getsockname()[1]
    try:
        yield address._replace(netloc=f"{login}@127.0.0.1:{port}").geturl()
    finally:
        server.close()
        for connection in connections:
            connection.writer.close()
