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
  "mcp": {
    "host": "127.0.0.1",
    "port": 8765
  },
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

- `mcp`: mcp server listening (IP and Port). Default: 127.0.0.1:8755
- `dns_suffix`: automatically appended to short hostnames. For example, `srv-sql-01` becomes `srv-sql-01.mydomain.local`.
- `allowed_hosts`: required list of permitted hostnames or glob patterns. Examples: `myserver.mydomain.local`, `myserver*`, `*`.
- `blocked_hosts`: optional list of explicitly denied hostname patterns. Deny rules take precedence over allow rules.
- `defaults`: common WinRM connection settings. HTTPS uses port 5986 by default, while HTTP uses port 5985. TLS certificate validation is enabled for HTTPS.
    `ca_trust_path`: optional path to an internal CA PEM bundle. Set to `null` if the CA is already installed in the system trust store.
    `username`: domain username. If omitted, the username is requested at startup.
    `password`: password (**stored in plain text if configured**). If omitted, the password is requested at startup.

For security reasons, avoid using `allowed_hosts: ["*"]` where possible. More restrictive patterns are preferable. For example, `srv-sql-*.mydomain.local` is better than `*.mydomain.local`.

## Installation

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip

cd ~/winrm-mcp
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

cp servers.example.json servers.json
chmod 600 servers.json
nano servers.json
```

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

### Running in the Background

To start the MCP server in the background, run:

```bash
./start.sh --daemon
```

The server will prompt for domain credentials if they are not configured in `servers.json`. After credentials are entered, the process automatically detaches and continues running in the background, returning control to the terminal.

If credentials are configured in `servers.json`, no additional prompts are displayed.

**Server management:**

Stop the server:

```bash
./start.sh --down
```

View logs in real time:

```bash
tail -f winrm-mcp.log
```

Check the running process:

```bash
ps -fp "$(cat winrm-mcp.pid)"
```

Runtime files are stored directly in the project directory:
- `winrm-mcp.pid` — background process PID.
- `winrm-mcp.log` — server log.
- `winrm-mcp.lock` — lock file preventing multiple instances.

Starting a second MCP instance is not allowed. Stop the currently running instance before starting another one.

To stop a foreground process, use `Ctrl+C`.

In background mode, credentials remain in process memory until the server is stopped.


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

## WinRM access test

run in powershell from client-pc:
`Enter-PSSession -ComputerName server.domain.local -Credential (Get-Credential) -Authentication Negotiate`
