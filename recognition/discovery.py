"""Tiny UDP discovery responder used by the Android companion application."""

import json
import logging
import os
import socket
import threading

from common.server_identity import get_server_identity

logger = logging.getLogger(__name__)

DISCOVERY_PORT = 47777
DISCOVERY_REQUEST = b"UAV_INSIGHT_DISCOVER_V1"
_started = False
_start_lock = threading.Lock()


def _local_ip_for(peer):
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(peer)
        return probe.getsockname()[0]
    finally:
        probe.close()


def _serve():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", DISCOVERY_PORT))
    except OSError:
        logger.warning("Companion discovery UDP port %s is unavailable", DISCOVERY_PORT)
        sock.close()
        return

    logger.info("Companion discovery is listening on UDP %s", DISCOVERY_PORT)
    while True:
        try:
            data, address = sock.recvfrom(1024)
            if data.strip() != DISCOVERY_REQUEST:
                continue
            host = _local_ip_for(address)
            port = int(os.environ.get("UAV_HTTP_PORT", "8000"))
            identity = get_server_identity()
            response = json.dumps({
                "service": "uav-insight",
                "version": 1,
                "name": identity["server_name"],
                "server_id": identity["server_id"],
                "base_url": f"http://{host}:{port}",
            }).encode("utf-8")
            sock.sendto(response, address)
        except OSError:
            logger.exception("Companion discovery responder failed")


def start_discovery_service():
    global _started
    if os.environ.get("UAV_DISABLE_DISCOVERY") == "1":
        return
    with _start_lock:
        if _started:
            return
        _started = True
        threading.Thread(target=_serve, name="uav-companion-discovery", daemon=True).start()
