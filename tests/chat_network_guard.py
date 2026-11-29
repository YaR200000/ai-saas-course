"""Python-socket test guard; narrowly permit only internal asyncio socketpairs."""
from contextlib import contextmanager
import socket
from types import SimpleNamespace
from unittest.mock import patch


@contextmanager
def network_guard():
    observed = SimpleNamespace(attempts=0)
    original_connect = socket.socket.connect

    def block(*args, **kwargs):
        observed.attempts += 1
        raise AssertionError("Unexpected networking in offline chat test")

    def pair(family=None, type=socket.SOCK_STREAM, proto=0):
        assert family in (None, socket.AF_INET) and type == socket.SOCK_STREAM and proto == 0
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        connection = None
        accepted = None
        try:
            listener.settimeout(1)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            connection = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            connection.settimeout(1)
            original_connect(connection, listener.getsockname())
            accepted, _ = listener.accept()
            connection.settimeout(None)
            accepted.settimeout(None)
            return accepted, connection
        except BaseException:
            if connection:
                connection.close()
            if accepted:
                accepted.close()
            raise
        finally:
            listener.close()

    with patch.object(socket, "socketpair", pair), \
            patch.object(socket, "create_connection", block), \
            patch.object(socket, "getaddrinfo", block), \
            patch.object(socket, "gethostbyname", block), \
            patch.object(socket.socket, "connect", block), \
            patch.object(socket.socket, "connect_ex", block), \
            patch.object(socket.socket, "sendto", block):
        yield observed
