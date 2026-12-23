/**
 * Frontend Application Controller for
 * DNS-Based Load Distribution and Server Availability Monitoring.
 */

const API_BASE =
    window.location.protocol === "file:" ||
    (window.location.port && window.location.port !== "5000")
        ? "http://127.0.0.1:5000"
        : "";

const TOKEN_KEY = "dnslb_token";
const USER_KEY = "dnslb_user";

const charts = {};
let autoRefreshTimer = null;
let autoRefreshEnabled = true;

// ---------------------------------------------------------------------------
// Utility & Auth Helpers
// ---------------------------------------------------------------------------

function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#039;");
}

function getToken() {
    return localStorage.getItem(TOKEN_KEY) || "";
}

function getUser() {
    try {
        return JSON.parse(localStorage.getItem(USER_KEY) || "null");
    } catch {
        return null;
    }
}

function saveSession(token, user) {
    localStorage.setItem(TOKEN_KEY, token);
    localStorage.setItem(USER_KEY, JSON.stringify(user));
}

function clearSession() {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_KEY);
}

async function apiFetch(path, options = {}) {
    const token = getToken();
    const headers = Object.assign(
        { "Content-Type": "application/json" },
        options.headers || {}
    );
    if (token) {
        headers["Authorization"] = `Bearer ${token}`;
    }

    const response = await fetch(`${API_BASE}${path}`, Object.assign({}, options, { headers }));
    let data = {};
    try {
        data = await response.json();
    } catch {
        data = {};
    }

    if (response.status === 401 && !path.includes("/api/login")) {
        clearSession();
        window.location.href = "login.html";
        throw new Error("Session expired. Redirecting to login.");
    }

    if (!response.ok) {
        const err = new Error(data.error || `Request failed (${response.status})`);
        err.status = response.status;
        err.data = data;
        throw err;
    }

    return data;
}

function showToast(message, type = "info") {
    let container = document.getElementById("toastContainer");
    if (!container) {
        container = document.createElement("div");
        container.id = "toastContainer";
        container.className = "toast-container position-fixed bottom-0 end-0 p-3";
        container.style.zIndex = "1080";
        document.body.appendChild(container);
    }

    const bgMap = {
        success: "text-bg-success",
        error: "text-bg-danger",
        warning: "text-bg-warning",
        info: "text-bg-primary",
    };

    const toastEl = document.createElement("div");
    toastEl.className = `toast align-items-center ${bgMap[type] || "text-bg-primary"} border-0`;
    toastEl.setAttribute("role", "alert");
    toastEl.innerHTML = `
        <div class="d-flex">
            <div class="toast-body">${escapeHtml(message)}</div>
            <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button>
        </div>
    `;
    container.appendChild(toastEl);
    const toast = new bootstrap.Toast(toastEl, { delay: 3200 });
    toast.show();
    toastEl.addEventListener("hidden.bs.toast", () => toastEl.remove());
}

function renderStatusBadge(status) {
    const norm = (status || "UNKNOWN").toUpperCase();
    const clsMap = {
        UP: "status-up",
        DOWN: "status-down",
        WARNING: "status-warning",
        UNKNOWN: "status-unknown",
    };
    const cls = clsMap[norm] || "status-unknown";
    return `<span class="status-badge ${cls}"><span class="status-dot"></span>${escapeHtml(norm)}</span>`;
}

function renderSeverityBadge(severity) {
    const s = (severity || "INFO").toUpperCase();
    const map = {
        SUCCESS: "bg-success-subtle text-success border border-success-subtle",
        ERROR: "bg-danger-subtle text-danger border border-danger-subtle",
        WARNING: "bg-warning-subtle text-warning border border-warning-subtle",
        INFO: "bg-info-subtle text-info border border-info-subtle",
    };
    return `<span class="badge ${map[s] || map.INFO}">${escapeHtml(s)}</span>`;
}

// ---------------------------------------------------------------------------
// Shared Navigation Shell
// ---------------------------------------------------------------------------

