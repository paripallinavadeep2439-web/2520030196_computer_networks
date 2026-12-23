"""
Round Robin Load Distribution engine.

Distributes incoming requests strictly among healthy servers (UP or WARNING),
skips DOWN servers, executes real HTTP requests against the chosen backend,
handles live failover if a backend drops mid-request, and tracks statistics.
"""

import json
import threading
import time
from typing import Any, Dict, List, Optional
import urllib.error
import urllib.request

from dns_manager import dns_manager
from models import ActivityLogModel, DnsConfigModel, RequestModel, ServerModel


class RoundRobinLoadBalancer:
    """Thread-safe Round Robin load distributor with automatic failover."""

    def __init__(self, forward_timeout: float = 3.0) -> None:
        self._lock = threading.Lock()
        self._index = 0
        self._forward_timeout = forward_timeout

    def _select_next_from_list(self, healthy_servers: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Select the next healthy server using Round Robin rotation."""
        with self._lock:
            server = healthy_servers[self._index % len(healthy_servers)]
            self._index = (self._index + 1) % 1000000
            return server

    def get_pool_snapshot(self) -> Dict[str, Any]:
        """Return healthy active servers, excluded down servers, and predicted next target."""
        all_servers = ServerModel.list_all()
        healthy = [s for s in all_servers if s["status"] in ("UP", "WARNING")]
        excluded = [s for s in all_servers if s["status"] not in ("UP", "WARNING")]
        next_target = None
        if healthy:
            with self._lock:
                next_target = healthy[self._index % len(healthy)]
        return {
            "healthy_servers": healthy,
            "excluded_servers": excluded,
            "next_target": next_target,
            "current_index": self._index,
        }

    def dispatch_request(
        self,
        path: str = "/",
        client_ip: str = "127.0.0.1",
        delay_ms: int = 0,
    ) -> Dict[str, Any]:
        """
        Route an incoming request to the next healthy server using Round Robin.
        Performs a real HTTP request to the backend and fails over if a server drops.
        """
        config = DnsConfigModel.get()
        domain_name = config.get("domain_name", "app.dnslb.local")

        healthy = ServerModel.list_healthy()
        if not healthy:
            RequestModel.record(
                assigned_server=None,
                server_id=None,
                response_status=503,
                response_time=0.0,
                request_type="HTTP",
                domain_queried=domain_name,
                client_ip=client_ip,
            )
            ActivityLogModel.add(
                "LOAD_BALANCE_FAILED",
                "Incoming request rejected (HTTP 503): No healthy backend servers available.",
                "ERROR",
            )
            return {
                "success": False,
                "status_code": 503,
                "assigned_server": None,
                "error": "Service Unavailable: No healthy backend servers available.",
                "skipped_servers": [
                    {
                        "id": s["id"],
                        "server_name": s["server_name"],
                        "ip_address": s["ip_address"],
                        "port": s["port"],
                        "status": s["status"],
                    }
                    for s in ServerModel.list_all()
                ],
            }

        # Try up to len(healthy) servers so immediate failover works if one just crashed
        tried_ids = set()
        failover_events: List[str] = []

        while True:
            candidates = [s for s in ServerModel.list_healthy() if s["id"] not in tried_ids]
            if not candidates:
                break

            selected = self._select_next_from_list(candidates)
            tried_ids.add(selected["id"])
            label = f"{selected['server_name']} ({selected['ip_address']}:{selected['port']})"

            query_suffix = f"?delay_ms={int(delay_ms)}" if delay_ms > 0 else ""
            if not path.startswith("/"):
                path = "/" + path
            target_url = f"http://{selected['ip_address']}:{selected['port']}{path}{query_suffix}"

            start = time.perf_counter()
            try:
                req = urllib.request.Request(
                    target_url,
                    headers={"User-Agent": "DNS-LoadBalancer/1.0"},
                    method="GET",
                )
                with urllib.request.urlopen(req, timeout=self._forward_timeout) as resp:
                    status_code = resp.status
                    raw_body = resp.read().decode("utf-8", errors="ignore")
                    elapsed_ms = (time.perf_counter() - start) * 1000.0

                    try:
                        backend_payload = json.loads(raw_body) if raw_body else {"raw": ""}
                    except ValueError:
                        backend_payload = {"raw": raw_body}

                    req_record = RequestModel.record(
                        assigned_server=label,
                        server_id=selected["id"],
                        response_status=status_code,
                        response_time=elapsed_ms,
                        request_type="HTTP",
                        domain_queried=domain_name,
                        client_ip=client_ip,
                    )

                    ActivityLogModel.add(
                        "REQUEST_ROUTED",
                        f"Round Robin routed request #{req_record['id']} to {label} -> HTTP {status_code} ({elapsed_ms:.1f} ms).",
                        "INFO",
                    )

                    all_servers = ServerModel.list_all()
                    skipped = [
                        {
                            "id": s["id"],
                            "server_name": s["server_name"],
                            "ip_address": s["ip_address"],
                            "port": s["port"],
                            "status": s["status"],
                        }
                        for s in all_servers
                        if s["status"] not in ("UP", "WARNING")
                    ]

                    return {
                        "success": True,
                        "request_id": req_record["id"],
                        "request_time": req_record["request_time"],
                        "status_code": status_code,
                        "response_time_ms": round(elapsed_ms, 2),
                        "domain": domain_name,
                        "assigned_server": {
                            "id": selected["id"],
                            "server_name": selected["server_name"],
                            "ip_address": selected["ip_address"],
                            "port": selected["port"],
                            "status": selected["status"],
                        },
                        "backend_response": backend_payload,
                        "skipped_servers": skipped,
                        "failover_events": failover_events,
                    }
            except Exception as exc:
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                # Immediate failover: mark unreachable server DOWN right away
                ServerModel.record_health_check(
                    server_id=selected["id"],
                    server_name=selected["server_name"],
                    new_status="DOWN",
                    response_time=elapsed_ms,
                    status_code=None,
                    error_message=f"Request dispatch failed: {exc}",
                )
                ActivityLogModel.add(
                    "SERVER_DOWN",
                    f"{label} failed during request dispatch ({exc}). Marked DOWN and failing over.",
                    "ERROR",
                )
                dns_manager.sync_dns_records(reason=f"Failover triggered by {selected['server_name']}")
                failover_events.append(f"Failed over from {label}: {exc}")

        # All candidates failed
        RequestModel.record(
            assigned_server=None,
            server_id=None,
            response_status=503,
            response_time=0.0,
            request_type="HTTP",
            domain_queried=domain_name,
            client_ip=client_ip,
        )
        ActivityLogModel.add(
            "LOAD_BALANCE_FAILED",
            "All candidate backend servers failed during request dispatch (HTTP 503).",
            "ERROR",
        )
        return {
            "success": False,
            "status_code": 503,
            "assigned_server": None,
            "error": "All candidate backend servers failed to respond.",
            "failover_events": failover_events,
            "skipped_servers": [
                {
                    "id": s["id"],
                    "server_name": s["server_name"],
                    "ip_address": s["ip_address"],
                    "port": s["port"],
                    "status": s["status"],
                }
                for s in ServerModel.list_all()
            ],
        }


load_balancer = RoundRobinLoadBalancer()
