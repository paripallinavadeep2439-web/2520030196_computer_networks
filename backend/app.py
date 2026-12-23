"""
Main Flask entry point for the DNS-Based Load Distribution and
Server Availability Monitoring application.
"""

import os
import secrets
import sys

# Ensure backend directory is on sys.path regardless of working directory
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from flask import Flask, jsonify, request, send_from_directory

from database import init_db
from dns_manager import dns_manager
from health_monitor import health_monitor
from models import ActivityLogModel, DnsConfigModel
from routes import api_bp

PROJECT_ROOT = os.path.abspath(os.path.join(BACKEND_DIR, ".."))
FRONTEND_DIR = os.path.join(PROJECT_ROOT, "frontend")


def create_app(start_background_services: bool = True) -> Flask:
    """Create and configure the Flask application instance."""
    app = Flask(__name__, static_folder=FRONTEND_DIR, static_url_path="")
    app.config["SECRET_KEY"] = os.environ.get(
        "FLASK_SECRET_KEY", "dns-lb-dev-secret-change-in-production-" + secrets.token_hex(8)
    )
    # Use deterministic key across restarts in local dev if env var unset,
    # or override via FLASK_SECRET_KEY. Let's keep a stable local fallback so
    # tokens remain valid across simple reloads unless configured otherwise:
    if "FLASK_SECRET_KEY" not in os.environ:
        app.config["SECRET_KEY"] = "dns-lb-local-dev-signing-key-2026"

    init_db()
    app.register_blueprint(api_bp)

    @app.after_request
    def add_cors_headers(response):
        """Allow cross-origin API requests when frontend is served separately."""
        if request.path.startswith("/api/"):
            response.headers["Access-Control-Allow-Origin"] = "*"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
        return response

    @app.route("/", methods=["GET"])
    def serve_index():
        """Serve the frontend entry page."""
        return send_from_directory(FRONTEND_DIR, "index.html")

    @app.route("/<path:filename>", methods=["GET"])
    def serve_frontend_asset(filename: str):
        """Serve frontend HTML, CSS, JS, and static assets."""
        full_path = os.path.join(FRONTEND_DIR, filename)
        if os.path.isfile(full_path):
            return send_from_directory(FRONTEND_DIR, filename)
        if filename.startswith("api/"):
            return jsonify({"error": "API endpoint not found."}), 404
        return send_from_directory(FRONTEND_DIR, "index.html")

    @app.errorhandler(404)
    def handle_404(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Endpoint not found."}), 404
        return send_from_directory(FRONTEND_DIR, "index.html"), 404

    @app.errorhandler(500)
    def handle_500(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Internal server error."}), 500
        return jsonify({"error": "Internal server error."}), 500

    if start_background_services:
        dns_cfg = DnsConfigModel.get()
        udp_port = int(dns_cfg.get("udp_dns_port", 5353))
        dns_manager.start_local_udp_server(host="127.0.0.1", port=udp_port)
        health_monitor.start()
        ActivityLogModel.add(
            "CONTROLLER_STARTED",
            "DNS-Based Load Distribution & Server Availability Controller started.",
            "INFO",
        )

    return app


if __name__ == "__main__":
    application = create_app(start_background_services=True)
    port = int(os.environ.get("PORT", 5000))
    print(f"[Controller] Running dashboard & API on http://127.0.0.1:{port}")
    print("[Controller] Default admin login -> username: admin | password: admin123")
    application.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)
