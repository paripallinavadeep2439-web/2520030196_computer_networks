"""
REST API Blueprint for authentication, server management, monitoring,
Round Robin load distribution, DNS simulation/integration, analytics, and logs.
"""

from functools import wraps
import ipaddress
import os
import re
import sqlite3
from typing import Any, Dict, Optional, Tuple

from flask import Blueprint, current_app, g, jsonify, request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from dns_manager import dns_manager
from health_monitor import health_monitor
from load_balancer import load_balancer
from models import (
    ActivityLogModel,
    AdminModel,
    DnsConfigModel,
    MonitoringHistoryModel,
    RequestModel,
    ServerModel,
)

api_bp = Blueprint("api", __name__, url_prefix="/api")

HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)*"
    r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$"
)


def _get_serializer() -> URLSafeTimedSerializer:
    """Create a token serializer bound to the Flask app secret key."""
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="dns-lb-admin-auth")


def generate_auth_token(admin_id: int, username: str) -> str:
    """Generate a signed authentication token for an admin session."""
    return _get_serializer().dumps({"admin_id": admin_id, "username": username})


def verify_auth_token(token: str, max_age: int = 86400) -> Optional[Dict[str, Any]]:
    """Validate and decode an admin Bearer token."""
    try:
        data = _get_serializer().loads(token, max_age=max_age)
        admin = AdminModel.get_by_id(int(data["admin_id"]))
        return admin
    except (BadSignature, SignatureExpired, KeyError, TypeError, ValueError):
        return None


def require_auth(fn):
    """Decorator protecting admin API endpoints with Bearer token verification."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        auth_header = request.headers.get("Authorization", "")
        token = ""
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
        if not token:
            return jsonify({"error": "Authentication required. Missing Bearer token."}), 401
        admin = verify_auth_token(token)
        if not admin:
            return jsonify({"error": "Invalid or expired authentication token."}), 401
        g.current_admin = admin
        return fn(*args, **kwargs)

    return wrapper


def _validate_host(host: str) -> bool:
    """Validate IPv4/IPv6 address or RFC hostname."""
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return bool(HOSTNAME_RE.match(host))


def _validate_server_payload(data: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Validate server creation/update JSON payload."""
    if not isinstance(data, dict):
        return None, "Invalid JSON payload."

    server_name = str(data.get("server_name", "")).strip()
    ip_address = str(data.get("ip_address", "")).strip()
    health_endpoint = str(data.get("health_endpoint", "/health")).strip() or "/health"

    if not server_name or len(server_name) > 64:
        return None, "Server name is required and must be 1-64 characters."
    if not ip_address or not _validate_host(ip_address):
        return None, "Valid IP address or hostname is required."

    try:
        port = int(data.get("port"))
        if port < 1 or port > 65535:
            return None, "Port must be between 1 and 65535."
    except (TypeError, ValueError):
        return None, "Port must be a valid integer between 1 and 65535."

    try:
        weight = int(data.get("weight", 1))
        if weight < 1 or weight > 100:
            return None, "Weight must be between 1 and 100."
    except (TypeError, ValueError):
        return None, "Weight must be an integer between 1 and 100."

    if not health_endpoint.startswith("/"):
        health_endpoint = "/" + health_endpoint
    if len(health_endpoint) > 128 or " " in health_endpoint:
        return None, "Health endpoint must be a valid path (e.g. /health)."

    return {
        "server_name": server_name,
        "ip_address": ip_address,
        "port": port,
        "health_endpoint": health_endpoint,
        "weight": weight,
    }, None


# ---------------------------------------------------------------------------
# Health & Authentication Routes
# ---------------------------------------------------------------------------


@api_bp.route("/health", methods=["GET"])
def api_health():
    """Controller health probe."""
    return jsonify({"status": "UP", "service": "dns-load-distribution-controller"})


@api_bp.route("/login", methods=["POST"])
def login():
    """Authenticate an administrator and issue a signed session token."""
    data = request.get_json(silent=True) or {}
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))

    if not username or not password:
        return jsonify({"error": "Username and password are required."}), 400

    admin = AdminModel.authenticate(username, password)
    if not admin:
        ActivityLogModel.add(
            "LOGIN_FAILED",
            f"Failed login attempt for username '{username}' from {request.remote_addr}.",
            "WARNING",
        )
        return jsonify({"error": "Invalid username or password."}), 401

    token = generate_auth_token(admin["id"], admin["username"])
    ActivityLogModel.add(
        "ADMIN_LOGIN",
        f"Administrator '{admin['username']}' logged in from {request.remote_addr}.",
        "INFO",
    )
    return jsonify(
        {
            "message": "Login successful.",
            "token": token,
            "user": admin,
        }
    )


