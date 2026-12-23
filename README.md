# DNS-Based Load Distribution and Server Availability Monitoring

A full-stack cloud monitoring and traffic-routing web application built with **Python (Flask)**, **SQLite**, **HTML5/CSS3/JavaScript**, **Bootstrap 5**, and **Chart.js**.

The system continuously monitors backend server availability via HTTP `/health` probes, automatically updates its DNS A-record pool, and distributes incoming traffic across healthy servers using **Round Robin load balancing**. When a server fails, it is immediately excluded from DNS responses and traffic rotation; when it recovers, it is automatically re-included.

---

## Key Features

### Frontend Dashboard (Dark Blue & Black Theme)
1. **Admin Login (`login.html`)**: Token-authenticated login with client & server validation (`admin` / `admin123` by default).
2. **Main Dashboard (`dashboard.html`)**: Real-time KPI cards (Total Servers, Active Servers, Inactive Servers, Total Requests, Average Response Time, Availability %), live server status table, distribution/latency charts, and quick test triggers.
3. **Server Management (`servers.html`)**: Full CRUD management (Add, Edit, Delete, Manual Health Check) with IP/hostname, port, and health endpoint validation.
4. **Server Monitoring (`monitoring.html`)**: Configurable automatic check interval (`3s`–`30s`), pause/resume controls, per-server health cards (`UP` green, `WARNING` yellow, `DOWN` red), latency history chart, and availability check history log.
5. **Load & DNS Distribution (`load-distribution.html`)**: Interactive Round Robin traffic dispatcher (single request & multi-request burst), healthy vs. skipped server pool visualizer, HTTP & UDP DNS query tester, and external DNS provider configuration.
6. **Performance Analytics (`analytics.html`)**: Real-time Chart.js visualizations backed by SQLite telemetry (Requests per Server, Uptime vs. Downtime checks, Response Time Comparison, and Monitoring Latency Timeline).
7. **Activity Logs (`logs.html`)**: Filterable audit log capturing server failures (`SERVER_DOWN`), recoveries (`SERVER_RECOVERY`), routed requests (`REQUEST_ROUTED`), DNS queries (`DNS_QUERY`), and pool updates.

### Backend Architecture
- **`backend/app.py`**: Flask application factory serving the REST API, frontend static pages, background health monitor, and local UDP DNS server.
- **`backend/database.py`**: Thread-safe SQLite initialization (`database/monitoring.db`) with WAL mode, foreign keys, and schema seeding (`admin`, `servers`, `requests`, `activity_logs`, `monitoring_history`, `dns_config`).
- **`backend/models.py`**: Data access layer and SQLite analytics aggregations.
- **`backend/health_monitor.py`**: Background daemon thread polling `/health` endpoints, measuring response times, classifying `UP` / `WARNING` (>= 800 ms) / `DOWN`, and triggering DNS pool updates on transitions.
- **`backend/load_balancer.py`**: Thread-safe Round Robin request distributor forwarding live HTTP traffic to healthy servers with automatic mid-request failover.
- **`backend/dns_manager.py`**: Round Robin DNS resolver + pure-Python RFC-1035 UDP DNS server (`127.0.0.1:5353`) + configurable External DNS Provider adapters.
- **`backend/routes.py`**: Authenticated REST API endpoints and strict input validation.

---

## DNS Simulation vs. Real External DNS Integration

This project clearly separates **local DNS demonstration** from **production external DNS integration**:

1. **Local DNS Simulation & RFC-1035 UDP DNS Server (Default)**
   - Ideal for local testing on Windows with multiple servers running on `127.0.0.1:5001`, `127.0.0.1:5002`, and `127.0.0.1:5003`.
   - Exposes `GET /api/dns/resolve?domain=app.dnslb.local`, rotating healthy server records in Round Robin order and excluding `DOWN` servers.
   - Also runs a real local **UDP DNS server on `127.0.0.1:5353`** (non-privileged port so Administrator elevation is not required). You can query it directly using Windows `nslookup`:
     ```powershell
     nslookup -port=5353 app.dnslb.local 127.0.0.1
     ```

2. **External DNS Provider Integration (`EXTERNAL_API` Mode)**
   - Public DNS `A` records map a domain to distinct public IP addresses (without port numbers). In production, each backend node has its own public IP.
   - `backend/dns_manager.py` includes three configurable `ExternalDNSProvider` adapters:
     - **Cloudflare DNS API v4 (`CloudflareDNSAdapter`)**: Set `CLOUDFLARE_API_TOKEN` environment variable and enter your Zone ID in the **Load & DNS Routing** page.
     - **AWS Route53 (`Route53DNSAdapter`)**: Install `boto3`, configure `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`, and enter your Hosted Zone ID.
     - **Custom Webhook (`WebhookDNSAdapter`)**: Configure any HTTP webhook endpoint (and optional `EXTERNAL_DNS_TOKEN` env var) to receive JSON updates whenever the healthy server pool changes.

