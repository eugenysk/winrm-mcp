#!/usr/bin/env python3
"""Local MCP server for administering allow-listed Windows hosts over WinRM."""

from __future__ import annotations

import argparse
import fnmatch
import getpass
import ipaddress
import json
import logging
import os
import re
import signal
import sys
import time
import fcntl
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import winrm
from mcp.server import MCPServer

LOG = logging.getLogger("winrm-mcp")
MCP_HOST = "127.0.0.1"
MCP_PORT = 8765
MAX_COMMAND_CHARS = 100_000
MAX_OUTPUT_CHARS = 100_000
DEFAULT_OPERATION_TIMEOUT = 60
DEFAULT_READ_TIMEOUT = 75


@dataclass
class Credentials:
    username: str
    password: str


CREDENTIALS: Credentials | None = None
CONFIG: dict[str, Any] = {}
CONFIG_PATH = Path("config.json")
INSTANCE_LOCK = None


def runtime_paths() -> tuple[Path, Path]:
    """Return daemon PID and log paths inside the MCP project directory."""
    # project_dir = Path(__file__).resolve().parent   # origianal location to the script (ignore symlink)
    project_dir = Path(__file__).absolute().parent   # if symlink, use symlink location
    return project_dir / "winrm-mcp.pid", project_dir / "winrm-mcp.log"


def acquire_instance_lock(lock_file: Path) -> None:
    """Prevent multiple WinRM MCP instances using an exclusive file lock."""
    global INSTANCE_LOCK

    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lock_handle = lock_file.open("a+")

    try:
        fcntl.flock(
            lock_handle.fileno(),
            fcntl.LOCK_EX | fcntl.LOCK_NB
        )
        os.fchmod(lock_handle.fileno(), 0o600)
    except BlockingIOError:
        lock_handle.close()
        raise RuntimeError(
            "WinRM MCP is already running. Stop a foreground instance with Ctrl+C, or use ./start.sh --down for a daemon."
        )
    except Exception:
        lock_handle.close()
        raise

    INSTANCE_LOCK = lock_handle


