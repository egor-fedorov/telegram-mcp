"""Loopback socket policy shared by HTTP serving and the token rotation probe."""

import os
import socket

HOST = "127.0.0.1"


def bind_loopback(sock: socket.socket, port: int) -> None:
    if os.name == "posix":
        # Permit a restart while closed connections are in TIME_WAIT. Never share a listener.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    elif hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    sock.bind((HOST, port))
