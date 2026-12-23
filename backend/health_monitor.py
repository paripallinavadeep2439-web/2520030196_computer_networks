"""
Automatic Server Health Checking & Availability Monitoring service.

Polls all registered backend servers via HTTP health-check endpoints at regular
intervals, measures real response times, detects UP / WARNING / DOWN transitions,
logs failures and recoveries, and synchronizes the DNS load distribution pool.
"""

import json
import threading
import time
from typing import Any, Dict, List, Optional
import urllib.error
import urllib.request

from dns_manager import dns_manager
from models import ActivityLogModel, ServerModel


class HealthMonitor:
    """Background health checker for registered backend servers."""

    def __init__(
        self,
        check_interval: int = 5,
        request_timeout: float = 2.5,
        warning_threshold_ms: float = 800.0,
    ) -> None:
        self.check_interval = check_interval
        self.request_timeout = request_timeout
        self.warning_threshold_ms = warning_threshold_ms
        self._paused = False
        self._stop_event = threading.Event()
        self._check_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        """Start the background health monitoring loop."""
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, name="HealthMonitorThread", daemon=True
        )
        self._thread.start()
        ActivityLogModel.add(
            "MONITOR_STARTED",
            f"Automatic server health monitor started (interval: {self.check_interval}s).",
            "INFO",
        )

    def stop(self) -> None:
        """Signal the background monitoring loop to stop."""
        self._stop_event.set()

    def set_interval(self, seconds: int) -> None:
        """Update health check interval (clamped between 2 and 120 seconds)."""
        self.check_interval = max(2, min(120, int(seconds)))
        ActivityLogModel.add(
            "MONITOR_CONFIG",
            f"Health check interval updated to {self.check_interval}s.",
            "INFO",
        )

    def set_paused(self, paused: bool) -> None:
        """Pause or resume automatic periodic checks."""
        self._paused = bool(paused)
        state_str = "paused" if self._paused else "resumed"
        ActivityLogModel.add(
            "MONITOR_CONFIG",
            f"Automatic server health monitoring {state_str}.",
            "WARNING" if self._paused else "INFO",
        )

    def get_config(self) -> Dict[str, Any]:
        """Return current monitor runtime settings."""
        return {
            "running": self._thread is not None and self._thread.is_alive() and not self._paused,
            "paused": self._paused,
            "interval_seconds": self.check_interval,
            "timeout_seconds": self.request_timeout,
            "warning_threshold_ms": self.warning_threshold_ms,
        }

    def _run_loop(self) -> None:
        """Main daemon loop executing periodic checks."""
        # Perform an immediate initial check on startup
        self.check_all_servers()
        while not self._stop_event.is_set():
            # Sleep in 0.5s increments so interval updates/stops respond promptly
            elapsed = 0.0
            while elapsed < self.check_interval and not self._stop_event.is_set():
                time.sleep(0.5)
                elapsed += 0.5
            if self._stop_event.is_set():
                break
            if not self._paused:
                self.check_all_servers()

    def check_server(self, server: Dict[str, Any]) -> Dict[str, Any]:
        """
        Execute a real HTTP GET health check against a single server,
        update database status, log state transitions, and return the result.
        """
        endpoint = server.get("health_endpoint") or "/health"
        if not endpoint.startswith("/"):
            endpoint = "/" + endpoint
        url = f"http://{server['ip_address']}:{server['port']}{endpoint}"

        prev_status = server.get("status", "UNKNOWN")
        start = time.perf_counter()
        status_code: Optional[int] = None
        error_message: Optional[str] = None
        new_status = "DOWN"

        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "DNS-LB-HealthMonitor/1.0"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=self.request_timeout) as resp:
                status_code = resp.status
                body = resp.read().decode("utf-8", errors="ignore")
                elapsed_ms = (time.perf_counter() - start) * 1000.0

                if 200 <= status_code < 300:
                    # Check optional JSON status flag if returned by backend
                    try:
                        parsed = json.loads(body) if body else {}
                        if isinstance(parsed, dict) and str(parsed.get("status", "")).upper() == "DOWN":
                            new_status = "DOWN"
                            error_message = "Server reported unhealthy status in /health payload"
                        elif elapsed_ms >= self.warning_threshold_ms:
                            new_status = "WARNING"
                            error_message = f"High response latency ({elapsed_ms:.1f} ms)"
                        else:
                            new_status = "UP"
                    except ValueError:
                        new_status = (
                            "WARNING" if elapsed_ms >= self.warning_threshold_ms else "UP"
                        )
                else:
                    new_status = "DOWN"
                    error_message = f"Unexpected HTTP status {status_code}"
        except urllib.error.HTTPError as http_err:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            status_code = http_err.code
            new_status = "DOWN"
            error_message = f"HTTP {http_err.code}: {http_err.reason}"
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            new_status = "DOWN"
            error_message = str(exc)

        ServerModel.record_health_check(
            server_id=server["id"],
            server_name=server["server_name"],
            new_status=new_status,
            response_time=elapsed_ms,
            status_code=status_code,
            error_message=error_message,
        )

        # Detect and log availability state transitions
        label = f"{server['server_name']} ({server['ip_address']}:{server['port']})"
        pool_changed = False

        if new_status == "DOWN" and prev_status != "DOWN":
            ActivityLogModel.add(
                "SERVER_DOWN",
                f"{label} went DOWN ({error_message or 'unreachable'}). Removed from active load distribution & DNS pool.",
                "ERROR",
            )
            pool_changed = True
        elif new_status in ("UP", "WARNING") and prev_status == "DOWN":
            ActivityLogModel.add(
                "SERVER_RECOVERY",
                f"{label} RECOVERED and is now {new_status} ({elapsed_ms:.1f} ms). Re-added to active load distribution & DNS pool.",
                "SUCCESS",
            )
            pool_changed = True
        elif new_status in ("UP", "WARNING") and prev_status == "UNKNOWN":
            ActivityLogModel.add(
                "SERVER_UP",
                f"{label} is online ({new_status}, {elapsed_ms:.1f} ms). Added to active DNS pool.",
                "SUCCESS",
            )
            pool_changed = True
        elif new_status == "WARNING" and prev_status == "UP":
            ActivityLogModel.add(
                "SERVER_WARNING",
                f"{label} entered WARNING state due to high latency ({elapsed_ms:.1f} ms).",
                "WARNING",
            )
        elif new_status == "UP" and prev_status == "WARNING":
            ActivityLogModel.add(
                "SERVER_UP",
                f"{label} latency normalized ({elapsed_ms:.1f} ms); status returned to UP.",
                "SUCCESS",
            )

        return {
            "server_id": server["id"],
            "server_name": server["server_name"],
            "previous_status": prev_status,
            "status": new_status,
            "response_time": round(elapsed_ms, 2),
            "status_code": status_code,
            "error_message": error_message,
            "pool_changed": pool_changed,
        }

    def check_all_servers(self) -> List[Dict[str, Any]]:
        """Check all registered servers and synchronize DNS pool if any availability changed."""
        with self._check_lock:
            servers = ServerModel.list_all()
            results = []
            any_pool_change = False
            for server in servers:
                res = self.check_server(server)
                results.append(res)
                if res["pool_changed"]:
                    any_pool_change = True

            if any_pool_change:
                dns_manager.sync_dns_records(reason="Health status change detected")
            return results


health_monitor = HealthMonitor()