@api_bp.route("/logout", methods=["POST"])
@require_auth
def logout():
    """Record administrator logout."""
    ActivityLogModel.add(
        "ADMIN_LOGOUT",
        f"Administrator '{g.current_admin['username']}' logged out.",
        "INFO",
    )
    return jsonify({"message": "Logged out successfully."})


@api_bp.route("/auth/me", methods=["GET"])
@require_auth
def auth_me():
    """Return currently authenticated admin user."""
    return jsonify({"user": g.current_admin})


# ---------------------------------------------------------------------------
# Dashboard Summary Route
# ---------------------------------------------------------------------------


@api_bp.route("/dashboard", methods=["GET"])
@require_auth
def get_dashboard():
    """Return aggregated metrics for the main dashboard."""
    servers = ServerModel.list_all()
    total_servers = len(servers)
    up_servers = sum(1 for s in servers if s["status"] == "UP")
    warning_servers = sum(1 for s in servers if s["status"] == "WARNING")
    active_servers = up_servers + warning_servers
    inactive_servers = total_servers - active_servers

    availability_pct = (
        round((active_servers / total_servers) * 100.0, 2) if total_servers > 0 else 0.0
    )

    req_summary = RequestModel.get_summary()
    healthy_latencies = [
        s["response_time"] for s in servers if s["status"] in ("UP", "WARNING") and s["response_time"] > 0
    ]
    avg_server_latency = (
        round(sum(healthy_latencies) / len(healthy_latencies), 2)
        if healthy_latencies
        else req_summary["avg_response_time"]
    )

    return jsonify(
        {
            "summary": {
                "total_servers": total_servers,
                "active_servers": active_servers,
                "up_servers": up_servers,
                "warning_servers": warning_servers,
                "inactive_servers": inactive_servers,
                "total_requests": req_summary["total_requests"],
                "successful_requests": req_summary["successful_requests"],
                "failed_requests": req_summary["failed_requests"],
                "average_response_time": avg_server_latency,
                "availability_percentage": availability_pct,
            },
            "servers": servers,
            "request_distribution": req_summary["distribution"],
            "recent_requests": RequestModel.list_recent(limit=10),
            "recent_logs": ActivityLogModel.list_logs(limit=10),
            "monitor": health_monitor.get_config(),
            "dns": dns_manager.get_status(),
        }
    )


# ---------------------------------------------------------------------------
# Server Management (CRUD) Routes
# ---------------------------------------------------------------------------


@api_bp.route("/servers", methods=["GET"])
@require_auth
def list_servers():
    """List all registered backend servers."""
    return jsonify({"servers": ServerModel.list_all()})


@api_bp.route("/servers", methods=["POST"])
@require_auth
def create_server():
    """Register a new backend server and immediately run a health check on it."""
    data = request.get_json(silent=True) or {}
    parsed, err = _validate_server_payload(data)
    if err:
        return jsonify({"error": err}), 400

    try:
        server = ServerModel.create(**parsed)
    except sqlite3.IntegrityError:
        return (
            jsonify(
                {
                    "error": f"A server with address {parsed['ip_address']}:{parsed['port']} already exists."
                }
            ),
            409,
        )

    ActivityLogModel.add(
        "SERVER_ADDED",
        f"Added server '{server['server_name']}' ({server['ip_address']}:{server['port']}).",
        "INFO",
    )
    check_res = health_monitor.check_server(server)
    dns_manager.sync_dns_records(reason=f"Added {server['server_name']}")
    updated = ServerModel.get_by_id(server["id"])

    return (
        jsonify(
            {
                "message": "Server added successfully.",
                "server": updated,
                "initial_check": check_res,
            }
        ),
        201,
    )


@api_bp.route("/servers/<int:server_id>", methods=["PUT"])
@require_auth
def update_server(server_id: int):
    """Update an existing backend server and refresh its health state."""
    existing = ServerModel.get_by_id(server_id)
    if not existing:
        return jsonify({"error": "Server not found."}), 404

    data = request.get_json(silent=True) or {}
    parsed, err = _validate_server_payload(data)
    if err:
        return jsonify({"error": err}), 400

    try:
        updated = ServerModel.update(server_id, **parsed)
    except sqlite3.IntegrityError:
        return (
            jsonify(
                {
                    "error": f"Another server is already using {parsed['ip_address']}:{parsed['port']}."
                }
            ),
            409,
        )

    ActivityLogModel.add(
        "SERVER_UPDATED",
        f"Updated server #{server_id} to '{updated['server_name']}' ({updated['ip_address']}:{updated['port']}).",
        "INFO",
    )
    check_res = health_monitor.check_server(updated)
    dns_manager.sync_dns_records(reason=f"Updated {updated['server_name']}")
    refreshed = ServerModel.get_by_id(server_id)

    return jsonify(
        {
            "message": "Server updated successfully.",
            "server": refreshed,
            "check_result": check_res,
        }
    )