function initShell(activePage, pageTitle, onRefresh) {
    if (!getToken()) {
        window.location.href = "login.html";
        return false;
    }

    const user = getUser() || { username: "admin" };
    const navItems = [
        { id: "dashboard", href: "dashboard.html", icon: "bi-grid-1x2-fill", label: "Dashboard" },
        { id: "servers", href: "servers.html", icon: "bi-hdd-stack-fill", label: "Server Management" },
        { id: "monitoring", href: "monitoring.html", icon: "bi-activity", label: "Server Monitoring" },
        { id: "load-distribution", href: "load-distribution.html", icon: "bi-diagram-3-fill", label: "Load & DNS Routing" },
        { id: "analytics", href: "analytics.html", icon: "bi-bar-chart-line-fill", label: "Analytics" },
        { id: "logs", href: "logs.html", icon: "bi-journal-text", label: "Activity Logs" },
    ];

    const sidebarEl = document.getElementById("sidebarMount");
    if (sidebarEl) {
        sidebarEl.innerHTML = `
            <div class="sidebar-backdrop" id="sidebarBackdrop"></div>
            <aside class="sidebar" id="appSidebar">
                <div class="sidebar-brand">
                    <div class="brand-icon"><i class="bi bi-hdd-network-fill"></i></div>
                    <div>
                        <div class="brand-title">DNS-LB Monitor</div>
                        <div class="brand-subtitle">Cloud Traffic Control</div>
                    </div>
                </div>
                <nav class="sidebar-nav">
                    <div class="nav-section-label">Operations</div>
                    ${navItems
                        .map(
                            (item) => `
                        <a href="${item.href}" class="sidebar-link ${activePage === item.id ? "active" : ""}">
                            <i class="bi ${item.icon}"></i>
                            <span>${item.label}</span>
                        </a>`
                        )
                        .join("")}
                </nav>
                <div class="sidebar-footer">
                    <div class="d-flex align-items-center justify-content-between mb-2">
                        <span class="text-secondary">Admin User</span>
                        <span class="badge bg-primary-subtle text-info border border-info-subtle mono">${escapeHtml(user.username)}</span>
                    </div>
                    <button id="logoutBtn" class="btn btn-sm btn-outline-danger w-100">
                        <i class="bi bi-box-arrow-right me-1"></i> Sign Out
                    </button>
                </div>
            </aside>
        `;
    }

    const topbarEl = document.getElementById("topbarMount");
    if (topbarEl) {
        topbarEl.innerHTML = `
            <header class="topbar">
                <div class="d-flex align-items-center gap-3">
                    <button class="btn btn-sm btn-outline-info d-lg-none" id="mobileMenuBtn" aria-label="Toggle Menu">
                        <i class="bi bi-list fs-5"></i>
                    </button>
                    <div>
                        <h1 class="h5 mb-0 fw-bold">${escapeHtml(pageTitle)}</h1>
                        <div class="small text-secondary" id="lastUpdatedLabel">Connecting to telemetry...</div>
                    </div>
                </div>
                <div class="d-flex align-items-center gap-2 flex-wrap">
                    <span class="status-badge status-up d-none d-sm-inline-flex" id="monitorLiveBadge">
                        <span class="status-dot"></span> Monitor Active
                    </span>
                    <button class="btn btn-sm btn-outline-info" id="toggleAutoRefreshBtn" title="Toggle 5s Auto-Refresh">
                        <i class="bi bi-arrow-repeat me-1"></i> Auto: ON
                    </button>
                    <button class="btn btn-sm btn-primary" id="manualRefreshBtn">
                        <i class="bi bi-clockwise me-1"></i> Refresh
                    </button>
                </div>
            </header>
        `;
    }

    // Mobile drawer toggle
    const sidebar = document.getElementById("appSidebar");
    const backdrop = document.getElementById("sidebarBackdrop");
    const mobileBtn = document.getElementById("mobileMenuBtn");
    if (mobileBtn && sidebar && backdrop) {
        mobileBtn.addEventListener("click", () => {
            sidebar.classList.toggle("open");
            backdrop.classList.toggle("show");
        });
        backdrop.addEventListener("click", () => {
            sidebar.classList.remove("open");
            backdrop.classList.remove("show");
        });
    }

    // Logout handler
    const logoutBtn = document.getElementById("logoutBtn");
    if (logoutBtn) {
        logoutBtn.addEventListener("click", async () => {
            try {
                await apiFetch("/api/logout", { method: "POST" });
            } catch {
                // ignore logout network errors
            }
            clearSession();
            window.location.href = "login.html";
        });
    }

    // Refresh & Auto-Refresh
    const refreshBtn = document.getElementById("manualRefreshBtn");
    if (refreshBtn && onRefresh) {
        refreshBtn.addEventListener("click", () => onRefresh());
    }

    const autoBtn = document.getElementById("toggleAutoRefreshBtn");
    if (autoBtn && onRefresh) {
        autoBtn.addEventListener("click", () => {
            autoRefreshEnabled = !autoRefreshEnabled;
            autoBtn.innerHTML = `<i class="bi bi-arrow-repeat me-1"></i> Auto: ${autoRefreshEnabled ? "ON" : "OFF"}`;
            autoBtn.classList.toggle("btn-outline-info", autoRefreshEnabled);
            autoBtn.classList.toggle("btn-outline-secondary", !autoRefreshEnabled);
        });
        autoRefreshTimer = setInterval(() => {
            if (autoRefreshEnabled) onRefresh();
        }, 5000);
    }

    return true;
}

function updateTopbarTimestamp(monitorCfg) {
    const lbl = document.getElementById("lastUpdatedLabel");
    if (lbl) {
        lbl.textContent = `Last synced: ${new Date().toLocaleTimeString()}`;
    }
    const badge = document.getElementById("monitorLiveBadge");
    if (badge && monitorCfg) {
        if (monitorCfg.paused) {
            badge.className = "status-badge status-warning d-none d-sm-inline-flex";
            badge.innerHTML = `<span class="status-dot"></span> Monitor Paused`;
        } else {
            badge.className = "status-badge status-up d-none d-sm-inline-flex";
            badge.innerHTML = `<span class="status-dot"></span> Monitor Active (${monitorCfg.interval_seconds}s)`;
        }
    }
}

// ---------------------------------------------------------------------------
// Chart.js Helpers
// ---------------------------------------------------------------------------

Chart.defaults.color = "#94a3b8";
Chart.defaults.borderColor = "rgba(56, 189, 248, 0.12)";
Chart.defaults.font.family = '"Inter", sans-serif';

const SERIES_COLORS = ["#38bdf8", "#10b981", "#6366f1", "#f59e0b", "#ec4899", "#14b8a6"];

function buildAlignedTimeline(entries, maxPoints = 20) {
    const byServer = {};
    entries.forEach((pt) => {
        if (!byServer[pt.server_name]) byServer[pt.server_name] = [];
        byServer[pt.server_name].push(pt);
    });
    const serverNames = Object.keys(byServer);
    const maxLen = Math.min(
        maxPoints,
        Math.max(0, ...serverNames.map((n) => byServer[n].length))
    );
    const refServer = serverNames.reduce(
        (best, cur) => (!best || byServer[cur].length > byServer[best].length ? cur : best),
        null
    );
    const labels = refServer
        ? byServer[refServer]
              .slice(-maxLen)
              .map((pt) => (pt.checked_at.split(" ")[1] || pt.checked_at))
        : [];
    const datasets = serverNames.map((name, idx) => ({
        label: name,
        data: byServer[name]
            .slice(-maxLen)
            .map((pt) => (pt.status === "DOWN" ? null : pt.response_time)),
        borderColor: SERIES_COLORS[idx % SERIES_COLORS.length],
        backgroundColor: "transparent",
        tension: 0.3,
        spanGaps: false,
    }));
    return { labels, datasets };
}

