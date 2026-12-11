# WinRM MCP

Локальный MCP-сервер для выполнения PowerShell на Windows Server через WinRM.

## Принцип работы

Агент сам передаёт hostname в `test_connection` или `run_powershell`. MCP нормализует имя, при необходимости добавляет `dns_suffix`, проверяет его по `allowed_hosts` и `blocked_hosts`, затем подключается к этому адресу по общим параметрам WinRM из `defaults`.

Список серверов заранее перечислять не нужно.

## Инструменты

- `list_servers(server="*")` — показывает правила allowlist. `*` возвращает все правила; маска, например `srv-sql-*`, фильтрует правила.
- `test_connection(server)` — проверяет подключение к указанному hostname после проверки allowlist.
- `run_powershell(server, command, timeout_sec=120)` — выполняет PowerShell на одном указанном hostname после проверки allowlist.

`list_servers("*")` показывает именно разрешённые шаблоны, а не делает discovery реальных машин в DNS или Active Directory.

## Конфигурация

Пример:

```json
{
  "mcp": {
    "host": "127.0.0.1",
    "port": 8766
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

- `mcp`: что слушает mcp сервер (IP и порт). По умолчанию: 127.0.0.1:8755
- `dns_suffix`: автоматически добавляется к короткому имени. Например, `srv-sql-01` превращается в `srv-sql-01.mydomain.local`.
- `allowed_hosts`: обязательный список разрешённых точных имён или glob-шаблонов. Примеры: `myserver.mydomain.local`, `myserver*`, `*`.
- `blocked_hosts`: необязательные запрещающие шаблоны. Запрет имеет приоритет над разрешением.
- `defaults`: общие WinRM параметры. Для HTTPS по умолчанию используется порт 5986 и проверка TLS-сертификата, для HTTP порт: 5985
    `ca_trust_path`: необязательный путь к PEM bundle внутреннего CA. Если CA уже установлен в системное хранилище, оставьте `null`.
    `username`: пользователь с доменом. Если не указывать, то спросит при запуске
    `password`: пароль (Внимание: хранится открытым текстом!!). Если не указывать, то спросит при запуске

Старайтесь в целях безопасности не использовать `allowed_hosts: ["*"]`. Чем уже шаблоны, тем лучше. Например, `srv-sql-*.mydomain.local` предпочтительнее `*.mydomain.local`.

## Установка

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

## Запуск

```bash
./start.sh
```

При запуске MCP проверяет наличие credentials в `defaults`:
- Если `username` не указан — запрашивает логин.
- Если `password` не указан — запрашивает пароль.
- Если оба указаны — запускается без дополнительных запросов.

Введённые интерактивно credentials не записываются на диск и хранятся в памяти процесса до его остановки.
Если пароль указан в `servers.json`, он хранится там в открытом виде.

По умолчанию MCP слушает только `127.0.0.1:8765`, endpoint: `http://127.0.0.1:8765/mcp`.

### Запуск в фоновом режиме

Для запуска MCP-сервера в фоне используйте:

```bash
./start.sh --daemon
```

При необходимости сервер запросит доменную учётную запись и пароль. После ввода credentials процесс автоматически перейдёт в фоновый режим, а терминал освободится.

Если credentials указаны в `servers.json`, дополнительных запросов не будет.

**Управление сервером:**

Остановка:

```bash
./start.sh --down
```

Просмотр логов в реальном времени:

```bash
tail -f winrm-mcp.log
```

Проверка процесса:

```bash
ps -fp "$(cat winrm-mcp.pid)"
```

Файлы управления располагаются непосредственно в каталоге проекта:
- `winrm-mcp.pid` — PID фонового процесса.
- `winrm-mcp.log` — журнал работы сервера.
- `winrm-mcp.lock` — файл блокировки от повторного запуска.

Повторный запуск второго экземпляра MCP запрещён. Для запуска новой копии сначала остановите работающий экземпляр.

Для остановки foreground-процесса используйте `Ctrl+C`.

В фоновом режиме credentials остаются в памяти процесса до его остановки.


## Codex CLI

В `~/.codex/config.toml`:

```toml
[mcp_servers.winrm]
url = "http://127.0.0.1:8765/mcp"
tool_timeout_sec = 960
```

## Cursor CLI

В `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "winrm": {
      "url": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

## Примеры вызовов

```text
list_servers(server="*")
test_connection(server="srv-app-01")
run_powershell(server="srv-app-01", command="Get-Service WinRM")
```

Если задан `dns_suffix`, короткое имя автоматически дополняется им. Можно передавать и полное DNS-имя.

## Безопасность

- MCP слушает только loopback. Не публикуйте endpoint в LAN/Internet.
- Allowlist ограничивает hostname, к которому разрешено подключаться. Он не ограничивает PowerShell-команды на разрешённом сервере.
- `run_powershell` выполняет произвольный PowerShell с правами доменной учётной записи. Используйте отдельную учётную запись с минимальными правами и по возможности JEA.
- Поскольку Codex/Cursor работают с root-доступом, они технически могут прочитать память процесса. Хранение credentials в RAM предотвращает их случайную передачу в prompt, но не изолирует секрет от root/скомпрометированного агента.
- При остановке процесса ссылки на credentials очищаются best-effort; Python не гарантирует физическое обнуление всех копий immutable strings.

## Тест доступности WinRM на сервере

run in powershell from client-pc:
`Enter-PSSession -ComputerName server.domain.local -Credential (Get-Credential) -Authentication Negotiate`
