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

- `dns_suffix`: автоматически добавляется к короткому имени. Например, `srv-sql-01` превращается в `srv-sql-01.mydomain.local`.
- `allowed_hosts`: обязательный список разрешённых точных имён или glob-шаблонов. Примеры: `myserver.mydomain.local`, `myserver*`, `*`.
- `blocked_hosts`: необязательные запрещающие шаблоны. Запрет имеет приоритет над разрешением.
- `defaults`: общие WinRM параметры. Для HTTPS по умолчанию используется порт 5986 и проверка TLS-сертификата, для HTTP порт: 5985
- `ca_trust_path`: необязательный путь к PEM bundle внутреннего CA. Если CA уже установлен в системное хранилище, оставьте `null`.
- `username`: пользователь с доменом. Если не указывать, то спросит при запуске
- `password`: пароль (Внимание: хранится открытым текстом!!). Если не указывать, то спросит при запуске

Старайтесь в целях безопасности не использовать `allowed_hosts: ["*"]`. Чем уже шаблоны, тем лучше. Например, `srv-sql-*.mydomain.local` предпочтительнее `*.mydomain.local`.


## Установка

### 1. Установка системных зависимостей

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip
```

### 2. Клонирование репозитория

```bash
cd ~
git clone https://github.com/eugenysk/winrm-mcp.git
cd winrm-mcp
```

### 3. Создание виртуального окружения Python

```bash
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

### 4. Настройка WinRM MCP

```bash
cp servers.example.json servers.json
chmod 600 servers.json
nano servers.json
```

Отредактируйте `servers.json` в соответствии с вашей инфраструктурой. Описание параметров приведено в разделе [Конфигурация](#конфигурация).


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