function upsertChart(canvasId, config) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return null;
    if (charts[canvasId]) {
        charts[canvasId].data = config.data;
        if (config.options) charts[canvasId].options = config.options;
        charts[canvasId].update("none");
        return charts[canvasId];
    }
    charts[canvasId] = new Chart(canvas.getContext("2d"), config);
    return charts[canvasId];
}

// ---------------------------------------------------------------------------
// 1. Login Page Controller
// ---------------------------------------------------------------------------

function initLoginPage() {
    if (getToken()) {
        window.location.href = "dashboard.html";
        return;
    }
    const form = document.getElementById("loginForm");
    const errBox = document.getElementById("loginError");
    const submitBtn = document.getElementById("loginSubmitBtn");

    form.addEventListener("submit", async (e) => {
        e.preventDefault();
        errBox.classList.add("d-none");

        const username = document.getElementById("usernameInput").value.trim();
        const password = document.getElementById("passwordInput").value;

        if (!username || !password) {
            errBox.textContent = "Please enter both username and password.";
            errBox.classList.remove("d-none");
            return;
        }

        submitBtn.disabled = true;
        submitBtn.innerHTML = `<span class="spinner-border spinner-border-sm me-2"></span>Authenticating...`;

        try {
            const res = await apiFetch("/api/login", {
                method: "POST",
                body: JSON.stringify({ username, password }),
            });
            saveSession(res.token, res.user);
            window.location.href = "dashboard.html";
        } catch (err) {
            errBox.textContent = err.message || "Invalid credentials.";
            errBox.classList.remove("d-none");
        } finally {
            submitBtn.disabled = false;
            submitBtn.innerHTML = `<i class="bi bi-shield-lock me-2"></i>Sign In to Dashboard`;
        }
    });
}

// ---------------------------------------------------------------------------
// 2. Main Dashboard Controller
// ---------------------------------------------------------------------------

function initDashboardPage() {
    if (!initShell("dashboard", "System Overview Dashboard", loadDashboard)) return;

    document.getElementById("quickSendReqBtn").addEventListener("click", async () => {
        try {
            const res = await apiFetch("/api/load-balance/next");
            const srv = res.assigned_server;
            showToast(
                `Request #${res.request_id} routed to ${srv.server_name} (${srv.ip_address}:${srv.port}) in ${res.response_time_ms} ms`,
                "success"
            );
            loadDashboard();
        } catch (err) {
            showToast(err.message, "error");
            loadDashboard();
        }
    });

    document.getElementById("quickHealthCheckBtn").addEventListener("click", async () => {
        try {
            const res = await apiFetch("/api/monitoring/check-now", { method: "POST" });
            showToast(res.message, "info");
            loadDashboard();
        } catch (err) {
            showToast(err.message, "error");
        }
    });

    document.getElementById("quickDnsResolveBtn").addEventListener("click", async () => {
        try {
            const res = await apiFetch("/api/dns/resolve");
            const rec = res.primary_record;
            showToast(
                `DNS ${res.domain} -> ${rec.ip_address}:${rec.port} (${rec.server_name}) [TTL ${res.ttl}s]`,
                "info"
            );
            loadDashboard();
        } catch (err) {
            showToast(err.message, "error");
        }
    });

    loadDashboard();
}

