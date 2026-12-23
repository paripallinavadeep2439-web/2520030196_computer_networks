"""
Data access models for Admin, Servers, Requests, Activity Logs,
Monitoring History, and DNS Configuration.
"""

from typing import Any, Dict, List, Optional
from werkzeug.security import check_password_hash
from database import db_session, utc_now_iso


def _row_to_dict(row) -> Optional[Dict[str, Any]]:
    """Convert a sqlite3.Row object to a plain dictionary."""
    return dict(row) if row is not None else None


class AdminModel:
    """Operations related to admin authentication."""

    @staticmethod
    def authenticate(username: str, password: str) -> Optional[Dict[str, Any]]:
        """Verify username and password hash; return admin dict without password_hash if valid."""
        with db_session() as conn:
            row = conn.execute(
                "SELECT id, username, password_hash, created_at FROM admin WHERE username = ?",
                (username,),
            ).fetchone()
            if not row:
                return None
            if not check_password_hash(row["password_hash"], password):
                return None
            return {
                "id": row["id"],
                "username": row["username"],
                "created_at": row["created_at"],
            }

    @staticmethod
    def get_by_id(admin_id: int) -> Optional[Dict[str, Any]]:
        """Retrieve an admin user by ID."""
        with db_session() as conn:
            row = conn.execute(
                "SELECT id, username, created_at FROM admin WHERE id = ?",
                (admin_id,),
            ).fetchone()
            return _row_to_dict(row)


