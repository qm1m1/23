"""Keep the Windows workstation joined to the controller's fixed hotspot.

The first connection attempt happens during application startup.  This small
background worker handles the normal field case where the workstation starts
before the controller hotspot is enabled, or the hotspot disappears briefly
during a battery swap.  It intentionally never blocks the web server.
"""

import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

_started = False
_start_lock = threading.Lock()


def _watch() -> None:
    # Avoid a tight loop: netsh may scan for networks and can take a few
    # seconds on some Wi-Fi chipsets.
    retry_seconds = max(5, int(os.environ.get("UAV_HOTSPOT_RETRY_SECONDS", "10")))
    while True:
        try:
            from connect_hotspot import connect_hotspot, hotspot_status

            status = hotspot_status()
            if not status.get("connected"):
                result = connect_hotspot()
                if result.get("ok"):
                    logger.info("Controller hotspot is connected: %s", result.get("ssid"))
                else:
                    # This is expected while the remote controller is off, so
                    # do not turn it into a noisy error in the delivery log.
                    logger.info("Waiting for controller hotspot: %s", result.get("error", "not ready"))
        except Exception as exc:  # pragma: no cover - platform/driver dependent
            logger.warning("Controller hotspot watchdog check failed: %s", exc)
        time.sleep(retry_seconds)


def start_hotspot_watchdog() -> None:
    """Start exactly one non-blocking watchdog on supported Windows builds."""
    global _started
    if os.name != "nt" or os.environ.get("UAV_DISABLE_HOTSPOT_WATCHDOG") == "1":
        return
    with _start_lock:
        if _started:
            return
        _started = True
        threading.Thread(target=_watch, name="uav-hotspot-watchdog", daemon=True).start()
