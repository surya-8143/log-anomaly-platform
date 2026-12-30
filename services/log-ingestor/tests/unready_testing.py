"""Redpanda in its first moments, for the tests of its readers.

A new Redpanda makes the topic where readers' positions are kept only when the first one
asks for its own, and answers "not coordinator" until that topic is ready: some tenths of a
second, on a new installation. A test that waits for this moment hardly ever meets it, so
this relay stands between a reader and a real Redpanda and makes it happen every time.
"""

from __future__ import annotations

import socket
import threading
from types import TracebackType
from typing import Self

OFFSET_FETCH = 9  # Kafka's number for "how far has this group read?"
NOT_COORDINATOR = 16


class Unready:
    """Passes everything on, but answers the first `times` questions for a group's position
    with "not coordinator". `asked` counts all of them."""

    def __init__(self, brokers: str, times: int) -> None:
        host, port = brokers.removeprefix("PLAINTEXT://").rsplit(":", 1)
        self._broker = (host, int(port))
        self._times = times
        self._lock = threading.Lock()
        self._server = socket.create_server(("127.0.0.1", 0))
        self._sockets: list[socket.socket] = []
        self.asked = 0

    @property
    def brokers(self) -> str:
        return f"127.0.0.1:{self._server.getsockname()[1]}"

    def __enter__(self) -> Self:
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def __exit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        for one in [self._server, *self._sockets]:
            one.close()

    def _accept(self) -> None:
        while True:
            try:
                reader, _ = self._server.accept()
            except OSError:  # closed: the test is over
                return
            broker = socket.create_connection(self._broker)
            self._sockets += [reader, broker]
            answering = threading.Lock()
            for pump in (self._questions, self._answers):
                threading.Thread(target=pump, args=(reader, broker, answering), daemon=True).start()

    def _questions(
        self, reader: socket.socket, broker: socket.socket, answering: threading.Lock
    ) -> None:
        while (frame := _frame(reader)) is not None:
            if int.from_bytes(frame[:2]) == OFFSET_FETCH:
                with self._lock:
                    self.asked += 1
                    refuse = self.asked <= self._times
                if refuse:
                    refusal = _refusal(frame)
                    with answering:
                        reader.sendall(len(refusal).to_bytes(4) + refusal)
                    continue
            broker.sendall(len(frame).to_bytes(4) + frame)
        broker.close()

    def _answers(
        self, reader: socket.socket, broker: socket.socket, answering: threading.Lock
    ) -> None:
        # Redpanda tells its readers its own address: they must go on coming here.
        host = self._broker[0].encode()
        there = host + self._broker[1].to_bytes(4)
        here = host + int(self._server.getsockname()[1]).to_bytes(4)
        while (frame := _frame(broker)) is not None:
            with answering:
                reader.sendall(len(frame).to_bytes(4) + frame.replace(there, here))
        reader.close()


def _refusal(question: bytes) -> bytes:
    """The answer to an OffsetFetch, in version 8 and 9 of Kafka's protocol: the question's
    number, and for its one group no partitions but the error."""
    version = int.from_bytes(question[2:4])
    if version not in (8, 9):
        raise NotImplementedError(f"OffsetFetch version {version}: write its answer here")
    # After the number: the client's name with its length, no tags, then the groups. Lists
    # and names start with their length plus one, in one byte while they are short.
    group = question[8 + 2 + int.from_bytes(question[8:10]) + 1 :]
    assert group[0] == 1 + 1, "one group was expected"
    name = group[1 : 1 + group[1]]
    no_tags, no_wait, no_topics = b"\0", bytes(4), b"\1"
    answer = name + no_topics + NOT_COORDINATOR.to_bytes(2) + no_tags
    return question[4:8] + no_tags + no_wait + group[:1] + answer + no_tags


def _frame(source: socket.socket) -> bytes | None:
    """One whole message, without its length; None once the connection has ended."""
    size = _exactly(source, 4)
    return None if size is None else _exactly(source, int.from_bytes(size))


def _exactly(source: socket.socket, size: int) -> bytes | None:
    data = b""
    while len(data) < size:
        try:
            part = source.recv(size - len(data))
        except OSError:
            return None
        if not part:
            return None
        data += part
    return data