class ServerModel:
    """CRUD and health-state operations for backend servers."""

    @staticmethod
    def list_all() -> List[Dict[str, Any]]:
        """Return all servers enriched with uptime percentage and handled request counts."""
        with db_session() as conn:
            rows = conn.execute(
                """
                SELECT
                    s.*,
                    COALESCE(r.req_count, 0) AS requests_handled
                FROM servers s
                LEFT JOIN (
                    SELECT server_id, COUNT(*) AS req_count
                    FROM requests
                    WHERE server_id IS NOT NULL AND response_status BETWEEN 200 AND 299
                    GROUP BY server_id
                ) r ON r.server_id = s.id
                ORDER BY s.id ASC
                """
            ).fetchall()
            servers = []
            for row in rows:
                item = dict(row)
                total = item["total_checks"] or 0
                succ = item["successful_checks"] or 0
                item["uptime_percentage"] = round((succ / total) * 100, 2) if total > 0 else 0.0
                servers.append(item)
            return servers

    @staticmethod
    def list_healthy() -> List[Dict[str, Any]]:
        """Return servers eligible to receive traffic (status UP or WARNING)."""
        with db_session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM servers
                WHERE status IN ('UP', 'WARNING')
                ORDER BY id ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    @staticmethod
    def get_by_id(server_id: int) -> Optional[Dict[str, Any]]:
        """Return a single server by ID."""
        with db_session() as conn:
            row = conn.execute(
                "SELECT * FROM servers WHERE id = ?", (server_id,)
            ).fetchone()
            return _row_to_dict(row)

    @staticmethod
    def create(
        server_name: str,
        ip_address: str,
        port: int,
        health_endpoint: str = "/health",
        weight: int = 1,
    ) -> Dict[str, Any]:
        """Insert a new server record and return it."""
        now = utc_now_iso()
        if not health_endpoint.startswith("/"):
            health_endpoint = "/" + health_endpoint
        with db_session() as conn:
            cursor = conn.execute(
                """
                INSERT INTO servers (
                    server_name, ip_address, port, status, response_time,
                    last_checked, health_endpoint, weight, created_at
                ) VALUES (?, ?, ?, 'UNKNOWN', 0.0, NULL, ?, ?, ?)
                """,
                (server_name, ip_address, port, health_endpoint, weight, now),
            )
            server_id = cursor.lastrowid
            row = conn.execute(
                "SELECT * FROM servers WHERE id = ?", (server_id,)
            ).fetchone()
            return dict(row)

    @staticmethod
    def update(
        server_id: int,
        server_name: str,
        ip_address: str,
        port: int,
        health_endpoint: str = "/health",
        weight: int = 1,
    ) -> Optional[Dict[str, Any]]:
        """Update server details and return the updated record."""
        if not health_endpoint.startswith("/"):
            health_endpoint = "/" + health_endpoint
        with db_session() as conn:
            cursor = conn.execute(
                """
                UPDATE servers
                SET server_name = ?, ip_address = ?, port = ?,
                    health_endpoint = ?, weight = ?
                WHERE id = ?
                """,
                (server_name, ip_address, port, health_endpoint, weight, server_id),
            )
            if cursor.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM servers WHERE id = ?", (server_id,)
            ).fetchone()
            return dict(row)

    @staticmethod
    def delete(server_id: int) -> bool:
        """Delete a server by ID. Returns True if a row was removed."""
        with db_session() as conn:
            cursor = conn.execute("DELETE FROM servers WHERE id = ?", (server_id,))
            return cursor.rowcount > 0

    @staticmethod
    def record_health_check(
        server_id: int,
        server_name: str,
        new_status: str,
        response_time: float,
        status_code: Optional[int],
        error_message: Optional[str] = None,
    ) -> None:
        """Persist latest server health status and append an entry to monitoring_history."""
        now = utc_now_iso()
        is_up = new_status in ("UP", "WARNING")
        with db_session() as conn:
            if is_up:
                conn.execute(
                    """
                    UPDATE servers
                    SET status = ?,
                        response_time = ?,
                        last_checked = ?,
                        consecutive_failures = 0,
                        total_checks = total_checks + 1,
                        successful_checks = successful_checks + 1
                    WHERE id = ?
                    """,
                    (new_status, round(response_time, 2), now, server_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE servers
                    SET status = ?,
                        response_time = ?,
                        last_checked = ?,
                        consecutive_failures = consecutive_failures + 1,
                        total_checks = total_checks + 1
                    WHERE id = ?
                    """,
                    (new_status, round(response_time, 2), now, server_id),
                )

            conn.execute(
                """
                INSERT INTO monitoring_history (
                    server_id, server_name, status, response_time,
                    status_code, error_message, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    server_id,
                    server_name,
                    new_status,
                    round(response_time, 2),
                    status_code,
                    error_message,
                    now,
                ),
            )

            # Keep monitoring_history bounded to latest 3000 records
            conn.execute(
                """
                DELETE FROM monitoring_history
                WHERE id NOT IN (
                    SELECT id FROM monitoring_history ORDER BY id DESC LIMIT 3000
                )
                """
            )


class RequestModel:
    """Operations for incoming/routed load distribution requests."""

    @staticmethod
    def record(
        assigned_server: Optional[str],
        server_id: Optional[int],
        response_status: int,
        response_time: float,
        request_type: str = "HTTP",
        domain_queried: str = "app.dnslb.local",
        client_ip: str = "127.0.0.1",
    ) -> Dict[str, Any]:
        """Record a load-distributed or DNS request."""
        now = utc_now_iso()
        with db_session() as conn:
            cursor = conn.execute(
                """
                INSERT INTO requests (
                    request_time, assigned_server, server_id,
                    response_status, response_time, request_type,
                    domain_queried, client_ip
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    assigned_server,
                    server_id,
                    response_status,
                    round(response_time, 2),
                    request_type,
                    domain_queried,
                    client_ip,
                ),
            )
            row = conn.execute(
                "SELECT * FROM requests WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            return dict(row)

    @staticmethod
    def list_recent(limit: int = 50, request_type: Optional[str] = None) -> List[Dict[str, Any]]:
        """List recent requests, optionally filtered by request_type."""
        with db_session() as conn:
            if request_type:
                rows = conn.execute(
                    """
                    SELECT * FROM requests
                    WHERE request_type = ?
                    ORDER BY id DESC LIMIT ?
                    """,
                    (request_type, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM requests ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(r) for r in rows]

    @staticmethod
    def get_summary() -> Dict[str, Any]:
        """Compute aggregate request count, success rate, average latency, and per-server counts."""
        with db_session() as conn:
            agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_requests,
                    COALESCE(AVG(CASE WHEN response_status BETWEEN 200 AND 299 THEN response_time END), 0.0) AS avg_response_time,
                    SUM(CASE WHEN response_status BETWEEN 200 AND 299 THEN 1 ELSE 0 END) AS successful_requests,
                    SUM(CASE WHEN response_status >= 500 THEN 1 ELSE 0 END) AS failed_requests
                FROM requests
                """
            ).fetchone()

            per_server = conn.execute(
                """
                SELECT
                    COALESCE(assigned_server, 'Unassigned (503)') AS server_label,
                    COUNT(*) AS count,
                    COALESCE(AVG(response_time), 0.0) AS avg_latency
                FROM requests
                GROUP BY COALESCE(assigned_server, 'Unassigned (503)')
                ORDER BY count DESC
                """
            ).fetchall()

            return {
                "total_requests": agg["total_requests"] or 0,
                "successful_requests": agg["successful_requests"] or 0,
                "failed_requests": agg["failed_requests"] or 0,
                "avg_response_time": round(agg["avg_response_time"] or 0.0, 2),
                "distribution": [dict(r) for r in per_server],
            }


class ActivityLogModel:
    """Operations for system, monitoring, and load distribution activity logs."""

    @staticmethod
    def add(event: str, description: str, severity: str = "INFO") -> Dict[str, Any]:
        """Insert an activity log entry."""
        now = utc_now_iso()
        with db_session() as conn:
            cursor = conn.execute(
                """
                INSERT INTO activity_logs (event, description, severity, timestamp)
                VALUES (?, ?, ?, ?)
                """,
                (event, description, severity.upper(), now),
            )
            row = conn.execute(
                "SELECT * FROM activity_logs WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            return dict(row)

    @staticmethod
    def list_logs(
        limit: int = 100,
        event: Optional[str] = None,
        severity: Optional[str] = None,
        search: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Query activity logs with optional filters."""
        clauses = []
        params: List[Any] = []
        if event and event != "ALL":
            clauses.append("event = ?")
            params.append(event)
        if severity and severity != "ALL":
            clauses.append("severity = ?")
            params.append(severity.upper())
        if search:
            clauses.append("(description LIKE ? OR event LIKE ?)")
            like = f"%{search}%"
            params.extend([like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"SELECT * FROM activity_logs {where_sql} ORDER BY id DESC LIMIT ?"
        params.append(limit)

        with db_session() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
            return [dict(r) for r in rows]

    @staticmethod
    def clear() -> None:
        """Clear all logs and insert an audit log entry."""
        with db_session() as conn:
            conn.execute("DELETE FROM activity_logs")
        ActivityLogModel.add("LOGS_CLEARED", "Activity logs cleared by administrator.", "INFO")


class MonitoringHistoryModel:
    """Historical health-check queries for monitoring timeline and analytics."""

    @staticmethod
    def list_recent(limit: int = 100, server_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Return recent health check records, optionally filtered by server_id."""
        with db_session() as conn:
            if server_id:
                rows = conn.execute(
                    """
                    SELECT * FROM monitoring_history
                    WHERE server_id = ?
                    ORDER BY id DESC LIMIT ?
                    """,
                    (server_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM monitoring_history ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    @staticmethod
    def get_analytics() -> Dict[str, Any]:
        """Aggregate real database telemetry for Chart.js analytics visualizations."""
        with db_session() as conn:
            # 1. Requests handled per server (all registered servers included even with 0)
            req_rows = conn.execute(
                """
                SELECT
                    s.id,
                    s.server_name,
                    s.ip_address,
                    s.port,
                    s.status,
                    s.response_time AS current_response_time,
                    COUNT(r.id) AS request_count,
                    COALESCE(AVG(r.response_time), 0.0) AS avg_request_latency
                FROM servers s
                LEFT JOIN requests r
                    ON r.server_id = s.id AND r.response_status BETWEEN 200 AND 299
                GROUP BY s.id
                ORDER BY s.id ASC
                """
            ).fetchall()

            # 2. Uptime vs downtime check counts per server
            uptime_rows = conn.execute(
                """
                SELECT
                    s.id,
                    s.server_name,
                    SUM(CASE WHEN mh.status = 'UP' THEN 1 ELSE 0 END) AS up_checks,
                    SUM(CASE WHEN mh.status = 'WARNING' THEN 1 ELSE 0 END) AS warning_checks,
                    SUM(CASE WHEN mh.status = 'DOWN' THEN 1 ELSE 0 END) AS down_checks,
                    COALESCE(AVG(CASE WHEN mh.status IN ('UP', 'WARNING') THEN mh.response_time END), 0.0) AS avg_health_latency,
                    COALESCE(MIN(CASE WHEN mh.status IN ('UP', 'WARNING') THEN mh.response_time END), 0.0) AS min_health_latency,
                    COALESCE(MAX(CASE WHEN mh.status IN ('UP', 'WARNING') THEN mh.response_time END), 0.0) AS max_health_latency
                FROM servers s
                LEFT JOIN monitoring_history mh ON mh.server_id = s.id
                GROUP BY s.id
                ORDER BY s.id ASC
                """
            ).fetchall()

            # 3. Recent monitoring timeline (last 20 checks per server)
            timeline_rows = conn.execute(
                """
                SELECT server_id, server_name, status, response_time, checked_at
                FROM monitoring_history
                ORDER BY id DESC
                LIMIT 120
                """
            ).fetchall()

            # 4. Recent request latency points
            recent_requests = conn.execute(
                """
                SELECT id, request_time, assigned_server, response_status, response_time, request_type
                FROM requests
                ORDER BY id DESC
                LIMIT 40
                """
            ).fetchall()

            return {
                "requests_per_server": [dict(r) for r in req_rows],
                "uptime_stats": [dict(r) for r in uptime_rows],
                "monitoring_timeline": list(reversed([dict(r) for r in timeline_rows])),
                "recent_requests": list(reversed([dict(r) for r in recent_requests])),
            }


class DnsConfigModel:
    """Get and update DNS simulation / external integration configuration."""

    @staticmethod
    def get() -> Dict[str, Any]:
        """Return the singleton DNS configuration row."""
        with db_session() as conn:
            row = conn.execute("SELECT * FROM dns_config WHERE id = 1").fetchone()
            return dict(row)

    @staticmethod
    def update(
        domain_name: str,
        ttl: int,
        integration_mode: str,
        external_provider: str,
        external_zone_id: str,
        external_api_endpoint: str,
        external_api_token_configured: bool,
    ) -> Dict[str, Any]:
        """Update DNS configuration settings."""
        now = utc_now_iso()
        with db_session() as conn:
            conn.execute(
                """
                UPDATE dns_config
                SET domain_name = ?,
                    ttl = ?,
                    integration_mode = ?,
                    external_provider = ?,
                    external_zone_id = ?,
                    external_api_endpoint = ?,
                    external_api_token_configured = ?,
                    updated_at = ?
                WHERE id = 1
                """,
                (
                    domain_name,
                    ttl,
                    integration_mode,
                    external_provider,
                    external_zone_id,
                    external_api_endpoint,
                    1 if external_api_token_configured else 0,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM dns_config WHERE id = 1").fetchone()
            return dict(row)
