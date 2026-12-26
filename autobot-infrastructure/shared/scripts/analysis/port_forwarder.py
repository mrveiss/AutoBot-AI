#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Simple port forwarder for backend access"""

import ipaddress
import os
import socket
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

# Runs from any directory with no PYTHONPATH: the scripts directory holds the bootstrap that puts the
# repository root on the path for `autobot_shared` (#22566).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import repo_root_bootstrap  # noqa: E402,F401

from autobot_shared.ssot_config import config  # noqa: E402

# A loopback address of its own, so the forwarder can take the backend's port beside a local backend.
_LISTEN_HOST = "127.0.0.3"


def endpoints():
    """Listen host and port, target host and port: the ``FORWARD_*`` variables, else the backend's settings."""
    backend = urlsplit(config.backend_url)
    return (
        os.getenv("FORWARD_LISTEN_HOST", _LISTEN_HOST),
        int(os.getenv("FORWARD_LISTEN_PORT", backend.port)),
        os.getenv("FORWARD_TARGET_HOST", backend.hostname),
        int(os.getenv("FORWARD_TARGET_PORT", backend.port)),
    )


def _is_own_address(address):
    """Whether this machine holds ``address``."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((address, 0))
        except OSError:
            return False
    return True


def reaches_itself(listen_host, listen_port, target_host, target_port):
    """Whether the target is the forwarder's own listener: each connection would then open the next one."""
    if listen_port != target_port:
        return False
    listen, target = socket.gethostbyname(listen_host), socket.gethostbyname(target_host)
    return listen == target or (ipaddress.ip_address(listen).is_unspecified and _is_own_address(target))


def forward_connection(client_socket, target_host, target_port):
    """Forward data between client and target server"""
    try:
        server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_socket.connect((target_host, target_port))

        def forward_data(source, destination):
            while True:
                try:
                    data = source.recv(4096)
                    if not data:
                        break
                    destination.send(data)
                except Exception:
                    break

        # Start forwarding in both directions
        client_to_server = threading.Thread(target=forward_data, args=(client_socket, server_socket))
        server_to_client = threading.Thread(target=forward_data, args=(server_socket, client_socket))

        client_to_server.daemon = True
        server_to_client.daemon = True

        client_to_server.start()
        server_to_client.start()

        client_to_server.join()
        server_to_client.join()

    except Exception as e:
        print(f"Connection error: {e}")
    finally:
        client_socket.close()
        if "server_socket" in locals():
            server_socket.close()


def start_forwarder(listen_host, listen_port, target_host, target_port):
    """Start the port forwarder"""
    if reaches_itself(listen_host, listen_port, target_host, target_port):
        raise SystemExit(
            f"Refusing to forward {listen_host}:{listen_port} to itself: set FORWARD_LISTEN_HOST or FORWARD_LISTEN_PORT"
        )
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

    try:
        server.bind((listen_host, listen_port))
        server.listen(5)
        print(f"Port forwarder started: {listen_host}:{listen_port} -> {target_host}:{target_port}")

        while True:
            client_socket, addr = server.accept()
            print(f"Connection from {addr}")

            thread = threading.Thread(
                target=forward_connection,
                args=(client_socket, target_host, target_port),
            )
            thread.daemon = True
            thread.start()

    except KeyboardInterrupt:
        print("\nShutting down forwarder...")
    except Exception as e:
        print(f"Forwarder error: {e}")
    finally:
        server.close()


if __name__ == "__main__":
    start_forwarder(*endpoints())