@api_bp.route("/servers/<int:server_id>", methods=["DELETE"])
@require_auth
def delete_server(server_id: int):
    """Delete a registered backend server and update DNS pool."""
    existing = ServerModel.get_by_id(server_id)
    if not existing:
        return jsonify({"error": "Server not found."}), 404

    ServerModel.delete(server_id)
    ActivityLogModel.add(
        "SERVER_DELETED",
        f"Deleted server '{existing['server_name']}' ({existing['ip_address']}:{existing['port']}).",
        "WARNING",
    )
    dns_manager.sync_dns_records(reason=f"Deleted {existing['server_name']}")
    return jsonify({"message": f"Server '{existing['server_name']}' deleted."})


@api_bp.route("/servers/<int:server_id>/check", methods=["POST"])
@require_auth
def check_single_server(server_id: int):
    """Trigger an immediate health check for a specific server."""
    server = ServerModel.get_by_id(server_id)
    if not server:
        return jsonify({"error": "Server not found."}), 404
    result = health_monitor.check_server(server)
    if result.get("pool_changed"):
        dns_manager.sync_dns_records(reason=f"Manual check on {server['server_name']}")
    return jsonify({"check_result": result, "server": ServerModel.get_by_id(server_id)})


# ---------------------------------------------------------------------------
# Monitoring Routes
# ---------------------------------------------------------------------------


@api_bp.route("/monitoring", methods=["GET"])
@require_auth
def get_monitoring():
    """Return live server statuses, monitor config, and recent availability check history."""
    server_id = request.args.get("server_id", type=int)
    limit = min(max(request.args.get("limit", default=80, type=int), 10), 300)

    return jsonify(
        {
            "monitor": health_monitor.get_config(),
            "servers": ServerModel.list_all(),
            "history": MonitoringHistoryModel.list_recent(limit=limit, server_id=server_id),
        }
    )


@api_bp.route("/monitoring/check-now", methods=["POST"])
@require_auth
def monitoring_check_now():
    """Run an immediate health check across all servers."""
    results = health_monitor.check_all_servers()
    return jsonify(
        {
            "message": f"Checked {len(results)} server(s).",
            "results": results,
            "servers": ServerModel.list_all(),
        }
    )


@api_bp.route("/monitoring/config", methods=["POST"])
@require_auth
def monitoring_config():
    """Update automatic monitoring interval or pause state."""
    data = request.get_json(silent=True) or {}
    if "interval_seconds" in data:
        try:
            interval = int(data["interval_seconds"])
            if interval < 2 or interval > 120:
                return jsonify({"error": "Interval must be between 2 and 120 seconds."}), 400
            health_monitor.set_interval(interval)
        except (TypeError, ValueError):
            return jsonify({"error": "interval_seconds must be an integer."}), 400

    if "paused" in data:
        health_monitor.set_paused(bool(data["paused"]))

    return jsonify({"monitor": health_monitor.get_config()})


# ---------------------------------------------------------------------------
# Load Balancing & DNS Distribution Routes
# ---------------------------------------------------------------------------


@api_bp.route("/load-balance/next", methods=["GET"])
def load_balance_next():
    """
    Distribute an incoming request to the next healthy server using Round Robin,
    execute the HTTP request against that backend, and return the result.
    """
    path = request.args.get("path", "/")
    delay_ms = request.args.get("delay_ms", default=0, type=int)
    client_ip = request.remote_addr or "127.0.0.1"
    result = load_balancer.dispatch_request(path=path, client_ip=client_ip, delay_ms=delay_ms)
    status = 200 if result.get("success") else result.get("status_code", 503)
    return jsonify(result), status


@api_bp.route("/load-balance/burst", methods=["POST"])
@require_auth
def load_balance_burst():
    """Send N sequential Round Robin requests to demonstrate live traffic distribution."""
    data = request.get_json(silent=True) or {}
    try:
        count = int(data.get("count", 6))
        if count < 1 or count > 50:
            return jsonify({"error": "Burst count must be between 1 and 50."}), 400
    except (TypeError, ValueError):
        return jsonify({"error": "count must be an integer."}), 400

    delay_ms = int(data.get("delay_ms", 0))
    client_ip = request.remote_addr or "127.0.0.1"
    traces = []
    for _ in range(count):
        traces.append(load_balancer.dispatch_request(path="/", client_ip=client_ip, delay_ms=delay_ms))

    return jsonify(
        {
            "count": count,
            "results": traces,
            "pool": load_balancer.get_pool_snapshot(),
            "stats": RequestModel.get_summary(),
        }
    )


