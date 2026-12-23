"""
Database connection and schema initialization module for the
DNS-Based Load Distribution and Server Availability Monitoring application.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import os
import sqlite3
from werkzeug.security import generate_password_hash

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DATABASE_DIR = os.path.join(BASE_DIR, "database")
DB_PATH = os.path.join(DATABASE_DIR, "monitoring.db")


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted as an ISO-8601 string."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def get_connection() -> sqlite3.Connection:
    """Create a SQLite connection configured with Row factory and concurrency pragmas."""
    os.makedirs(DATABASE_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


@contextmanager
def db_session():
    """Context manager yielding a SQLite connection with automatic commit/rollback."""
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Initialize all database tables and seed default admin, DNS config, and test servers."""
    os.makedirs(DATABASE_DIR, exist_ok=True)
    with db_session() as conn:
        cursor = conn.cursor()

        # Admin credentials table
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS admin (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )

        # Managed backend servers table
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS servers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                server_name TEXT NOT NULL,
                ip_address TEXT NOT NULL,
                port INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'UNKNOWN',
                response_time REAL NOT NULL DEFAULT 0.0,
                last_checked TEXT,
                health_endpoint TEXT NOT NULL DEFAULT '/health',
                weight INTEGER NOT NULL DEFAULT 1,
                consecutive_failures INTEGER NOT NULL DEFAULT 0,
                total_checks INTEGER NOT NULL DEFAULT 0,
                successful_checks INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(ip_address, port)
            );
            """
        )

        # Incoming and load-distributed requests table
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                request_time TEXT NOT NULL,
                assigned_server TEXT,
                server_id INTEGER,
                response_status INTEGER NOT NULL,
                response_time REAL NOT NULL DEFAULT 0.0,
                request_type TEXT NOT NULL DEFAULT 'HTTP',
                domain_queried TEXT NOT NULL DEFAULT 'app.dnslb.local',
                client_ip TEXT NOT NULL DEFAULT '127.0.0.1',
                FOREIGN KEY (server_id) REFERENCES servers(id) ON DELETE SET NULL
            );
            """
        )

        # Activity logs table
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS activity_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event TEXT NOT NULL,
                description TEXT NOT NULL,
                severity TEXT NOT NULL DEFAULT 'INFO',
                timestamp TEXT NOT NULL
            );
            """
        )

        # Server availability check history table (for analytics & monitoring timeline)
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS monitoring_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                server_id INTEGER NOT NULL,
                server_name TEXT NOT NULL,
                status TEXT NOT NULL,
                response_time REAL NOT NULL DEFAULT 0.0,
                status_code INTEGER,
                error_message TEXT,
                checked_at TEXT NOT NULL,
                FOREIGN KEY (server_id) REFERENCES servers(id) ON DELETE CASCADE
            );
            """
        )

        # DNS configuration and external integration settings
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS dns_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                domain_name TEXT NOT NULL DEFAULT 'app.dnslb.local',
                ttl INTEGER NOT NULL DEFAULT 30,
                integration_mode TEXT NOT NULL DEFAULT 'LOCAL_UDP_DNS',
                external_provider TEXT NOT NULL DEFAULT 'None',
                external_zone_id TEXT NOT NULL DEFAULT '',
                external_api_endpoint TEXT NOT NULL DEFAULT '',
                external_api_token_configured INTEGER NOT NULL DEFAULT 0,
                udp_dns_port INTEGER NOT NULL DEFAULT 5353,
                updated_at TEXT NOT NULL
            );
            """
        )

        # Helpful indexes for fast analytics and log queries
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_history_server_time ON monitoring_history(server_id, id DESC);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_requests_time ON requests(id DESC);"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_logs_time ON activity_logs(id DESC);"
        )

        now = utc_now_iso()

        # Seed default admin if none exists
        existing_admin = cursor.execute(
            "SELECT id FROM admin WHERE username = ?", ("admin",)
        ).fetchone()
        if not existing_admin:
            cursor.execute(
                "INSERT INTO admin (username, password_hash, created_at) VALUES (?, ?, ?)",
                ("admin", generate_password_hash("admin123"), now),
            )

        # Seed default DNS configuration
        existing_dns = cursor.execute("SELECT id FROM dns_config WHERE id = 1").fetchone()
        if not existing_dns:
            cursor.execute(
                """
                INSERT INTO dns_config (
                    id, domain_name, ttl, integration_mode,
                    external_provider, external_zone_id, external_api_endpoint,
                    external_api_token_configured, udp_dns_port, updated_at
                ) VALUES (1, 'app.dnslb.local', 30, 'LOCAL_UDP_DNS', 'None', '', '', 0, 5353, ?)
                """,
                (now,),
            )

        # Seed default 3 test backend servers if servers table is empty
        server_count = cursor.execute("SELECT COUNT(*) AS cnt FROM servers").fetchone()["cnt"]
        if server_count == 0:
            default_servers = [
                ("Server 1", "127.0.0.1", 5001, "/health", 1),
                ("Server 2", "127.0.0.1", 5002, "/health", 1),
                ("Server 3", "127.0.0.1", 5003, "/health", 1),
            ]
            for name, ip, port, endpoint, weight in default_servers:
                cursor.execute(
                    """
                    INSERT INTO servers (
                        server_name, ip_address, port, status, response_time,
                        last_checked, health_endpoint, weight, created_at
                    ) VALUES (?, ?, ?, 'UNKNOWN', 0.0, NULL, ?, ?, ?)
                    """,
                    (name, ip, port, endpoint, weight, now),
                )

            cursor.execute(
                """
                INSERT INTO activity_logs (event, description, severity, timestamp)
                VALUES (?, ?, ?, ?)
                """,
                (
                    "SYSTEM_INIT",
                    "Initialized database and registered 3 default backend servers (127.0.0.1:5001-5003).",
                    "INFO",
                    now,
                ),
            )
