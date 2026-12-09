# WinRM MCP

A local MCP server for executing PowerShell commands on Windows Servers over WinRM.

## How It Works

The agent passes the hostname directly to `test_connection` or `run_powershell`.

MCP normalizes the hostname, appends `dns_suffix` if necessary, validates it against `allowed_hosts` and `blocked_hosts`, and then connects using the common WinRM settings defined in `defaults`.

There is no need to maintain a predefined list of servers.

## Tools

- `list_servers(server="*")` — displays allowlist rules. `*` returns all rules; a pattern such as `srv-sql-*` filters the rules.
- `test_connection(server)` — tests connectivity to the specified hostname after allowlist validation.
- `run_powershell(server, command, timeout_sec=120)` — executes PowerShell on the specified hostname after allowlist validation.

`list_servers("*")` displays the configured allowlist patterns. It does not discover actual machines in DNS or Active Directory.

## Configuration

Example `servers.json`:

```json
{
  "dns_suffix": "mydomain.local",
  "defaults": {
    "scheme": "https",
    "port": 5986,
    "transport": "ntlm",
    "ca_trust_path": null,
    "username": "MYDOMAIN\\username",
    "password": "YOUR_PASSWORD"
  },
  "allowed_hosts": [
    "srv-sql-*",
    "srv-data*"
  ],
  "blocked_hosts": [
    "srv-dc*"
  ]
}
```

Configuration parameters:

- `dns_suffix`: automatically appended to short hostnames. For example, `srv-sql-01` becomes `srv-sql-01.mydomain.local`.
- `allowed_hosts`: required list of permitted hostnames or glob patterns. Examples: `myserver.mydomain.local`, `myserver*`, `*`.
- `blocked_hosts`: optional list of explicitly denied hostname patterns. Deny rules take precedence over allow rules.
- `defaults`: common WinRM connection settings. HTTPS uses port 5986 by default, while HTTP uses port 5985. TLS certificate validation is enabled for HTTPS.
- `ca_trust_path`: optional path to an internal CA PEM bundle. Set to `null` if the CA is already installed in the system trust store.
- `username`: domain username. If omitted, the username is requested at startup.
- `password`: password (**stored in plain text if configured**). If omitted, the password is requested at startup.

For security reasons, avoid using `allowed_hosts: ["*"]` where possible. More restrictive patterns are preferable. For example, `srv-sql-*.mydomain.local` is better than `*.mydomain.local`.


## Installation

### 1. Install system dependencies

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip
```

### 2. Clone the repository

```bash
cd ~
git clone https://github.com/eugenysk/winrm-mcp.git
cd winrm-mcp
```

### 3. Set up Python environment

```bash
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

### 4. Configure WinRM MCP

```bash
cp servers.example.json servers.json
chmod 600 servers.json
nano servers.json
```

Edit `servers.json` according to your environment. See the [Configuration](#configuration) section for details.


## Running

```bash
./start.sh
```

At startup, MCP checks whether credentials are configured in `defaults`:

- If `username` is not specified, it prompts for the username.
- If `password` is not specified, it prompts for the password.
- If both are configured, the server starts without prompting.

Credentials entered interactively are not written to disk. They are kept in process memory until the server is stopped.

If the password is specified in `servers.json`, it is stored there in plain text.

By default, MCP listens only on `127.0.0.1:8765`.

Endpoint: `http://127.0.0.1:8765/mcp`

## Codex CLI

Add the following to `~/.codex/config.toml`:

```toml
[mcp_servers.winrm]
url = "http://127.0.0.1:8765/mcp"
tool_timeout_sec = 960
```

## Cursor CLI

Add the following to `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "winrm": {
      "url": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

## Usage Examples

```text
list_servers(server="*")
test_connection(server="srv-app-01")
run_powershell(server="srv-app-01", command="Get-Service WinRM")
```

If `dns_suffix` is configured, short hostnames are automatically expanded. Fully qualified DNS names can also be supplied.

## Security

- MCP listens only on the loopback interface. Do not expose the endpoint to your LAN or the Internet.
- The allowlist restricts which hostnames MCP can connect to. It does not restrict the PowerShell commands that can be executed on an allowed server.
- `run_powershell` executes arbitrary PowerShell commands using the permissions of the configured domain account. Use a dedicated account with the minimum required privileges and JEA where possible.
- Since Codex/Cursor run with root access, they can technically read the MCP process memory. Keeping credentials in RAM prevents accidental exposure in prompts but does not isolate secrets from root or a compromised agent.
- When the process stops, references to credentials are cleared on a best-effort basis. Python does not guarantee the physical zeroization of all copies of immutable strings.