---

## Project Structure

```text
dns-load-distribution/
├── frontend/
│   ├── index.html
│   ├── login.html
│   ├── dashboard.html
│   ├── servers.html
│   ├── monitoring.html
│   ├── load-distribution.html
│   ├── analytics.html
│   ├── logs.html
│   ├── css/style.css
│   └── js/app.js
├── backend/
│   ├── app.py
│   ├── database.py
│   ├── models.py
│   ├── routes.py
│   ├── load_balancer.py
│   ├── health_monitor.py
│   ├── dns_manager.py
│   └── requirements.txt
├── test_servers/
│   ├── common.py
│   ├── server1.py
│   ├── server2.py
│   └── server3.py
├── database/
│   └── monitoring.db
├── screenshots/
└── README.md
```

---

## REST API Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/api/login` | Admin authentication (returns signed Bearer token) |
| `GET` | `/api/dashboard` | Summary metrics, server pool, recent requests & logs |
| `GET` | `/api/servers` | List all registered servers |
| `POST` | `/api/servers` | Register a new backend server |
| `PUT` | `/api/servers/{id}` | Update server details |
| `DELETE` | `/api/servers/{id}` | Remove a server |
| `POST` | `/api/servers/{id}/check` | Run an immediate health check on a single server |
| `GET` | `/api/monitoring` | Live monitoring config, server states & check history |
| `POST` | `/api/monitoring/check-now` | Trigger immediate check across all servers |
| `GET` | `/api/load-balance/next` | Route next HTTP request via Round Robin to a healthy server |
| `POST` | `/api/load-balance/burst` | Send N sequential Round Robin requests |
| `GET` | `/api/dns/resolve` | Resolve managed domain via Round Robin DNS |
| `GET` / `PUT` | `/api/dns/config` | View or update DNS domain, TTL & external provider |
| `GET` | `/api/analytics` | Chart.js telemetry datasets from SQLite |
| `GET` | `/api/logs` | Filterable activity logs |

---

## Step-by-Step Execution Instructions (Windows)

### 1. Prerequisites
- Python 3.10+ installed on Windows (`python --version`)
- Install backend dependencies:
  ```powershell
  cd dns-load-distribution
  pip install -r backend\requirements.txt
  ```

### 2. Start the Three Test Backend Servers
Open **three separate PowerShell terminals** from the `dns-load-distribution` directory:

- **Terminal 1 (Server 1 on port 5001):**
  ```powershell
  python test_servers\server1.py
  ```
- **Terminal 2 (Server 2 on port 5002):**
  ```powershell
  python test_servers\server2.py
  ```
- **Terminal 3 (Server 3 on port 5003):**
  ```powershell
  python test_servers\server3.py
  ```

### 3. Start the Main Controller & Dashboard
Open a **fourth PowerShell terminal** from `dns-load-distribution`:
```powershell
python backend\app.py
```
This will:
- Initialize `database\monitoring.db`
- Start the local UDP DNS server on `127.0.0.1:5353`
- Start automatic `/health` polling every 5 seconds
- Serve the web dashboard and REST API at **`http://127.0.0.1:5000`**

### 4. Log In and Test Failure & Recovery
1. Open **`http://127.0.0.1:5000`** in your browser.
2. Log in with the default administrator credentials:
   - **Username:** `admin`
   - **Password:** `admin123`
3. Verify all 3 servers (`Server 1`, `Server 2`, `Server 3`) show **UP** (Green).
4. Open **Load & DNS Routing** and click **Send Burst** (e.g. `6` requests) to observe even Round Robin distribution (`Server 1 -> Server 2 -> Server 3 -> ...`).
5. **Simulate Server Failure:** Go to Terminal 2 (`server2.py`) and press `Ctrl+C` to stop Server 2.
6. Within ~5 seconds (or immediately upon clicking **Check All Now** / dispatching a request), monitoring marks **Server 2** as **DOWN** (Red) and logs `SERVER_DOWN` + `DNS_POOL_UPDATED`.
7. Send another burst of requests: confirm traffic routes strictly between **Server 1** and **Server 3**, skipping Server 2.
8. **Simulate Recovery:** Restart `python test_servers\server2.py` in Terminal 2.
9. Within ~5 seconds, monitoring detects recovery, logs `SERVER_RECOVERY`, marks Server 2 **UP** (Green), and includes it back in Round Robin and DNS responses.
