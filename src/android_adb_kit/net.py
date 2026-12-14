#!/data/data/com.termux/files/usr/bin/python
"""Small read-only network probes, runnable directly in Termux or via `adbkit net`.

Print one JSON result; never print HTTP bodies, query strings, credentials or
the controller's raw configuration. No root, VPN changes or background daemon.

This file is streamed verbatim to the phone's Termux Python, so it must stay a
single self-contained module that imports only the standard library.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request


def bounded_timeout(value: str) -> float:
    number = float(value)
    if not 0.1 <= number <= 60:
        raise argparse.ArgumentTypeError("timeout must be between 0.1 and 60 seconds")
    return number


def port(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return number


def resolve(host: str, service: int | None, timeout: float) -> list:
    code = "import json,socket,sys; print(json.dumps(socket.getaddrinfo(sys.argv[1],int(sys.argv[2]) if sys.argv[2] else None,type=socket.SOCK_STREAM)))"
    result = subprocess.run([os.sys.executable, "-c", code, host, str(service) if service else ""],
                            capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError("DNS lookup failed")
    return json.loads(result.stdout)


def probe_http(url: str, proxy: str | None, timeout: float) -> dict:
    target = urllib.parse.urlsplit(url)
    if target.scheme not in {"http", "https"} or not target.hostname or target.username or target.password:
        raise ValueError("HTTP probes need an http(s) URL without embedded credentials")
    argv = ["curl", "--disable", "--silent", "--output", "/dev/null", "--connect-timeout", str(timeout),
            "--max-time", str(timeout), "--proto", "=http,https", "--noproxy", "*",
            "--write-out", "%{json}"]
    if proxy:
        location = urllib.parse.urlsplit(proxy)
        if location.scheme not in {"http", "socks5", "socks5h"} or location.username or location.password:
            raise ValueError("proxy must be a credential-free local http/socks5(h) URL")
        if not location.hostname or not ipaddress.ip_address(location.hostname).is_loopback:
            raise ValueError("only numeric loopback proxies are supported")
        argv += ["--noproxy", "", "--proxy", proxy]
    result = subprocess.run([*argv, "--url", url], capture_output=True, timeout=timeout + 3)
    try:
        metrics = json.loads(result.stdout)
    except (ValueError, UnicodeDecodeError):
        metrics = {}
    allowed = {key: metrics.get(key) for key in (
        "http_code", "http_connect", "remote_ip", "remote_port", "time_namelookup", "time_connect",
        "time_appconnect", "time_starttransfer", "time_total", "size_download", "ssl_verify_result")}
    return {"status": "ok" if result.returncode == 0 else "error", "curl_exit": result.returncode,
            "host": target.hostname, "transport": "local-proxy" if proxy else "default-network",
            "metrics": allowed}


def controller_summary(base: str, section: str, timeout: float) -> dict:
    target = urllib.parse.urlsplit(base)
    if target.scheme != "http" or not target.hostname or target.username or target.password or target.query:
        raise ValueError("controller must be a credential-free numeric loopback HTTP URL")
    if not ipaddress.ip_address(target.hostname).is_loopback:
        raise ValueError("controller must bind to a numeric loopback address")
    paths = {"status": "/configs", "connections": "/connections", "rules": "/rules", "version": "/version"}
    headers = {}
    if os.environ.get("CLASH_API_SECRET"):
        headers["Authorization"] = "Bearer " + os.environ["CLASH_API_SECRET"]
    request = urllib.request.Request(base.rstrip("/") + paths[section], headers=headers)
    # Ignore HTTP_PROXY environment variables for the local controller.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        data = json.load(response)
    if section == "status":
        data = {key: data.get(key) for key in ("mode", "mixed-port", "allow-lan", "ipv6", "find-process-mode")}
    elif section == "connections":
        rows = data.get("connections") or []
        data = {"count": len(rows), "connections": [
            {"host": row.get("metadata", {}).get("host"),
             "destinationIP": row.get("metadata", {}).get("destinationIP"),
             "destinationPort": row.get("metadata", {}).get("destinationPort"),
             "network": row.get("metadata", {}).get("network"),
             "process": row.get("metadata", {}).get("process"),
             "rule": row.get("rule"), "rulePayload": row.get("rulePayload"),
             "chains": row.get("chains"), "upload": row.get("upload"), "download": row.get("download")}
            for row in rows[:50]]}
    elif section == "rules":
        rows = data.get("rules") or []
        data = {"count": len(rows), "global_udp443_reject": any(
            row.get("type") == "AND" and row.get("proxy") == "REJECT" and
            row.get("payload", "").replace(" ", "") in {
                "((NETWORK,UDP),(DST-PORT,443))", "(NETWORK,UDP),(DST-PORT,443)"} for row in rows)}
    else:
        data = {key: data.get(key) for key in ("version", "meta")}
    return {"status": "ok", "section": section, "data": data}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=bounded_timeout, default=8.0)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("info")
    dns = sub.add_parser("dns")
    dns.add_argument("host")
    tcp = sub.add_parser("tcp")
    tcp.add_argument("host")
    tcp.add_argument("port", type=port)
    http = sub.add_parser("http")
    http.add_argument("url")
    http.add_argument("--proxy")
    clash = sub.add_parser("clash")
    clash.add_argument("section", choices=("version", "status", "connections", "rules"))
    clash.add_argument("--controller", default="http://127.0.0.1:9090")
    args = parser.parse_args(argv)
    started = time.monotonic()
    try:
        if args.command == "info":
            data = {"status": "ok", "python": os.sys.version.split()[0],
                    "tools": {name: bool(shutil.which(name)) for name in ("curl", "ssh", "timeout", "termux-wifi-connectioninfo")}}
        elif args.command == "dns":
            # getaddrinfo has no timeout; use a bounded child instead of a
            # thread which could keep this process alive indefinitely.
            addresses = resolve(args.host, None, args.timeout)
            data = {"status": "ok", "host": args.host, "addresses": sorted({row[4][0] for row in addresses})}
        elif args.command == "tcp":
            addresses = resolve(args.host, args.port, args.timeout)
            last_error = OSError("no addresses")
            for family, kind, protocol, _, address in addresses:
                remaining = args.timeout - (time.monotonic() - started)
                if remaining <= 0:
                    raise TimeoutError("TCP deadline exceeded")
                try:
                    with socket.socket(family, kind, protocol) as connection:
                        connection.settimeout(remaining)
                        connection.connect(tuple(address))
                        data = {"status": "ok", "host": args.host, "port": args.port, "peer": connection.getpeername()[0]}
                    break
                except OSError as exc:
                    last_error = exc
            else:
                raise last_error
        elif args.command == "http":
            data = probe_http(args.url, args.proxy, args.timeout)
        else:
            data = controller_summary(args.controller, args.section, args.timeout)
    except urllib.error.HTTPError as exc:
        data = {"status": "error", "error_type": "HTTPError", "http_code": exc.code}
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired, urllib.error.URLError) as exc:
        # Exception messages may contain URLs, query strings or subprocess argv.
        data = {"status": "error", "error_type": type(exc).__name__}
        if isinstance(exc, OSError) and exc.errno is not None:
            data["errno"] = exc.errno
    data["elapsed_ms"] = round((time.monotonic() - started) * 1000, 1)
    data["uid"] = os.getuid() if hasattr(os, "getuid") else None
    print(json.dumps(data, ensure_ascii=False))
    return 0 if data["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
