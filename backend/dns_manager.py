"""
DNS-Based Load Distribution Manager.

Clearly separates:
1. Local DNS Simulation & RFC-1035 Local UDP DNS Server (port 5353)
   - Maintains an up-to-date pool of healthy server IPs.
   - Serves Round Robin DNS responses while excluding DOWN servers.
2. External DNS Provider Integration Module (Cloudflare, AWS Route53, Custom Webhook)
   - Configurable adapter architecture for updating real public DNS zones.
"""

from abc import ABC, abstractmethod
import json
import os
import socket
import struct
import threading
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.request

from database import utc_now_iso
from models import ActivityLogModel, DnsConfigModel, RequestModel, ServerModel


class ExternalDNSProvider(ABC):
    """Abstract base class for real external DNS provider integrations."""

    @abstractmethod
    def sync_records(
        self, domain: str, ttl: int, healthy_servers: List[Dict[str, Any]], config: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Push the current healthy server IP pool to the external DNS provider."""


class CloudflareDNSAdapter(ExternalDNSProvider):
    """
    Cloudflare DNS API v4 Adapter.
    Requires environment variable CLOUDFLARE_API_TOKEN and external_zone_id in dns_config.
    """

    def sync_records(
        self, domain: str, ttl: int, healthy_servers: List[Dict[str, Any]], config: Dict[str, Any]
    ) -> Dict[str, Any]:
        token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
        zone_id = (config.get("external_zone_id") or "").strip()
        if not token or not zone_id:
            return {
                "synced": False,
                "provider": "Cloudflare",
                "mode": "DRY_RUN",
                "message": "Set CLOUDFLARE_API_TOKEN environment variable and Zone ID to push live A records.",
            }

        unique_ips = list(dict.fromkeys(s["ip_address"] for s in healthy_servers))
        api_base = f"https://api.cloudflare.com/client/v4/zones/{zone_id}/dns_records"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

        try:
            # Fetch existing A records for this domain
            list_req = urllib.request.Request(
                f"{api_base}?type=A&name={domain}", headers=headers, method="GET"
            )
            with urllib.request.urlopen(list_req, timeout=5) as resp:
                existing_data = json.loads(resp.read().decode("utf-8"))
            existing_records = existing_data.get("result", [])
            existing_by_ip = {rec["content"]: rec["id"] for rec in existing_records}

            # Delete A records for servers that are no longer healthy
            removed = []
            for ip, rec_id in existing_by_ip.items():
                if ip not in unique_ips:
                    del_req = urllib.request.Request(
                        f"{api_base}/{rec_id}", headers=headers, method="DELETE"
                    )
                    urllib.request.urlopen(del_req, timeout=5).close()
                    removed.append(ip)

            # Add A records for newly healthy servers
            added = []
            for ip in unique_ips:
                if ip not in existing_by_ip:
                    payload = json.dumps(
                        {"type": "A", "name": domain, "content": ip, "ttl": ttl, "proxied": False}
                    ).encode("utf-8")
                    post_req = urllib.request.Request(
                        api_base, data=payload, headers=headers, method="POST"
                    )
                    urllib.request.urlopen(post_req, timeout=5).close()
                    added.append(ip)

            return {
                "synced": True,
                "provider": "Cloudflare",
                "mode": "LIVE",
                "added_ips": added,
                "removed_ips": removed,
                "active_ips": unique_ips,
                "message": f"Cloudflare A records synchronized ({len(unique_ips)} active IP(s)).",
            }
        except Exception as exc:
            return {
                "synced": False,
                "provider": "Cloudflare",
                "mode": "ERROR",
                "message": f"Cloudflare sync error: {exc}",
            }


class Route53DNSAdapter(ExternalDNSProvider):
    """
    AWS Route53 Integration Adapter.
    Uses boto3 if installed and AWS credentials are configured in the environment.
    """

    def sync_records(
        self, domain: str, ttl: int, healthy_servers: List[Dict[str, Any]], config: Dict[str, Any]
    ) -> Dict[str, Any]:
        zone_id = (config.get("external_zone_id") or "").strip()
        unique_ips = list(dict.fromkeys(s["ip_address"] for s in healthy_servers))
        try:
            import boto3  # type: ignore

            if not zone_id:
                return {
                    "synced": False,
                    "provider": "AWS Route53",
                    "mode": "DRY_RUN",
                    "message": "Provide a Route53 Hosted Zone ID in DNS Configuration.",
                }
            client = boto3.client("route53")
            resource_records = [{"Value": ip} for ip in unique_ips]
            if resource_records:
                client.change_resource_record_sets(
                    HostedZoneId=zone_id,
                    ChangeBatch={
                        "Comment": "Synced by DNS-Based Load Distribution Monitor",
                        "Changes": [
                            {
                                "Action": "UPSERT",
                                "ResourceRecordSet": {
                                    "Name": domain,
                                    "Type": "A",
                                    "TTL": ttl,
                                    "ResourceRecords": resource_records,
                                },
                            }
                        ],
                    },
                )
            return {
                "synced": True,
                "provider": "AWS Route53",
                "mode": "LIVE",
                "active_ips": unique_ips,
                "message": f"Route53 UPSERT executed for {len(unique_ips)} IP(s).",
            }
        except ImportError:
            return {
                "synced": False,
                "provider": "AWS Route53",
                "mode": "NOT_INSTALLED",
                "message": "Install boto3 and configure AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY to enable live Route53 updates.",
            }
        except Exception as exc:
            return {
                "synced": False,
                "provider": "AWS Route53",
                "mode": "ERROR",
                "message": f"Route53 sync error: {exc}",
            }


class WebhookDNSAdapter(ExternalDNSProvider):
    """Generic HTTP Webhook adapter to notify an external CoreDNS/PowerDNS/Bind controller."""

    def sync_records(
        self, domain: str, ttl: int, healthy_servers: List[Dict[str, Any]], config: Dict[str, Any]
    ) -> Dict[str, Any]:
        endpoint = (config.get("external_api_endpoint") or "").strip()
        if not endpoint:
            return {
                "synced": False,
                "provider": "Custom Webhook",
                "mode": "DRY_RUN",
                "message": "Configure an External Webhook API Endpoint to push DNS pool updates.",
            }

        token = os.environ.get("EXTERNAL_DNS_TOKEN", "").strip()
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"

        payload = json.dumps(
            {
                "domain": domain,
                "ttl": ttl,
                "timestamp": utc_now_iso(),
                "healthy_records": [
                    {
                        "server_name": s["server_name"],
                        "ip": s["ip_address"],
                        "port": s["port"],
                        "status": s["status"],
                    }
                    for s in healthy_servers
                ],
            }
        ).encode("utf-8")

        try:
            req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=5) as resp:
                return {
                    "synced": True,
                    "provider": "Custom Webhook",
                    "mode": "LIVE",
                    "http_status": resp.status,
                    "message": f"Webhook notified successfully (HTTP {resp.status}).",
                }
        except Exception as exc:
            return {
                "synced": False,
                "provider": "Custom Webhook",
                "mode": "ERROR",
                "message": f"Webhook sync failed: {exc}",
            }


class DNSManager:
    """
    Manages Round Robin DNS load distribution, healthy DNS pool synchronization,
    local RFC-1035 UDP DNS server, and external DNS provider integrations.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rr_index = 0
        self._last_sync_at: Optional[str] = None
        self._last_external_sync: Dict[str, Any] = {
            "synced": False,
            "provider": "Local Simulation / UDP DNS",
            "mode": "LOCAL_ONLY",
            "message": "Running in local DNS simulation + UDP DNS server mode.",
        }
        self._udp_socket: Optional[socket.socket] = None
        self._udp_thread: Optional[threading.Thread] = None
        self._udp_running = False
        self._udp_port = 5353
        self._udp_error: Optional[str] = None

        self._adapters: Dict[str, ExternalDNSProvider] = {
            "Cloudflare": CloudflareDNSAdapter(),
            "AWS Route53": Route53DNSAdapter(),
            "Custom Webhook": WebhookDNSAdapter(),
        }

    def start_local_udp_server(self, host: str = "127.0.0.1", port: int = 5353) -> None:
        """Start a lightweight RFC-1035 UDP DNS server on a non-privileged local port."""
        if self._udp_running:
            return
        self._udp_port = port
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
            sock.settimeout(1.0)
            self._udp_socket = sock
            self._udp_running = True
            self._udp_error = None
            self._udp_thread = threading.Thread(
                target=self._udp_serve_loop, name="LocalUDPDNS", daemon=True
            )
            self._udp_thread.start()
            ActivityLogModel.add(
                "DNS_SERVER_STARTED",
                f"Local RFC-1035 UDP DNS server listening on {host}:{port}.",
                "INFO",
            )
        except Exception as exc:
            self._udp_running = False
            self._udp_error = str(exc)
            ActivityLogModel.add(
                "DNS_SERVER_WARNING",
                f"Could not bind local UDP DNS port {port}: {exc}. HTTP DNS simulation remains active.",
                "WARNING",
            )

    def stop_local_udp_server(self) -> None:
        """Stop the local UDP DNS server cleanly."""
        self._udp_running = False
        if self._udp_socket:
            try:
                self._udp_socket.close()
            except OSError:
                pass
            self._udp_socket = None

    def _udp_serve_loop(self) -> None:
        """Listen for incoming UDP DNS packets and respond with Round Robin A records."""
        while self._udp_running and self._udp_socket:
            try:
                data, addr = self._udp_socket.recvfrom(512)
                response_packet = self._build_dns_udp_response(data, addr[0])
                if response_packet:
                    self._udp_socket.sendto(response_packet, addr)
            except socket.timeout:
                continue
            except OSError:
                break
            except Exception:
                continue

    @staticmethod
    def _parse_qname(packet: bytes, offset: int = 12) -> Tuple[str, int]:
        """Parse a DNS QNAME from a raw UDP packet."""
        labels = []
        while offset < len(packet):
            length = packet[offset]
            offset += 1
            if length == 0:
                break
            labels.append(packet[offset : offset + length].decode("ascii", errors="ignore"))
            offset += length
        return ".".join(labels), offset

    def _build_dns_udp_response(self, packet: bytes, client_ip: str) -> Optional[bytes]:
        """Construct an RFC-1035 DNS UDP response packet containing Round Robin A records."""
        if len(packet) < 12:
            return None

        tx_id = packet[:2]
        flags_in = struct.unpack("!H", packet[2:4])[0]
        rd_bit = flags_in & 0x0100

        qname, q_end = self._parse_qname(packet, 12)
        if q_end + 4 > len(packet):
            return None
        qtype, qclass = struct.unpack("!HH", packet[q_end : q_end + 4])
        question_section = packet[12 : q_end + 4]

        config = DnsConfigModel.get()
        configured_domain = config["domain_name"].lower().rstrip(".")
        queried = qname.lower().rstrip(".")

        # Only answer A-record (1) queries for configured domain (or subdomains)
        if qtype != 1 or (queried != configured_domain and not queried.endswith("." + configured_domain)):
            # NXDOMAIN / empty response
            flags_out = 0x8183 | rd_bit
            header = tx_id + struct.pack("!HHHHH", flags_out, 1, 0, 0, 0)
            return header + question_section

        resolution = self.resolve_domain(domain=qname, client_ip=client_ip, source="UDP_DNS")
        answers = resolution.get("dns_answers", [])
        ttl = int(config.get("ttl", 30))

        if not answers:
            # SERVFAIL when no healthy servers exist
            flags_out = 0x8182 | rd_bit
            header = tx_id + struct.pack("!HHHHH", flags_out, 1, 0, 0, 0)
            return header + question_section

        # Standard response, no error, authoritative
        flags_out = 0x8580 | rd_bit
        answer_bytes = bytearray()
        valid_answers = 0

        for ans in answers:
            try:
                ip_bytes = socket.inet_aton(ans["ip_address"])
            except OSError:
                continue
            # Pointer to QNAME at offset 12 (0xC00C), Type A (1), Class IN (1), TTL, RDLENGTH 4
            answer_bytes.extend(struct.pack("!HHHIH", 0xC00C, 1, 1, ttl, 4))
            answer_bytes.extend(ip_bytes)
            valid_answers += 1

        header = tx_id + struct.pack("!HHHHH", flags_out, 1, valid_answers, 0, 0)
        return bytes(header + question_section + answer_bytes)

    def resolve_domain(
        self, domain: Optional[str] = None, client_ip: str = "127.0.0.1", source: str = "HTTP_SIM"
    ) -> Dict[str, Any]:
        """
        Resolve a domain using Round Robin DNS over healthy servers only.
        Returns the primary selected server and rotated A-record list, while excluding DOWN servers.
        """
        config = DnsConfigModel.get()
        target_domain = (domain or config["domain_name"]).strip() or config["domain_name"]
        ttl = int(config.get("ttl", 30))

        all_servers = ServerModel.list_all()
        healthy = [s for s in all_servers if s["status"] in ("UP", "WARNING")]
        excluded = [s for s in all_servers if s["status"] not in ("UP", "WARNING")]

        if not healthy:
            RequestModel.record(
                assigned_server=None,
                server_id=None,
                response_status=503,
                response_time=0.0,
                request_type="DNS",
                domain_queried=target_domain,
                client_ip=client_ip,
            )
            ActivityLogModel.add(
                "DNS_QUERY_FAILED",
                f"DNS query ({source}) for {target_domain} failed: 0 healthy servers in DNS pool.",
                "ERROR",
            )
            return {
                "domain": target_domain,
                "ttl": ttl,
                "status": "SERVFAIL",
                "primary_record": None,
                "dns_answers": [],
                "excluded_servers": [
                    {
                        "id": s["id"],
                        "server_name": s["server_name"],
                        "ip_address": s["ip_address"],
                        "port": s["port"],
                        "status": s["status"],
                    }
                    for s in excluded
                ],
                "message": "No healthy servers available to answer DNS query.",
            }

        with self._lock:
            start_idx = self._rr_index % len(healthy)
            rotated = healthy[start_idx:] + healthy[:start_idx]
            self._rr_index += 1

        primary = rotated[0]
        dns_answers = [
            {
                "record_type": "A",
                "name": target_domain,
                "ip_address": s["ip_address"],
                "port": s["port"],
                "server_id": s["id"],
                "server_name": s["server_name"],
                "status": s["status"],
                "ttl": ttl,
            }
            for s in rotated
        ]

        assigned_label = f"{primary['server_name']} ({primary['ip_address']}:{primary['port']})"
        RequestModel.record(
            assigned_server=assigned_label,
            server_id=primary["id"],
            response_status=200,
            response_time=primary.get("response_time", 0.0),
            request_type="DNS",
            domain_queried=target_domain,
            client_ip=client_ip,
        )
        ActivityLogModel.add(
            "DNS_QUERY",
            f"DNS query ({source}) for {target_domain} -> Round Robin selected {assigned_label} (pool size: {len(healthy)}).",
            "INFO",
        )

        return {
            "domain": target_domain,
            "ttl": ttl,
            "status": "NOERROR",
            "source": source,
            "primary_record": dns_answers[0],
            "dns_answers": dns_answers,
            "excluded_servers": [
                {
                    "id": s["id"],
                    "server_name": s["server_name"],
                    "ip_address": s["ip_address"],
                    "port": s["port"],
                    "status": s["status"],
                }
                for s in excluded
            ],
            "message": f"Resolved {target_domain} via Round Robin DNS ({len(healthy)} healthy, {len(excluded)} excluded).",
        }

    def sync_dns_records(self, reason: str = "Manual sync") -> Dict[str, Any]:
        """
        Synchronize active DNS record pool with healthy servers.
        Also calls the configured ExternalDNSProvider adapter if EXTERNAL_API mode is active.
        """
        config = DnsConfigModel.get()
        healthy = ServerModel.list_healthy()
        self._last_sync_at = utc_now_iso()

        mode = config.get("integration_mode", "LOCAL_UDP_DNS")
        provider_name = config.get("external_provider", "None")

        if mode == "EXTERNAL_API" and provider_name in self._adapters:
            ext_result = self._adapters[provider_name].sync_records(
                config["domain_name"], int(config["ttl"]), healthy, config
            )
        else:
            ext_result = {
                "synced": True,
                "provider": "Local Simulation / UDP DNS",
                "mode": mode,
                "active_pool_count": len(healthy),
                "message": (
                    f"Local DNS pool updated ({len(healthy)} healthy server(s) active). "
                    "Switch Integration Mode to EXTERNAL_API to sync with Cloudflare, Route53, or a Webhook."
                ),
            }

        self._last_external_sync = ext_result
        ActivityLogModel.add(
            "DNS_POOL_UPDATED",
            f"DNS pool synchronized ({reason}): {len(healthy)} healthy server(s) active for {config['domain_name']}.",
            "INFO",
        )
        return self.get_status()

    def get_status(self) -> Dict[str, Any]:
        """Return full DNS subsystem status, active records, excluded servers, and integration details."""
        config = DnsConfigModel.get()
        all_servers = ServerModel.list_all()
        healthy = [s for s in all_servers if s["status"] in ("UP", "WARNING")]
        excluded = [s for s in all_servers if s["status"] not in ("UP", "WARNING")]

        return {
            "config": config,
            "udp_dns_server": {
                "running": self._udp_running,
                "host": "127.0.0.1",
                "port": self._udp_port,
                "error": self._udp_error,
                "test_command": f"nslookup -port={self._udp_port} {config['domain_name']} 127.0.0.1",
            },
            "active_dns_pool": [
                {
                    "server_id": s["id"],
                    "server_name": s["server_name"],
                    "ip_address": s["ip_address"],
                    "port": s["port"],
                    "status": s["status"],
                    "response_time": s["response_time"],
                    "record_type": "A",
                    "ttl": config["ttl"],
                }
                for s in healthy
            ],
            "excluded_servers": [
                {
                    "server_id": s["id"],
                    "server_name": s["server_name"],
                    "ip_address": s["ip_address"],
                    "port": s["port"],
                    "status": s["status"],
                }
                for s in excluded
            ],
            "last_sync_at": self._last_sync_at,
            "external_integration": self._last_external_sync,
            "simulation_vs_real_note": (
                "Local Simulation & UDP DNS (port 5353) dynamically rotates local A records and tracks "
                "host:port endpoints for multi-instance testing on 127.0.0.1. In production with public IPs, "
                "enable EXTERNAL_API mode to push A-record changes to Cloudflare, AWS Route53, or a custom DNS controller."
            ),
        }


dns_manager = DNSManager()