async function loadDashboard() {
    try {
        const data = await apiFetch("/api/dashboard");
        const s = data.summary;
        updateTopbarTimestamp(data.monitor);

        document.getElementById("kpiTotalServers").textContent = s.total_servers;
        document.getElementById("kpiActiveServers").textContent = s.active_servers;
        document.getElementById("kpiInactiveServers").textContent = s.inactive_servers;
        document.getElementById("kpiTotalRequests").textContent = s.total_requests;
        document.getElementById("kpiAvgResponse").textContent = `${s.average_response_time} ms`;
        document.getElementById("kpiAvailability").textContent = `${s.availability_percentage}%`;

        // Servers status table
        const tbody = document.getElementById("dashboardServersBody");
        if (!data.servers.length) {
            tbody.innerHTML = `<tr><td colspan="6" class="text-center text-secondary py-4">No servers registered.</td></tr>`;
        } else {
            tbody.innerHTML = data.servers
                .map(
                    (srv) => `
                <tr>
                    <td class="fw-semibold">${escapeHtml(srv.server_name)}</td>
                    <td class="mono text-info">${escapeHtml(srv.ip_address)}:${srv.port}</td>
                    <td>${renderStatusBadge(srv.status)}</td>
                    <td class="mono">${srv.status === "DOWN" ? "--" : `${srv.response_time} ms`}</td>
                    <td>${srv.uptime_percentage}%</td>
                    <td class="small text-secondary mono">${escapeHtml(srv.last_checked || "Pending")}</td>
                </tr>`
                )
                .join("");
        }

        // Charts: Request Distribution Doughnut & Response Time Bar
        const distLabels = data.servers.map((srv) => srv.server_name);
        const distCounts = data.servers.map((srv) => srv.requests_handled || 0);

        upsertChart("dashDistributionChart", {
            type: "doughnut",
            data: {
                labels: distLabels,
                datasets: [
                    {
                        data: distCounts,
                        backgroundColor: SERIES_COLORS.slice(0, distLabels.length),
                        borderColor: "#0e1629",
                        borderWidth: 2,
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: {
                    legend: { position: "bottom", labels: { color: "#cbd5e1", padding: 14 } },
                },
            },
        });

        upsertChart("dashLatencyChart", {
            type: "bar",
            data: {
                labels: data.servers.map((srv) => srv.server_name),
                datasets: [
                    {
                        label: "Current Health Latency (ms)",
                        data: data.servers.map((srv) => (srv.status === "DOWN" ? 0 : srv.response_time)),
                        backgroundColor: data.servers.map((srv) =>
                            srv.status === "UP"
                                ? "rgba(16, 185, 129, 0.75)"
                                : srv.status === "WARNING"
                                ? "rgba(245, 158, 11, 0.75)"
                                : "rgba(239, 68, 68, 0.55)"
                        ),
                        borderRadius: 6,
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                scales: { y: { beginAtZero: true, title: { display: true, text: "ms" } } },
                plugins: { legend: { display: false } },
            },
        });

        // Recent Requests
        const reqBody = document.getElementById("dashboardRecentRequests");
        if (!data.recent_requests.length) {
            reqBody.innerHTML = `<tr><td colspan="4" class="text-center text-secondary py-3">No requests routed yet.</td></tr>`;
        } else {
            reqBody.innerHTML = data.recent_requests
                .map(
                    (r) => `
                <tr>
                    <td class="mono small text-secondary">${escapeHtml(r.request_time)}</td>
                    <td><span class="badge bg-primary-subtle text-info">${escapeHtml(r.request_type)}</span></td>
                    <td class="small">${escapeHtml(r.assigned_server || "None (503)")}</td>
                    <td class="mono small">${r.response_status} (${r.response_time} ms)</td>
                </tr>`
                )
                .join("");
        }

        // Recent Logs
        const logList = document.getElementById("dashboardRecentLogs");
        if (!data.recent_logs.length) {
            logList.innerHTML = `<div class="text-secondary small">No activity logs recorded.</div>`;
        } else {
            logList.innerHTML = data.recent_logs
                .map(
                    (l) => `
                <div class="border-bottom border-secondary border-opacity-25 py-2">
                    <div class="d-flex justify-content-between align-items-center mb-1">
                        ${renderSeverityBadge(l.severity)}
                        <span class="mono small text-muted">${escapeHtml(l.timestamp)}</span>
                    </div>
                    <div class="small fw-semibold text-info">${escapeHtml(l.event)}</div>
                    <div class="small text-secondary">${escapeHtml(l.description)}</div>
                </div>`
                )
                .join("");
        }
    } catch (err) {
        console.error(err);
    }
}

// ---------------------------------------------------------------------------
// 3. Server Management Page Controller
// ---------------------------------------------------------------------------

let serverModalInstance = null;

function initServersPage() {
    if (!initShell("servers", "Server Management", loadServers)) return;

    const modalEl = document.getElementById("serverFormModal");
    serverModalInstance = new bootstrap.Modal(modalEl);

    document.getElementById("openAddServerBtn").addEventListener("click", () => {
        document.getElementById("serverModalTitle").textContent = "Add Backend Server";
        document.getElementById("serverIdInput").value = "";
        document.getElementById("serverNameInput").value = "";
        document.getElementById("serverIpInput").value = "127.0.0.1";
        document.getElementById("serverPortInput").value = "";
        document.getElementById("serverEndpointInput").value = "/health";
        document.getElementById("serverWeightInput").value = "1";
        document.getElementById("serverFormError").classList.add("d-none");
        serverModalInstance.show();
    });

    document.getElementById("serverForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        const errEl = document.getElementById("serverFormError");
        errEl.classList.add("d-none");

        const id = document.getElementById("serverIdInput").value;
        const payload = {
            server_name: document.getElementById("serverNameInput").value.trim(),
            ip_address: document.getElementById("serverIpInput").value.trim(),
            port: parseInt(document.getElementById("serverPortInput").value, 10),
            health_endpoint: document.getElementById("serverEndpointInput").value.trim() || "/health",
            weight: parseInt(document.getElementById("serverWeightInput").value, 10) || 1,
        };

        if (!payload.server_name || !payload.ip_address || Number.isNaN(payload.port)) {
            errEl.textContent = "Please fill in Server Name, IP Address, and a valid Port (1-65535).";
            errEl.classList.remove("d-none");
            return;
        }

        try {
            if (id) {
                await apiFetch(`/api/servers/${id}`, {
                    method: "PUT",
                    body: JSON.stringify(payload),
                });
                showToast("Server updated and health checked.", "success");
            } else {
                await apiFetch("/api/servers", {
                    method: "POST",
                    body: JSON.stringify(payload),
                });
                showToast("Server added and health checked.", "success");
            }
            serverModalInstance.hide();
            loadServers();
        } catch (err) {
            errEl.textContent = err.message;
            errEl.classList.remove("d-none");
        }
    });

    loadServers();
}

let _serversById = {};

async function loadServers() {
    try {
        const data = await apiFetch("/api/servers");
        updateTopbarTimestamp();
        const tbody = document.getElementById("serversTableBody");
        if (!data.servers.length) {
            _serversById = {};
            tbody.innerHTML = `<tr><td colspan="9" class="text-center text-secondary py-4">No servers configured. Click "Add Server" to register one.</td></tr>`;
            return;
        }

        _serversById = Object.fromEntries(data.servers.map((srv) => [srv.id, srv]));

        tbody.innerHTML = data.servers
            .map(
                (srv) => `
            <tr>
                <td class="mono text-muted">#${srv.id}</td>
                <td class="fw-semibold">${escapeHtml(srv.server_name)}</td>
                <td class="mono text-info">${escapeHtml(srv.ip_address)}</td>
                <td class="mono">${srv.port}</td>
                <td class="mono small text-secondary">${escapeHtml(srv.health_endpoint)}</td>
                <td>${renderStatusBadge(srv.status)}</td>
                <td class="mono">${srv.status === "DOWN" ? "--" : `${srv.response_time} ms`}</td>
                <td class="small mono text-secondary">${escapeHtml(srv.last_checked || "Never")}</td>
                <td class="text-end text-nowrap">
                    <button class="btn btn-sm btn-outline-info me-1" onclick="checkOneServer(${srv.id})" title="Run Health Check">
                        <i class="bi bi-heart-pulse"></i>
                    </button>
                    <button class="btn btn-sm btn-outline-warning me-1" onclick="openEditServer(${srv.id})" title="Edit Server">
                        <i class="bi bi-pencil-square"></i>
                    </button>
                    <button class="btn btn-sm btn-outline-danger" onclick="deleteOneServer(${srv.id})" title="Delete Server">
                        <i class="bi bi-trash"></i>
                    </button>
                </td>
            </tr>`
            )
            .join("");
    } catch (err) {
        console.error(err);
    }
}

window.openEditServer = function (id) {
    const srv = _serversById[id];
    if (!srv) return;
    document.getElementById("serverModalTitle").textContent = `Edit ${srv.server_name}`;
    document.getElementById("serverIdInput").value = srv.id;
    document.getElementById("serverNameInput").value = srv.server_name;
    document.getElementById("serverIpInput").value = srv.ip_address;
    document.getElementById("serverPortInput").value = srv.port;
    document.getElementById("serverEndpointInput").value = srv.health_endpoint || "/health";
    document.getElementById("serverWeightInput").value = srv.weight || 1;
    document.getElementById("serverFormError").classList.add("d-none");
    serverModalInstance.show();
};

window.checkOneServer = async function (id) {
    try {
        const res = await apiFetch(`/api/servers/${id}/check`, { method: "POST" });
        const cr = res.check_result;
        showToast(
            `${cr.server_name}: ${cr.status} (${cr.response_time} ms)`,
            cr.status === "DOWN" ? "error" : cr.status === "WARNING" ? "warning" : "success"
        );
        loadServers();
    } catch (err) {
        showToast(err.message, "error");
    }
};

window.deleteOneServer = async function (id) {
    const srv = _serversById[id];
    const name = srv ? srv.server_name : `#${id}`;
    if (!confirm(`Delete server "${name}"? This will also remove it from active load distribution.`)) {
        return;
    }
    try {
        await apiFetch(`/api/servers/${id}`, { method: "DELETE" });
        showToast(`Deleted server "${name}".`, "warning");
        loadServers();
    } catch (err) {
        showToast(err.message, "error");
    }
};

// ---------------------------------------------------------------------------
// 4. Server Monitoring Page Controller
// ---------------------------------------------------------------------------

function initMonitoringPage() {
    if (!initShell("monitoring", "Server Availability Monitoring", loadMonitoring)) return;

    document.getElementById("monCheckNowBtn").addEventListener("click", async () => {
        try {
            const res = await apiFetch("/api/monitoring/check-now", { method: "POST" });
            showToast(res.message, "info");
            loadMonitoring();
        } catch (err) {
            showToast(err.message, "error");
        }
    });

    document.getElementById("monIntervalSelect").addEventListener("change", async (e) => {
        try {
            await apiFetch("/api/monitoring/config", {
                method: "POST",
                body: JSON.stringify({ interval_seconds: parseInt(e.target.value, 10) }),
            });
            showToast(`Monitoring interval set to ${e.target.value}s.`, "success");
            loadMonitoring();
        } catch (err) {
            showToast(err.message, "error");
        }
    });

    document.getElementById("monPauseToggleBtn").addEventListener("click", async () => {
        const btn = document.getElementById("monPauseToggleBtn");
        const willPause = btn.dataset.paused !== "true";
        try {
            await apiFetch("/api/monitoring/config", {
                method: "POST",
                body: JSON.stringify({ paused: willPause }),
            });
            showToast(willPause ? "Monitoring paused." : "Monitoring resumed.", "info");
            loadMonitoring();
        } catch (err) {
            showToast(err.message, "error");
        }
    });

    document.getElementById("monServerFilter").addEventListener("change", () => loadMonitoring());
    loadMonitoring();
}

async function loadMonitoring() {
    try {
        const filterSelect = document.getElementById("monServerFilter");
        const selectedServerId = filterSelect.value;
        const query = selectedServerId ? `?server_id=${encodeURIComponent(selectedServerId)}&limit=80` : "?limit=80";
        const data = await apiFetch(`/api/monitoring${query}`);
        updateTopbarTimestamp(data.monitor);

        // Update controls
        document.getElementById("monIntervalSelect").value = String(data.monitor.interval_seconds);
        const pauseBtn = document.getElementById("monPauseToggleBtn");
        pauseBtn.dataset.paused = String(data.monitor.paused);
        pauseBtn.innerHTML = data.monitor.paused
            ? `<i class="bi bi-play-fill me-1"></i>Resume Monitor`
            : `<i class="bi bi-pause-fill me-1"></i>Pause Monitor`;
        pauseBtn.className = data.monitor.paused
            ? "btn btn-sm btn-success"
            : "btn btn-sm btn-outline-warning";

        // Populate filter dropdown once or preserve selection
        const currentOpts = Array.from(filterSelect.options).map((o) => o.value);
        if (currentOpts.length <= 1 && data.servers.length) {
            data.servers.forEach((srv) => {
                const opt = document.createElement("option");
                opt.value = String(srv.id);
                opt.textContent = `${srv.server_name} (${srv.ip_address}:${srv.port})`;
                filterSelect.appendChild(opt);
            });
            filterSelect.value = selectedServerId;
        }

        // Render live status cards
        const cardsWrap = document.getElementById("monServerCards");
        cardsWrap.innerHTML = data.servers
            .map(
                (srv) => `
            <div class="col-md-6 col-xl-4">
                <div class="cloud-card p-3 h-100">
                    <div class="d-flex justify-content-between align-items-start mb-2">
                        <div>
                            <div class="fw-bold">${escapeHtml(srv.server_name)}</div>
                            <div class="mono small text-info">${escapeHtml(srv.ip_address)}:${srv.port}${escapeHtml(srv.health_endpoint)}</div>
                        </div>
                        ${renderStatusBadge(srv.status)}
                    </div>
                    <div class="row g-2 mt-2 small">
                        <div class="col-4">
                            <div class="text-muted">Latency</div>
                            <div class="mono fw-semibold">${srv.status === "DOWN" ? "--" : `${srv.response_time} ms`}</div>
                        </div>
                        <div class="col-4">
                            <div class="text-muted">Uptime</div>
                            <div class="mono fw-semibold">${srv.uptime_percentage}%</div>
                        </div>
                        <div class="col-4">
                            <div class="text-muted">Failures</div>
                            <div class="mono fw-semibold ${srv.consecutive_failures > 0 ? "text-danger" : ""}">${srv.consecutive_failures}</div>
                        </div>
                    </div>
                    <div class="mt-2 pt-2 border-top border-secondary border-opacity-25 small text-secondary mono">
                        Last checked: ${escapeHtml(srv.last_checked || "Pending")}
                    </div>
                </div>
            </div>`
            )
            .join("");

        // Render Availability History Table
        const histBody = document.getElementById("monHistoryBody");
        if (!data.history.length) {
            histBody.innerHTML = `<tr><td colspan="6" class="text-center text-secondary py-4">No health check history yet.</td></tr>`;
        } else {
            histBody.innerHTML = data.history
                .map(
                    (h) => `
                <tr>
                    <td class="mono small text-secondary">${escapeHtml(h.checked_at)}</td>
                    <td class="fw-semibold">${escapeHtml(h.server_name)}</td>
                    <td>${renderStatusBadge(h.status)}</td>
                    <td class="mono">${h.status_code || "--"}</td>
                    <td class="mono">${h.response_time} ms</td>
                    <td class="small text-secondary">${escapeHtml(h.error_message || "OK")}</td>
                </tr>`
                )
                .join("");
        }

        // Real-time timeline chart from monitoring_history
        const timeline = buildAlignedTimeline([...data.history].reverse(), 20);
        upsertChart("monTimelineChart", {
            type: "line",
            data: timeline,
            options: {
                responsive: true,
                maintainAspectRatio: false,
                scales: { y: { beginAtZero: true, title: { display: true, text: "Response Time (ms)" } } },
                plugins: { legend: { position: "top" } },
            },
        });
    } catch (err) {
        console.error(err);
    }
}

// ---------------------------------------------------------------------------
// 5. Load Distribution & DNS Page Controller
// ---------------------------------------------------------------------------

function initLoadDistributionPage() {
    if (!initShell("load-distribution", "Round Robin Load & DNS Distribution", loadDistribution)) return;

    document.getElementById("lbSendOneBtn").addEventListener("click", async () => {
        try {
            const res = await apiFetch("/api/load-balance/next");
            const srv = res.assigned_server;
            showToast(`Routed request #${res.request_id} -> ${srv.server_name} (${res.response_time_ms} ms)`, "success");
            renderLatestDispatch(res);
            loadDistribution();
        } catch (err) {
            showToast(err.message, "error");
            loadDistribution();
        }
    });

    document.getElementById("lbSendBurstBtn").addEventListener("click", async () => {
        const count = parseInt(document.getElementById("lbBurstCount").value, 10) || 6;
        try {
            const res = await apiFetch("/api/load-balance/burst", {
                method: "POST",
                body: JSON.stringify({ count }),
            });
            showToast(`Dispatched ${res.count} Round Robin requests.`, "info");
            if (res.results.length) renderLatestDispatch(res.results[res.results.length - 1]);
            loadDistribution();
        } catch (err) {
            showToast(err.message, "error");
        }
    });

    document.getElementById("dnsResolveBtn").addEventListener("click", async () => {
        const domain = document.getElementById("dnsQueryDomainInput").value.trim();
        const q = domain ? `?domain=${encodeURIComponent(domain)}` : "";
        try {
            const res = await apiFetch(`/api/dns/resolve${q}`);
            document.getElementById("dnsResolveOutput").textContent = JSON.stringify(res, null, 2);
            showToast(`DNS resolved ${res.domain} -> ${res.primary_record.ip_address}:${res.primary_record.port}`, "success");
            loadDistribution();
        } catch (err) {
            document.getElementById("dnsResolveOutput").textContent = JSON.stringify(err.data || { error: err.message }, null, 2);
            showToast(err.message, "error");
        }
    });

    document.getElementById("dnsConfigForm").addEventListener("submit", async (e) => {
        e.preventDefault();
        const payload = {
            domain_name: document.getElementById("cfgDomainInput").value.trim(),
            ttl: parseInt(document.getElementById("cfgTtlInput").value, 10),
            integration_mode: document.getElementById("cfgModeSelect").value,
            external_provider: document.getElementById("cfgProviderSelect").value,
            external_zone_id: document.getElementById("cfgZoneIdInput").value.trim(),
            external_api_endpoint: document.getElementById("cfgWebhookInput").value.trim(),
        };
        try {
            await apiFetch("/api/dns/config", {
                method: "PUT",
                body: JSON.stringify(payload),
            });
            showToast("DNS configuration saved and pool synchronized.", "success");
            loadDistribution();
        } catch (err) {
            showToast(err.message, "error");
        }
    });

    document.getElementById("dnsSyncBtn").addEventListener("click", async () => {
        try {
            const res = await apiFetch("/api/dns/sync", { method: "POST" });
            showToast(res.dns_status.external_integration.message || "DNS pool synced.", "info");
            loadDistribution();
        } catch (err) {
            showToast(err.message, "error");
        }
    });

    loadDistribution();
}

function renderLatestDispatch(res) {
    const box = document.getElementById("lbLatestTrace");
    if (!box) return;
    box.textContent = JSON.stringify(res, null, 2);
}

async function loadDistribution() {
    try {
        const [lbData, dnsData] = await Promise.all([
            apiFetch("/api/load-balance/status"),
            apiFetch("/api/dns/status"),
        ]);
        updateTopbarTimestamp();

        const pool = lbData.pool;
        const poolEl = document.getElementById("lbPoolVisual");
        const nextId = pool.next_target ? pool.next_target.id : null;

        const healthyPills = pool.healthy_servers.map(
            (s) => `
            <div class="pool-pill ${s.id === nextId ? "next-up" : ""}">
                ${renderStatusBadge(s.status)}
                <span class="fw-semibold">${escapeHtml(s.server_name)}</span>
                <span class="mono small text-info">${escapeHtml(s.ip_address)}:${s.port}</span>
                ${s.id === nextId ? '<span class="badge bg-info text-dark">NEXT</span>' : ""}
            </div>`
        );
        const downPills = pool.excluded_servers.map(
            (s) => `
            <div class="pool-pill opacity-75">
                ${renderStatusBadge(s.status)}
                <span class="fw-semibold">${escapeHtml(s.server_name)}</span>
                <span class="mono small text-secondary">${escapeHtml(s.ip_address)}:${s.port}</span>
                <span class="badge bg-danger-subtle text-danger">SKIPPED</span>
            </div>`
        );
        poolEl.innerHTML = healthyPills.concat(downPills).join("") || `<span class="text-secondary">No servers configured.</span>`;

        // Distribution stats table
        const statsBody = document.getElementById("lbStatsBody");
        const total = lbData.stats.total_requests || 0;
        statsBody.innerHTML = lbData.stats.distribution.length
            ? lbData.stats.distribution
                  .map((d) => {
                      const pct = total > 0 ? ((d.count / total) * 100).toFixed(1) : "0.0";
                      return `
                    <tr>
                        <td class="fw-semibold">${escapeHtml(d.server_label)}</td>
                        <td class="mono">${d.count}</td>
                        <td class="mono">${pct}%</td>
                        <td class="mono">${d.avg_latency.toFixed(2)} ms</td>
                    </tr>`;
                  })
                  .join("")
            : `<tr><td colspan="4" class="text-center text-secondary py-3">No requests recorded yet.</td></tr>`;

        // Recent requests trace table
        const reqBody = document.getElementById("lbRequestsBody");
        reqBody.innerHTML = lbData.recent_requests.length
            ? lbData.recent_requests
                  .map(
                      (r) => `
                <tr>
                    <td class="mono text-muted">#${r.id}</td>
                    <td class="mono small text-secondary">${escapeHtml(r.request_time)}</td>
                    <td><span class="badge bg-primary-subtle text-info">${escapeHtml(r.request_type)}</span></td>
                    <td>${escapeHtml(r.assigned_server || "Unassigned")}</td>
                    <td class="mono">${r.response_status}</td>
                    <td class="mono">${r.response_time} ms</td>
                </tr>`
                  )
                  .join("")
            : `<tr><td colspan="6" class="text-center text-secondary py-3">Click "Send Request" or "Send Burst" to test Round Robin routing.</td></tr>`;

        // DNS Status & Config population (don't overwrite focused inputs)
        const cfg = dnsData.config;
        if (document.activeElement.tagName !== "INPUT" && document.activeElement.tagName !== "SELECT") {
            document.getElementById("cfgDomainInput").value = cfg.domain_name;
            document.getElementById("cfgTtlInput").value = cfg.ttl;
            document.getElementById("cfgModeSelect").value = cfg.integration_mode;
            document.getElementById("cfgProviderSelect").value = cfg.external_provider;
            document.getElementById("cfgZoneIdInput").value = cfg.external_zone_id || "";
            document.getElementById("cfgWebhookInput").value = cfg.external_api_endpoint || "";
            if (!document.getElementById("dnsQueryDomainInput").value) {
                document.getElementById("dnsQueryDomainInput").value = cfg.domain_name;
            }
        }

        const udp = dnsData.udp_dns_server;
        document.getElementById("dnsUdpStatus").innerHTML = udp.running
            ? `${renderStatusBadge("UP")} <span class="mono small ms-2">${udp.host}:${udp.port}</span>`
            : `${renderStatusBadge("DOWN")} <span class="small text-danger ms-2">${escapeHtml(udp.error || "Stopped")}</span>`;
        document.getElementById("dnsNslookupCmd").textContent = udp.test_command;
        document.getElementById("dnsIntegrationMsg").textContent = dnsData.external_integration.message;

        const dnsPoolBody = document.getElementById("dnsActiveRecordsBody");
        dnsPoolBody.innerHTML = dnsData.active_dns_pool.length
            ? dnsData.active_dns_pool
                  .map(
                      (rec) => `
                <tr>
                    <td class="mono text-info">${escapeHtml(cfg.domain_name)}</td>
                    <td><span class="badge bg-info-subtle text-info">A</span></td>
                    <td class="mono">${escapeHtml(rec.ip_address)} (port ${rec.port})</td>
                    <td>${escapeHtml(rec.server_name)}</td>
                    <td class="mono">${rec.ttl}s</td>
                    <td>${renderStatusBadge(rec.status)}</td>
                </tr>`
                  )
                  .join("")
            : `<tr><td colspan="6" class="text-center text-danger py-3">No healthy A records available (all servers DOWN).</td></tr>`;
    } catch (err) {
        console.error(err);
    }
}

// ---------------------------------------------------------------------------
// 6. Analytics Page Controller
// ---------------------------------------------------------------------------

function initAnalyticsPage() {
    if (!initShell("analytics", "Performance & Availability Analytics", loadAnalytics)) return;
    loadAnalytics();
}

async function loadAnalytics() {
    try {
        const data = await apiFetch("/api/analytics");
        updateTopbarTimestamp();
        const a = data.analytics;

        // 1. Requests handled by each server
        upsertChart("anaRequestsChart", {
            type: "bar",
            data: {
                labels: a.requests_per_server.map((s) => s.server_name),
                datasets: [
                    {
                        label: "Successful Requests Handled",
                        data: a.requests_per_server.map((s) => s.request_count),
                        backgroundColor: SERIES_COLORS.slice(0, a.requests_per_server.length),
                        borderRadius: 6,
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                scales: { y: { beginAtZero: true, ticks: { precision: 0 } } },
            },
        });

        // 2. Server Uptime & Downtime (Checks)
        upsertChart("anaUptimeChart", {
            type: "bar",
            data: {
                labels: a.uptime_stats.map((s) => s.server_name),
                datasets: [
                    {
                        label: "UP Checks",
                        data: a.uptime_stats.map((s) => s.up_checks || 0),
                        backgroundColor: "#10b981",
                    },
                    {
                        label: "WARNING Checks",
                        data: a.uptime_stats.map((s) => s.warning_checks || 0),
                        backgroundColor: "#f59e0b",
                    },
                    {
                        label: "DOWN Checks",
                        data: a.uptime_stats.map((s) => s.down_checks || 0),
                        backgroundColor: "#ef4444",
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                scales: { x: { stacked: true }, y: { stacked: true, beginAtZero: true } },
            },
        });

        // 3. Response Time Comparison (Health Avg vs Request Avg)
        upsertChart("anaLatencyCompChart", {
            type: "bar",
            data: {
                labels: a.requests_per_server.map((s) => s.server_name),
                datasets: [
                    {
                        label: "Current Health Latency (ms)",
                        data: a.requests_per_server.map((s) =>
                            s.status === "DOWN" ? 0 : s.current_response_time
                        ),
                        backgroundColor: "#38bdf8",
                        borderRadius: 5,
                    },
                    {
                        label: "Avg Request Latency (ms)",
                        data: a.requests_per_server.map((s) => Number(s.avg_request_latency.toFixed(2))),
                        backgroundColor: "#6366f1",
                        borderRadius: 5,
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                scales: { y: { beginAtZero: true, title: { display: true, text: "ms" } } },
            },
        });

        // 4. Real-Time Monitoring Timeline
        const timeline = buildAlignedTimeline(a.monitoring_timeline, 25);
        upsertChart("anaRealtimeChart", {
            type: "line",
            data: timeline,
            options: {
                responsive: true,
                maintainAspectRatio: false,
                scales: { y: { beginAtZero: true, title: { display: true, text: "Latency (ms)" } } },
            },
        });

        // Detailed Performance Table
        const reqById = Object.fromEntries(a.requests_per_server.map((r) => [r.id, r]));
        const perfBody = document.getElementById("anaSummaryTableBody");
        perfBody.innerHTML = a.uptime_stats
            .map((u) => {
                const reqRow = reqById[u.id] || {};
                const totalChecks = (u.up_checks || 0) + (u.warning_checks || 0) + (u.down_checks || 0);
                const uptimePct = totalChecks
                    ? ((((u.up_checks || 0) + (u.warning_checks || 0)) / totalChecks) * 100).toFixed(2)
                    : "0.00";
                return `
                <tr>
                    <td class="fw-semibold">${escapeHtml(u.server_name)}</td>
                    <td>${renderStatusBadge(reqRow.status || "UNKNOWN")}</td>
                    <td class="mono">${reqRow.request_count || 0}</td>
                    <td class="mono text-success">${u.up_checks || 0}</td>
                    <td class="mono text-danger">${u.down_checks || 0}</td>
                    <td class="mono">${uptimePct}%</td>
                    <td class="mono">${Number(u.avg_health_latency || 0).toFixed(2)} ms</td>
                    <td class="mono">${Number(u.max_health_latency || 0).toFixed(2)} ms</td>
                </tr>`;
            })
            .join("");
    } catch (err) {
        console.error(err);
    }
}

// ---------------------------------------------------------------------------
// 7. Activity Logs Page Controller
// ---------------------------------------------------------------------------

function initLogsPage() {
    if (!initShell("logs", "System & Traffic Activity Logs", loadLogs)) return;

    document.getElementById("logSeverityFilter").addEventListener("change", loadLogs);
    document.getElementById("logEventFilter").addEventListener("change", loadLogs);
    document.getElementById("logSearchInput").addEventListener("input", loadLogs);
    document.getElementById("clearLogsBtn").addEventListener("click", async () => {
        if (!confirm("Clear all activity log entries?")) return;
        try {
            await apiFetch("/api/logs", { method: "DELETE" });
            showToast("Activity logs cleared.", "warning");
            loadLogs();
        } catch (err) {
            showToast(err.message, "error");
        }
    });

    loadLogs();
}

async function loadLogs() {
    try {
        const severity = document.getElementById("logSeverityFilter").value;
        const event = document.getElementById("logEventFilter").value;
        const search = document.getElementById("logSearchInput").value.trim();

        const params = new URLSearchParams({ limit: "200" });
        if (severity !== "ALL") params.set("severity", severity);
        if (event !== "ALL") params.set("event", event);
        if (search) params.set("search", search);

        const data = await apiFetch(`/api/logs?${params.toString()}`);
        updateTopbarTimestamp();

        const tbody = document.getElementById("logsTableBody");
        if (!data.logs.length) {
            tbody.innerHTML = `<tr><td colspan="5" class="text-center text-secondary py-4">No matching log entries found.</td></tr>`;
            return;
        }
        tbody.innerHTML = data.logs
            .map(
                (l) => `
            <tr>
                <td class="mono text-muted">#${l.id}</td>
                <td class="mono small text-secondary text-nowrap">${escapeHtml(l.timestamp)}</td>
                <td>${renderSeverityBadge(l.severity)}</td>
                <td class="mono small fw-semibold text-info">${escapeHtml(l.event)}</td>
                <td class="small">${escapeHtml(l.description)}</td>
            </tr>`
            )
            .join("");
    } catch (err) {
        console.error(err);
    }
}

// ---------------------------------------------------------------------------
// Auto Bootstrap Based on data-page Attribute
// ---------------------------------------------------------------------------

document.addEventListener("DOMContentLoaded", () => {
    const page = document.body.dataset.page;
    if (page === "login") initLoginPage();
    else if (page === "dashboard") initDashboardPage();
    else if (page === "servers") initServersPage();
    else if (page === "monitoring") initMonitoringPage();
    else if (page === "load-distribution") initLoadDistributionPage();
    else if (page === "analytics") initAnalyticsPage();
    else if (page === "logs") initLogsPage();
});
