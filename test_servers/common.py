"""
Shared Flask server factory for local backend test servers.
Supports real /health checks, request counters, and optional artificial latency (?delay_ms=).
"""

from datetime import datetime, timezone
import threading
import time
from flask import Flask, jsonify, request


def create_test_server(server_name: str, port: int) -> Flask:
    """Create a Flask backend server instance with /health and / endpoints."""
    app = Flask(server_name)
    start_time = time.time()
    lock = threading.Lock()
    state = {"requests_served": 0, "healthy": True}

    @app.route("/health", methods=["GET"])
    def health():
        """Health check endpoint polled by the monitoring controller."""
        delay_ms = request.args.get("delay_ms", default=0, type=int)
        if delay_ms > 0:
            time.sleep(min(delay_ms, 5000) / 1000.0)
        if not state["healthy"]:
            return (
                jsonify(
                    {
                        "status": "DOWN",
                        "server": server_name,
                        "port": port,
                        "message": "Simulated unhealthy state",
                    }
                ),
                503,
            )
        return jsonify(
            {
                "status": "UP",
                "server": server_name,
                "host": "127.0.0.1",
                "port": port,
                "uptime_seconds": round(time.time() - start_time, 1),
                "requests_served": state["requests_served"],
            }
        )

    @app.route("/", methods=["GET"])
    @app.route("/api/data", methods=["GET"])
    def handle_request():
        """Primary endpoint receiving load-distributed traffic."""
        delay_ms = request.args.get("delay_ms", default=0, type=int)
        if delay_ms > 0:
            time.sleep(min(delay_ms, 5000) / 1000.0)

        with lock:
            state["requests_served"] += 1
            req_num = state["requests_served"]

        return jsonify(
            {
                "server": server_name,
                "host": "127.0.0.1",
                "port": port,
                "request_number": req_num,
                "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                "message": f"Request successfully processed by {server_name} (127.0.0.1:{port})",
            }
        )

    @app.route("/admin/toggle-health", methods=["POST"])
    def toggle_health():
        """Toggle simulated health status without stopping the process."""
        state["healthy"] = not state["healthy"]
        return jsonify({"server": server_name, "healthy": state["healthy"]})

    return app


def run_test_server(server_name: str, port: int) -> None:
    """Start the test backend server on 127.0.0.1:<port>."""
    app = create_test_server(server_name, port)
    print(f"[{server_name}] Listening on http://127.0.0.1:{port}")
    app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)
