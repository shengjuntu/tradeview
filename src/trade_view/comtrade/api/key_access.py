"""Restrict the explicit cleartext response to the management console's trust boundary."""
import hmac
import os
from ipaddress import ip_address, ip_network
from urllib.parse import urlsplit

from fastapi import HTTPException, Request


PRIVATE_RESPONSE = {"Cache-Control": "no-store, private"}
_LAN = tuple(ip_network(net) for net in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
))


def _lan_address(value: str) -> bool:
    host = value.strip().strip('"')
    # Forwarded clients may be reported as IP:port or "[IPv6]:port".
    if host.startswith("["):
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1 and "." in host:
        host = host.split(":", 1)[0]
    try:
        addr = ip_address(host)
    except ValueError:
        return False
    addr = getattr(addr, "ipv4_mapped", None) or addr
    return addr.is_loopback or addr.is_link_local or any(addr in net for net in _LAN)


def _local_name(host: str) -> bool:
    host = host.lower().rstrip(".")
    return _lan_address(host) or host == "localhost" or (
        bool(host) and "." not in host and ":" not in host
    ) or host.endswith(".local")


def _origin(url: str):
    parsed = urlsplit(url)
    port = parsed.port or {"https": 443, "http": 80}.get(parsed.scheme)
    return parsed.scheme, parsed.hostname, port


def check_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    try:
        allowed_origin = not origin or _origin(origin) == _origin(str(request.url))
    except ValueError:
        allowed_origin = False
    if not allowed_origin or request.headers.get("sec-fetch-site", "").lower() in {"cross-site", "same-site"}:
        raise HTTPException(403, "请从当前 Trade-View 控制台操作。", headers=PRIVATE_RESPONSE)


def check_reveal_access(request: Request) -> None:
    headers = request.headers
    if headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "请从控制台查看密钥。", headers=PRIVATE_RESPONSE)
    check_management_access(request)


def check_management_access(request: Request) -> None:
    """Check management origin and authority after validating the endpoint's media type."""
    check_same_origin(request)
    headers = request.headers
    expected = os.environ.get("TRADE_VIEW_API_KEY")
    if expected:
        if hmac.compare_digest(headers.get("x-api-key", "").encode(), expected.encode()):
            return
        raise HTTPException(401, "请在连接设置中输入 Trade-View 访问密钥。", headers=PRIVATE_RESPONSE)

    # Never use a forwarded address to *grant* access. In open LAN deployments
    # unknown/public forwarding hops only tighten the normal peer/Host check.
    hops = [request.client.host if request.client else ""]
    for field in ("x-forwarded-for", "x-real-ip"):
        for raw in headers.getlist(field):
            hops.extend(raw.split(","))
    hosts = [request.url.hostname or ""]
    for raw in headers.getlist("x-forwarded-host"):
        hosts.extend(raw.split(","))
    for raw in headers.getlist("forwarded"):
        for proxy in raw.split(","):
            addrs = [part.partition("=")[2] for part in proxy.split(";")
                     if part.partition("=")[0].strip().lower() == "for"]
            hosts.extend(part.partition("=")[2] for part in proxy.split(";")
                         if part.partition("=")[0].strip().lower() == "host")
            hops.extend(addrs or [""])
    hosts_are_local = True
    for host in hosts:
        # Parse a forwarded authority, including an optional port.
        if not _local_name(host.strip().strip('"')):
            try:
                normalized = urlsplit("//" + host.strip().strip('"')).hostname
            except ValueError:
                normalized = None
            if not _local_name(normalized or ""):
                hosts_are_local = False
                break
    if hosts_are_local and all(_lan_address(hop) for hop in hops):
        return
    raise HTTPException(403, "公网或代理访问请配置 TRADE_VIEW_API_KEY，并在连接设置中输入该访问密钥。", headers=PRIVATE_RESPONSE)