def proc_start_time(pid: int) -> int | None:
    """Read Linux /proc start time (clock ticks) to protect against stale/reused PIDs."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        fields = stat[stat.rfind(")") + 2:].split()
        return int(fields[19])  # Field 22 in /proc/<pid>/stat.
    except (OSError, ValueError, IndexError):
        return None


def read_pid_record(pid_file: Path) -> dict[str, int] | None:
    try:
        data = json.loads(pid_file.read_text(encoding="utf-8"))
        return {"pid": int(data["pid"]), "start_time": int(data["start_time"])}
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None


def process_matches(pid: int, start_time: int) -> bool:
    return proc_start_time(pid) == start_time


def remove_pid_record(pid_file: Path, pid: int, start_time: int) -> None:
    record = read_pid_record(pid_file)
    if record == {"pid": pid, "start_time": start_time}:
        try:
            pid_file.unlink()
        except FileNotFoundError:
            pass


def write_pid_record(pid_file: Path) -> int:
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    start_time = proc_start_time(os.getpid())
    if start_time is None:
        raise RuntimeError("Unable to determine daemon process start time.")

    temp_file = pid_file.with_name(pid_file.name + ".tmp")
    temp_file.write_text(
        json.dumps({"pid": os.getpid(), "start_time": start_time}) + "\n",
        encoding="utf-8",
    )
    os.chmod(temp_file, 0o600)
    os.replace(temp_file, pid_file)
    return start_time


def daemonize(log_file: Path, pid_file: Path) -> tuple[bool, int]:
    """Detach after credentials have been collected. Return (is_child, daemon_pid)."""
    if os.name != "posix" or not hasattr(os, "fork"):
        raise RuntimeError("--daemon is supported only on Linux/WSL2.")

    log_file.parent.mkdir(parents=True, exist_ok=True)

    read_fd, write_fd = os.pipe()
    child_pid = os.fork()

    if child_pid > 0:
        os.close(write_fd)
        try:
            status = os.read(read_fd, 4096).decode("utf-8", errors="replace")
        finally:
            os.close(read_fd)

        if not status.startswith("READY"):
            raise RuntimeError(status or "Daemon failed to initialize.")
        return False, child_pid

    os.close(read_fd)
    try:
        os.setsid()
        os.umask(0o077)

        log_fd = os.open(log_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.chmod(log_file, 0o600)
        null_fd = os.open(os.devnull, os.O_RDONLY)
        os.dup2(null_fd, 0)
        os.dup2(log_fd, 1)
        os.dup2(log_fd, 2)

        if null_fd > 2:
            os.close(null_fd)
        if log_fd > 2:
            os.close(log_fd)

        write_pid_record(pid_file)
        os.write(write_fd, b"READY")
    except Exception as exc:
        try:
            os.write(write_fd, f"ERROR: {type(exc).__name__}: {exc}".encode("utf-8"))
        except OSError:
            pass
        os._exit(1)
    finally:
        os.close(write_fd)

    return True, os.getpid()


def stop_daemon(pid_file: Path) -> int:
    """Gracefully stop the daemon recorded in the PID file."""
    record = read_pid_record(pid_file)
    if record is None:
        if pid_file.exists():
            print(f"[ERROR] Invalid PID file: {pid_file}", file=sys.stderr)
            return 1
        print("[INFO] WinRM MCP is not running.")
        return 0

    pid = record["pid"]
    start_time = record["start_time"]

    if not process_matches(pid, start_time):
        remove_pid_record(pid_file, pid, start_time)
        print("[INFO] Stale PID file removed; WinRM MCP is not running.")
        return 0

    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        remove_pid_record(pid_file, pid, start_time)
        print("[INFO] WinRM MCP is not running.")
        return 0
    except PermissionError:
        print(f"[ERROR] Permission denied while stopping PID {pid}.", file=sys.stderr)
        return 1

    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if not process_matches(pid, start_time):
            remove_pid_record(pid_file, pid, start_time)
            print(f"[OK] WinRM MCP stopped (PID {pid}).")
            return 0
        time.sleep(0.25)

    print(
        f"[ERROR] PID {pid} did not stop within 15 seconds. "
        "Check the daemon log before taking further action.",
        file=sys.stderr,
    )
    return 1


def daemon_already_running(pid_file: Path) -> bool:
    record = read_pid_record(pid_file)
    if record and process_matches(record["pid"], record["start_time"]):
        print(f"[ERROR] WinRM MCP is already running (PID {record['pid']}).", file=sys.stderr)
        print("Use ./start.sh --down to stop it first.", file=sys.stderr)
        return True
    if pid_file.exists() and record is not None:
        remove_pid_record(pid_file, record["pid"], record["start_time"])
    elif pid_file.exists() and record is None:
        print(f"[ERROR] Invalid PID file: {pid_file}", file=sys.stderr)
        return True
    return False


def _normalise_pattern(pattern: str, dns_suffix: str) -> str:
    pattern = pattern.strip().rstrip(".").lower()
    if not pattern:
        raise RuntimeError("allowed_hosts/blocked_hosts entries must not be empty.")
#    if pattern == "*":
#        raise RuntimeError("A global '*' host rule is not allowed. Use a specific DNS suffix or pattern.")
    if not re.fullmatch(r"[a-z0-9*?.-]+", pattern):
        raise RuntimeError(f"Invalid hostname pattern: {pattern!r}")
    if ".." in pattern or pattern.startswith(".") or pattern.endswith("."):
        raise RuntimeError(f"Invalid hostname pattern: {pattern!r}")
    if pattern != "*" and "." not in pattern and dns_suffix:
        pattern = f"{pattern}.{dns_suffix}"
    return pattern


def load_config(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RuntimeError(f"Config not found: {path}. Copy config.example.json to config.json.") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON in {path}: {exc}") from exc

    dns_suffix = str(raw.get("dns_suffix", "")).strip().strip(".").lower()
    if dns_suffix and not re.fullmatch(r"[a-z0-9.-]+", dns_suffix):
        raise RuntimeError("dns_suffix must be a DNS suffix, e.g. 'ventra.local'.")

    allowed_raw = raw.get("allowed_hosts")
    if not isinstance(allowed_raw, list) or not allowed_raw:
        raise RuntimeError("Config must contain a non-empty 'allowed_hosts' list.")
    blocked_raw = raw.get("blocked_hosts", [])
    if not isinstance(blocked_raw, list):
        raise RuntimeError("'blocked_hosts' must be a list.")

    allowed = [_normalise_pattern(str(item), dns_suffix) for item in allowed_raw]
    blocked = [_normalise_pattern(str(item), dns_suffix) for item in blocked_raw]

    defaults = raw.get("defaults", {})
    if not isinstance(defaults, dict):
        raise RuntimeError("'defaults' must be an object.")

    scheme = str(defaults.get("scheme", "https")).lower()
    if scheme not in {"https", "http"}:
        raise RuntimeError("defaults.scheme must be 'https' or 'http'.")
    port = int(defaults.get("port", 5986 if scheme == "https" else 5985))
    if not 1 <= port <= 65535:
        raise RuntimeError("defaults.port must be between 1 and 65535.")
    transport = str(defaults.get("transport", "ntlm")).lower()
    if transport not in {"ntlm", "kerberos", "basic", "certificate"}:
        raise RuntimeError(f"Unsupported WinRM transport: {transport!r}")

    ca_path = defaults.get("ca_trust_path")
    if ca_path:
        ca = Path(str(ca_path))
        if not ca.is_absolute():
            ca = (path.parent / ca).resolve()
        ca_path = str(ca)

    username = defaults.get("username")
    password = defaults.get("password")

    if username is not None and not isinstance(username, str):
        raise RuntimeError("defaults.username must be a string.")
    if password is not None and not isinstance(password, str):
        raise RuntimeError("defaults.password must be a string.")

    return {
        "dns_suffix": dns_suffix,
        "allowed_hosts": allowed,
        "blocked_hosts": blocked,
        "defaults": {
            "scheme": scheme,
            "port": port,
            "transport": transport,
            "ca_trust_path": ca_path,
        },
        "credentials": {
            "username": username.strip() if username and username.strip() else None,
            "password": password if password else None,
        },
    }


def require_credentials() -> Credentials:
    if CREDENTIALS is None:
        raise RuntimeError("Credentials are not loaded. Restart the MCP server.")
    return CREDENTIALS


def normalise_target(server: str) -> str:
    """Accept one hostname/IP, optionally appending the configured DNS suffix."""
    if not isinstance(server, str):
        raise ValueError("server must be a hostname or IP address string.")
    host = server.strip().rstrip(".").lower()
    if not host or host in {"*", "."} or any(ch in host for ch in "*/?\\@ "):
        raise ValueError("Specify one hostname or IP address, not a wildcard or URL.")

    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass

    suffix = CONFIG.get("dns_suffix", "")
    if "." not in host and suffix:
        host = f"{host}.{suffix}"

    if len(host) > 253 or not re.fullmatch(
        r"(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*",
        host,
    ):
        raise ValueError(f"Invalid hostname: {server!r}")
    return host


def resolve_server(server: str) -> dict[str, Any]:
    """Validate a caller-supplied target against deny rules and the allowlist."""
    host = normalise_target(server)
    blocked = CONFIG["blocked_hosts"]
    allowed = CONFIG["allowed_hosts"]

    if any(fnmatch.fnmatchcase(host, pattern) for pattern in blocked):
        raise ValueError(f"Host {host!r} is explicitly blocked by the WinRM MCP policy.")
    if not any(fnmatch.fnmatchcase(host, pattern) for pattern in allowed):
        rules = ", ".join(allowed)
        raise ValueError(f"Host {host!r} is not allowed. Allowed patterns: {rules}")

    return {**CONFIG["defaults"], "host": host}


def make_session(entry: dict[str, Any], timeout_sec: int = DEFAULT_READ_TIMEOUT) -> winrm.Session:
    creds = require_credentials()
    host = entry["host"]
    try:
        ip = ipaddress.ip_address(host)
        url_host = f"[{host}]" if ip.version == 6 else host
    except ValueError:
        url_host = host
    endpoint = f"{entry['scheme']}://{url_host}:{entry['port']}/wsman"

    kwargs: dict[str, Any] = {
        "auth": (creds.username, creds.password),
        "transport": entry["transport"],
        "operation_timeout_sec": DEFAULT_OPERATION_TIMEOUT,
        "read_timeout_sec": max(timeout_sec, DEFAULT_READ_TIMEOUT),
    }
    if entry["scheme"] == "https":
        kwargs["server_cert_validation"] = "validate"
        if entry.get("ca_trust_path"):
            kwargs["ca_trust_path"] = entry["ca_trust_path"]
    return winrm.Session(endpoint, **kwargs)


def decode_output(value: bytes) -> str:
    return value.decode("utf-8", errors="replace") if value else ""


def trim_output(value: str) -> tuple[str, bool]:
    if len(value) <= MAX_OUTPUT_CHARS:
        return value, False
    return value[:MAX_OUTPUT_CHARS], True


mcp = MCPServer("WinRM MCP")


@mcp.tool()
def list_servers(server: str = "*") -> dict[str, Any]:
    """List configured WinRM allowlist patterns. '*' returns every allowed pattern; this does not discover hosts in DNS/AD."""
    pattern = (server or "*").strip().lower() or "*"
    suffix = CONFIG.get("dns_suffix", "")
    if pattern != "*" and "." not in pattern and suffix:
        pattern = f"{pattern}.{suffix}"

    matches = [
        rule for rule in CONFIG["allowed_hosts"]
        if pattern == "*"
        or fnmatch.fnmatchcase(rule, pattern)
        or fnmatch.fnmatchcase(pattern, rule)
    ]
    return {
        "filter": pattern,
        "dns_suffix": suffix or None,
        "count": len(matches),
        "allowed_host_patterns": matches,
        "blocked_host_patterns": CONFIG["blocked_hosts"],
        "defaults": CONFIG["defaults"],
        "note": "These are policy patterns, not a live inventory of DNS/Active Directory computers.",
    }


@mcp.tool()
def test_connection(server: str) -> dict[str, Any]:
    """Test WinRM to one caller-supplied hostname after allowlist validation."""
    entry = resolve_server(server)
    command = (
        "[pscustomobject]@{"
        "ComputerName=$env:COMPUTERNAME;"
        "Identity=[Security.Principal.WindowsIdentity]::GetCurrent().Name;"
        "PowerShell=$PSVersionTable.PSVersion.ToString()"
        "} | ConvertTo-Json -Compress"
    )
    started = time.monotonic()
    try:
        result = make_session(entry).run_ps(command)
        stdout = decode_output(result.std_out)
        stderr = decode_output(result.std_err)
        info = None
        if result.status_code == 0 and stdout.strip():
            try:
                info = json.loads(stdout)
            except json.JSONDecodeError:
                info = {"raw": stdout}
        LOG.info("test_connection host=%s exit_code=%s duration_ms=%d", entry["host"], result.status_code, int((time.monotonic() - started) * 1000))
        return {
            "ok": result.status_code == 0,
            "server": entry["host"],
            "exit_code": result.status_code,
            "remote": info,
            "stdout": stdout,
            "stderr": stderr,
        }
    except Exception as exc:
        LOG.warning("test_connection failed host=%s error=%s", entry["host"], type(exc).__name__)
        return {"ok": False, "server": entry["host"], "error": f"{type(exc).__name__}: {exc}"}


@mcp.tool()
def run_powershell(server: str, command: str, timeout_sec: int = 120) -> dict[str, Any]:
    """Run PowerShell on one caller-supplied allow-listed host. This can change remote state."""
    entry = resolve_server(server)
    if not isinstance(command, str) or not command.strip():
        raise ValueError("PowerShell command must not be empty.")
    if len(command) > MAX_COMMAND_CHARS:
        raise ValueError(f"Command exceeds the {MAX_COMMAND_CHARS}-character limit.")
    if not 15 <= timeout_sec <= 900:
        raise ValueError("timeout_sec must be between 15 and 900 seconds.")

    started = time.monotonic()
    try:
        result = make_session(entry, timeout_sec=timeout_sec + 30).run_ps(command)
        stdout, stdout_truncated = trim_output(decode_output(result.std_out))
        stderr, stderr_truncated = trim_output(decode_output(result.std_err))
        duration_ms = int((time.monotonic() - started) * 1000)
        LOG.info("run_powershell host=%s exit_code=%s duration_ms=%d", entry["host"], result.status_code, duration_ms)
        return {
            "ok": result.status_code == 0,
            "server": entry["host"],
            "exit_code": result.status_code,
            "duration_ms": duration_ms,
            "stdout": stdout,
            "stderr": stderr,
            "stdout_truncated": stdout_truncated,
            "stderr_truncated": stderr_truncated,
        }
    except Exception as exc:
        LOG.warning("run_powershell failed host=%s error=%s", entry["host"], type(exc).__name__)
        return {
            "ok": False,
            "server": entry["host"],
            "error": f"{type(exc).__name__}: {exc}",
            "duration_ms": int((time.monotonic() - started) * 1000),
        }


def main() -> int:
    global CREDENTIALS, CONFIG, CONFIG_PATH

    parser = argparse.ArgumentParser(description="Local MCP server for allow-listed Windows WinRM administration.")
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.json"))
    parser.add_argument("--host", default=None, help="HTTP bind address.")
    parser.add_argument("--port", type=int, default=None, help="HTTP port.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--daemon", action="store_true", help="Prompt for credentials, then run in the background.")
    mode.add_argument("--down", action="store_true", help="Gracefully stop the background MCP server.")
    args = parser.parse_args()

    pid_file, log_file = runtime_paths()
    if args.down:
        return stop_daemon(pid_file)

    try:
        acquire_instance_lock(pid_file.with_suffix(".lock"))
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.daemon and daemon_already_running(pid_file):
        return 1

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    CONFIG_PATH = args.config
    try:
        CONFIG = load_config(CONFIG_PATH)
        mcp_config = json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("mcp", {})

        if args.host is None:
            args.host = mcp_config.get("host", MCP_HOST)

        if args.port is None:
            args.port = int(mcp_config.get("port", MCP_PORT))

        if not 1 <= args.port <= 65535:
            raise ValueError("MCP port must be between 1 and 65535.")

    except Exception as exc:
        LOG.error("%s", exc)
        return 2

    print("WinRM MCP Server", file=sys.stderr)
    print("----------------", file=sys.stderr)
    print(f"Config: {CONFIG_PATH}", file=sys.stderr)
    print(f"Allowed host patterns: {len(CONFIG['allowed_hosts'])}", file=sys.stderr)

    configured_credentials = CONFIG.pop("credentials", {})
    username = configured_credentials.get("username")
    password = configured_credentials.get("password")

    if not username:
        username = input("Domain username (DOMAIN\\user): ").strip()
    else:
        print("[INFO] Username loaded from config.", file=sys.stderr)
        print(f"       Username: {username}", file=sys.stderr)

    if not username:
        print("Username is required.", file=sys.stderr)
        return 2

    if not password:
        password = getpass.getpass("Password: ")
    else:
        print("[INFO] Password loaded from config.", file=sys.stderr)

    if not password:
        print("Password is required.", file=sys.stderr)
        return 2

    CREDENTIALS = Credentials(username=username, password=password)
    username = None
    password = None
    configured_credentials = None

    daemon_mode = False
    daemon_start_time = None

    if args.daemon:
        try:
            is_child, daemon_pid = daemonize(log_file, pid_file)
        except Exception as exc:
            LOG.error("Unable to start daemon: %s", exc)
            return 1

        if not is_child:
            print(f"[OK] WinRM MCP started in background (PID {daemon_pid}).")
            print(f"[INFO] Log file: {log_file}")
            print("[INFO] Stop with: ./start.sh --down")
            return 0

        daemon_mode = True
        daemon_start_time = proc_start_time(os.getpid())
        print("[OK] Credentials loaded into process memory.", file=sys.stderr)
        print(f"[OK] MCP endpoint: http://{args.host}:{args.port}/mcp", file=sys.stderr)
        print(f"[INFO] Running in background. PID: {os.getpid()}", file=sys.stderr)
        print(f"[INFO] Log file: {log_file}", file=sys.stderr)
    else:
        print("[OK] Credentials loaded into process memory.", file=sys.stderr)
        print(f"[OK] MCP endpoint: http://{args.host}:{args.port}/mcp", file=sys.stderr)
        print("[INFO] Press Ctrl+C to stop and discard credentials.", file=sys.stderr)

    try:
        mcp.run(transport="streamable-http", host=args.host, port=args.port, streamable_http_path="/mcp")
    except KeyboardInterrupt:
        pass
    finally:
        if CREDENTIALS is not None:
            CREDENTIALS.password = ""
            CREDENTIALS.username = ""
        CREDENTIALS = None
        if daemon_mode and daemon_start_time is not None:
            remove_pid_record(pid_file, os.getpid(), daemon_start_time)
        print("[INFO] Credentials references cleared. Server stopped.", file=sys.stderr)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