@api_bp.route("/load-balance/status", methods=["GET"])
@require_auth
def load_balance_status():
    """Return current load balancer pool snapshot, recent requests, and distribution stats."""
    return jsonify(
        {
            "pool": load_balancer.get_pool_snapshot(),
            "stats": RequestModel.get_summary(),
            "recent_requests": RequestModel.list_recent(limit=40),
        }
    )


@api_bp.route("/dns/resolve", methods=["GET"])
def dns_resolve():
    """Resolve a domain via Round Robin DNS over healthy servers only."""
    domain = request.args.get("domain")
    client_ip = request.remote_addr or "127.0.0.1"
    result = dns_manager.resolve_domain(domain=domain, client_ip=client_ip, source="HTTP_API")
    status = 200 if result["status"] == "NOERROR" else 503
    return jsonify(result), status


@api_bp.route("/dns/status", methods=["GET"])
@require_auth
def dns_status():
    """Return DNS configuration, active records, UDP server state, and integration details."""
    return jsonify(dns_manager.get_status())


@api_bp.route("/dns/config", methods=["PUT"])
@require_auth
def dns_update_config():
    """Update DNS domain, TTL, and external integration configuration."""
    data = request.get_json(silent=True) or {}
    domain_name = str(data.get("domain_name", "")).strip()
    if not domain_name or not HOSTNAME_RE.match(domain_name):
        return jsonify({"error": "Valid domain name is required (e.g. app.dnslb.local)."}), 400

    try:
        ttl = int(data.get("ttl", 30))
        if ttl < 1 or ttl > 86400:
            return jsonify({"error": "TTL must be between 1 and 86400 seconds."}), 400
    except (TypeError, ValueError):
        return jsonify({"error": "TTL must be a valid integer."}), 400

    integration_mode = str(data.get("integration_mode", "LOCAL_UDP_DNS")).strip()
    if integration_mode not in ("LOCAL_SIMULATION", "LOCAL_UDP_DNS", "EXTERNAL_API"):
        return jsonify({"error": "Invalid integration_mode."}), 400

    external_provider = str(data.get("external_provider", "None")).strip()
    if external_provider not in ("None", "Cloudflare", "AWS Route53", "Custom Webhook"):
        return jsonify({"error": "Invalid external_provider."}), 400

    external_zone_id = str(data.get("external_zone_id", "")).strip()
    external_api_endpoint = str(data.get("external_api_endpoint", "")).strip()

    token_configured = bool(
        os.environ.get("CLOUDFLARE_API_TOKEN")
        or os.environ.get("AWS_ACCESS_KEY_ID")
        or os.environ.get("EXTERNAL_DNS_TOKEN")
    )

    updated = DnsConfigModel.update(
        domain_name=domain_name,
        ttl=ttl,
        integration_mode=integration_mode,
        external_provider=external_provider,
        external_zone_id=external_zone_id,
        external_api_endpoint=external_api_endpoint,
        external_api_token_configured=token_configured,
    )
    ActivityLogModel.add(
        "DNS_CONFIG_UPDATED",
        f"DNS config updated: domain={domain_name}, TTL={ttl}s, mode={integration_mode}, provider={external_provider}.",
        "INFO",
    )
    status = dns_manager.sync_dns_records(reason="DNS configuration updated")
    return jsonify({"message": "DNS configuration saved.", "config": updated, "dns_status": status})


@api_bp.route("/dns/sync", methods=["POST"])
@require_auth
def dns_sync_now():
    """Manually synchronize DNS records with current healthy servers."""
    status = dns_manager.sync_dns_records(reason="Manual admin sync")
    return jsonify({"message": "DNS records synchronized.", "dns_status": status})


# ---------------------------------------------------------------------------
# Analytics & Activity Log Routes
# ---------------------------------------------------------------------------


@api_bp.route("/analytics", methods=["GET"])
@require_auth
def get_analytics():
    """Return real Chart.js telemetry datasets computed from SQLite tables."""
    return jsonify(
        {
            "analytics": MonitoringHistoryModel.get_analytics(),
            "request_summary": RequestModel.get_summary(),
            "servers": ServerModel.list_all(),
        }
    )


@api_bp.route("/logs", methods=["GET"])
@require_auth
def get_logs():
    """Return activity logs with optional event, severity, and keyword filters."""
    limit = min(max(request.args.get("limit", default=100, type=int), 10), 500)
    event = request.args.get("event")
    severity = request.args.get("severity")
    search = request.args.get("search", "").strip() or None
    logs = ActivityLogModel.list_logs(limit=limit, event=event, severity=severity, search=search)
    return jsonify({"logs": logs})


@api_bp.route("/logs", methods=["DELETE"])
@require_auth
def clear_logs():
    """Clear activity logs."""
    ActivityLogModel.clear()
    return jsonify({"message": "Activity logs cleared."})
