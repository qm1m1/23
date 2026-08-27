"""Persistent workstation identity used to prevent LAN device cross-binding."""

import json
import secrets
import socket
import threading
import uuid
from pathlib import Path

from django.conf import settings


_lock = threading.Lock()
_cached = None
_PAIRING_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _identity_file():
    return Path(settings.DATA_DIR) / "server_identity.json"


def _new_identity():
    raw = "".join(secrets.choice(_PAIRING_ALPHABET) for _ in range(8))
    return {
        "server_id": str(uuid.uuid4()),
        "server_name": socket.gethostname(),
        "pairing_code": f"{raw[:4]}-{raw[4:]}",
    }


def get_server_identity():
    """Return a stable identity, creating it atomically on first use."""
    global _cached
    with _lock:
        if _cached is not None:
            return dict(_cached)
        path = _identity_file()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("server_id") and data.get("pairing_code"):
                _cached = data
                return dict(_cached)
        except (OSError, ValueError, TypeError):
            pass

        data = _new_identity()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
        _cached = data
        return dict(_cached)


def pairing_code_matches(value):
    expected = get_server_identity()["pairing_code"].replace("-", "").upper()
    supplied = str(value or "").replace("-", "").replace(" ", "").upper()
    return bool(supplied) and secrets.compare_digest(expected, supplied)
