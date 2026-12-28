# win-toolkit-mcp

[![win-toolkit-mcp MCP server - quality and maintenance score on Glama](https://glama.ai/mcp/servers/AtomikSage/win-toolkit-mcp/badges/card.svg?v=1.5.0)](https://glama.ai/mcp/servers/AtomikSage/win-toolkit-mcp)

[![Listed on mcpservers.org](https://mcpservers.org/badge.svg)](https://mcpservers.org/servers/atomiksage/win-toolkit-mcp)

[![CI](https://github.com/AtomikSage/win-toolkit-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/AtomikSage/win-toolkit-mcp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org)
[![Platform](https://img.shields.io/badge/platform-Windows-lightgrey.svg)](https://github.com/AtomikSage/win-toolkit-mcp)
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-atomiksage-win-toolkit-mcp-a3a1d579/badge.svg)](https://www.tensorblock.co/mcp/servers/github-atomiksage-win-toolkit-mcp-a3a1d579)


**MCP server for Windows files, disks, hosts file and network diagnostics.** Disk usage and SMART-style health, folder sizes, file search / duplicates / hashes, temp cleanup, hosts file management, Wi-Fi scanning and saved passwords, DNS control, Wake-on-LAN — all through the Model Context Protocol. Single Python file, **zero dependencies**, standard library only. **Windows only.**

Part of a family of Windows admin MCP servers:

- **[win-admin-mcp](https://github.com/AtomikSage/win-admin-mcp)** — system core: services, startup, processes, clipboard, screenshots, PowerShell escape hatch
- **win-toolkit-mcp** (this repo) — files, disks, hosts, Windows network diagnostics
- **[net-admin-mcp](https://github.com/AtomikSage/net-admin-mcp)** — cross-platform network tools: ping, port checks, public IP, DNS latency, speed test
- **[dev-tools-mcp](https://github.com/AtomikSage/dev-tools-mcp)** — developer toolbox: JSON, base64, JWT, regex, diffs, cron

Works with Claude Desktop, Cursor, and any MCP-compatible client.

## Tools (25)

| Tool | What it does |
|---|---|
| `get_disk_usage` | total / free / used space with a usage bar for every drive letter |
| `get_disk_health` | SMART-style health of physical drives (Get-PhysicalDisk): SSD/HDD, status, capacity |
| `get_folder_size` | total size of every subfolder inside a folder, sorted descending |
| `find_files` | recursive file search by wildcard name (`*.log`, `report*.docx`) |
| `find_large_files` | biggest files in a tree above a size threshold, largest first |
| `find_duplicates` | duplicate files by CONTENT (size grouping + SHA-256), not just by name |
| `hash_file` | MD5 / SHA-1 / SHA-256 / SHA-512 checksum of a file |
| `clean_temp` | clean Windows temp folders; `dry_run=true` (default) only reports reclaimable space |
| `read_hosts` | read the Windows hosts file |
| `add_hosts` | append an ip→hostname mapping to hosts + flush DNS cache (admin) |
| `remove_hosts` | delete hosts entries by hostname; `dry_run=true` (default) previews only |
| `get_network_info` | adapters, IPv4/IPv6, gateways, DNS servers (ipconfig) |
| `scan_wifi` | nearby Wi-Fi networks: SSID, signal, channel, band, auth per BSSID |
| `get_wifi_passwords` | recover saved Wi-Fi passwords from Windows profiles; optional `export_path` writes them to a file instead of the chat (sensitive!) |
| `set_dns` | set primary/secondary DNS on an adapter by name (admin) |
| `flush_dns` | flush the Windows DNS resolver cache |
| `wake_on_lan` | send a Wake-on-LAN magic packet to a MAC address |
| `compare_folders` | compare two directory trees: only-in-A / only-in-B / differing files (size, optional SHA-256) |
| `organize_folder` | sort files inside a folder into category subfolders (Images, Documents, ...); `dry_run=true` (default) only shows the plan |
| `backup_hosts` | save a backup copy of the hosts file (default: hosts_backup.txt next to the script) |
| `restore_hosts` | restore hosts from a backup + flush DNS; `dry_run=true` (default) previews only (admin for real restore) |
| `find_empty_folders` | locate empty directories in a tree (deepest first); `dry_run=true` (default) only lists, `dry_run=false` deletes via os.rmdir (cannot remove non-empty dirs) |
| `recent_files` | files modified within the last N days (default 7), newest first, with timestamp and size |
| `batch_rename` | rename files inside a folder by template (`{name}`/`{ext}`/`{n}`) with a wildcard filter; `dry_run=true` (default) only shows the plan, collisions/duplicates are skipped with reasons |
| `empty_recycle_bin` | Recycle Bin size and item count (SHQueryRecycleBin); `dry_run=true` (default) only reports, `dry_run=false` empties it silently |

## Install

1. Download `win_toolkit_mcp.py`
2. Add to your MCP client config. For **Claude Desktop** (`%APPDATA%\Claude\claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "win-toolkit": {
      "command": "python",
      "args": ["C:/path/to/win_toolkit_mcp.py"]
    }
  }
}
```

For **Cursor** (`~/.cursor/mcp.json`) the same block goes under `"mcpServers"`.

3. Restart the client. Done — the agent now has 25 Windows toolkit tools.

## Examples

Ask your agent:

- "Which disk is almost full?" → `get_disk_usage`
- "Is my SSD healthy?" → `get_disk_health`
- "What eats space in my user folder?" → `get_folder_size`, then `find_large_files`
- "Find duplicate photos in Downloads" → `find_duplicates`
- "Find all *.log files under the project" → `find_files`
- "Verify this ISO against its sha256 checksum" → `hash_file`
- "How much temp junk can I safely delete?" → `clean_temp` (dry-run first!)
- "Show me my hosts file / block ads.example.com" → `read_hosts` / `add_hosts`
- "What Wi-Fi networks are around and which channels are busy?" → `scan_wifi`
- "I forgot my Wi-Fi password" → `get_wifi_passwords`
- "Switch my Ethernet to Cloudflare DNS" → `set_dns`

## Safety

Most tools are read-only. The mutating ones:

- `add_hosts` — appends to the hosts file; needs admin; revert with `remove_hosts`
- `remove_hosts` — **safe by default**: `dry_run=true` only previews the lines that would be deleted; pass `dry_run=false` to actually remove
- `clean_temp` — **safe by default**: `dry_run=true` only reports how much space can be freed; pass `dry_run=false` to actually delete (locked files are skipped safely)
- `set_dns` — changes adapter DNS settings; needs admin; changes persist until you set them back (or re-enable DHCP DNS)
- `flush_dns` — clears the DNS resolver cache; harmless, at worst a few slower first lookups
- `wake_on_lan` — sends one UDP broadcast packet; can power on a sleeping PC
- `organize_folder` — **safe by default**: `dry_run=true` only shows the sort plan; pass `dry_run=false` to actually move files into category subfolders (existing files are never overwritten, there is no automatic undo)
- `backup_hosts` — copies hosts to a backup file; only touches the target you choose
- `restore_hosts` — **safe by default**: `dry_run=true` only previews; the real restore (`dry_run=false`) overwrites the hosts file and needs admin; pair it with `backup_hosts` first
- `find_empty_folders` — **safe by default**: `dry_run=true` only lists empty directories; the real run (`dry_run=false`) deletes them via os.rmdir, which physically cannot remove a non-empty directory
- `batch_rename` — **safe by default**: `dry_run=true` only shows the rename plan; `dry_run=false` renames files (existing files are never overwritten, collisions and invalid names are skipped with reasons)
- `empty_recycle_bin` — **safe by default**: `dry_run=true` only reports bin size and item count; `dry_run=false` empties the Recycle Bin for good (there is no undo)

`get_wifi_passwords` reveals saved Wi-Fi passwords — show results only to the machine owner.

---

# win-toolkit-mcp (RU)

**MCP-сервер для файлов, дисков, hosts и сетевой диагностики Windows.** Занятое место и здоровье дисков, размеры папок, поиск файлов / дублей / хеши, очистка temp, управление hosts-файлом, сканирование Wi-Fi и сохранённые пароли, настройка DNS, Wake-on-LAN — всё через Model Context Protocol. Один Python-файл, **без зависимостей**, только стандартная библиотека. **Только Windows.**

Часть семейства MCP-серверов для администрирования Windows:

- **[win-admin-mcp](https://github.com/AtomikSage/win-admin-mcp)** — системное ядро: службы, автозагрузка, процессы, буфер обмена, скриншоты, PowerShell
- **win-toolkit-mcp** (этот репозиторий) — файлы, диски, hosts, Windows-сетевая диагностика
- **[net-admin-mcp](https://github.com/AtomikSage/net-admin-mcp)** — кроссплатформенная сеть: ping, проверка портов, внешний IP, задержка DNS, тест скорости
- **[dev-tools-mcp](https://github.com/AtomikSage/dev-tools-mcp)** — набор разработчика: JSON, base64, JWT, regex, diff, cron

Работает с Claude Desktop, Cursor и любым MCP-совместимым клиентом.

## Инструменты (25)

| Инструмент | Что делает |
|---|---|
| `get_disk_usage` | всего / свободно / занято с индикатором по каждой букве диска |
| `get_disk_health` | SMART-подобное здоровье физических дисков (Get-PhysicalDisk) |
| `get_folder_size` | суммарный размер каждой подпапки, по убыванию |
| `find_files` | рекурсивный поиск файлов по шаблону имени |
| `find_large_files` | самые большие файлы в дереве выше порога размера |
| `find_duplicates` | дубли файлов по СОДЕРЖИМОМУ (размер + SHA-256) |
| `hash_file` | MD5 / SHA-1 / SHA-256 / SHA-512 хеш файла |
| `clean_temp` | очистка temp-папок Windows; по умолчанию dry-run |
| `read_hosts` | чтение hosts-файла Windows |
| `add_hosts` | добавить запись ip→hostname в hosts + сброс DNS-кеша (админ) |
| `remove_hosts` | удалить записи по hostname; по умолчанию только превью |
| `get_network_info` | адаптеры, IPv4/IPv6, шлюзы, DNS-серверы (ipconfig) |
| `scan_wifi` | Wi-Fi сети рядом: SSID, сигнал, канал, диапазон, защита |
| `get_wifi_passwords` | восстановить сохранённые пароли Wi-Fi; опциональный `export_path` пишет их в файл вместо чата (конфиденциально!) |
| `set_dns` | сменить DNS-серверы на адаптере по имени (админ) |
| `flush_dns` | сбросить DNS-кеш резолвера Windows |
| `wake_on_lan` | отправить magic-пакет Wake-on-LAN по MAC-адресу |
| `compare_folders` | сравнить два дерева папок: только-в-A / только-в-B / различающиеся файлы (размер, опционально SHA-256) |
| `organize_folder` | рассортировать файлы в папке по категориям (Images, Documents, ...); по умолчанию только план (dry-run) |
| `backup_hosts` | сохранить резервную копию hosts (по умолчанию hosts_backup.txt рядом со скриптом) |
| `restore_hosts` | восстановить hosts из бэкапа + сброс DNS-кеша; по умолчанию только превью (для реального — админ) |
| `find_empty_folders` | найти пустые папки в дереве (сначала самые глубокие); по умолчанию только список, `dry_run=false` удаляет через os.rmdir (непустые физически не трогает) |
| `recent_files` | файлы, изменённые за последние N дней (по умолчанию 7), новейшие сверху, с датой и размером |
| `batch_rename` | массовое переименование файлов в папке по шаблону (`{name}`/`{ext}`/`{n}`) с фильтром-шаблоном; по умолчанию только план, коллизии и дубли пропускаются с причинами |
| `empty_recycle_bin` | размер и число объектов в Корзине (SHQueryRecycleBin); по умолчанию только отчёт, `dry_run=false` очищает её без диалогов |

## Установка

1. Скачайте `win_toolkit_mcp.py`
2. Добавьте в конфиг MCP-клиента. Для **Claude Desktop** (`%APPDATA%\Claude\claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "win-toolkit": {
      "command": "python",
      "args": ["C:/path/to/win_toolkit_mcp.py"]
    }
  }
}
```

Для **Cursor** (`~/.cursor/mcp.json`) тот же блок внутри `"mcpServers"`.

3. Перезапустите клиент — у агента появилось 25 инструментов.

## Примеры запросов

- «Какой диск почти заполнен?» → `get_disk_usage`
- «Проверь здоровье SSD» → `get_disk_health`
- «Что занимает место в моей папке пользователя?» → `get_folder_size`, затем `find_large_files`
- «Найди дубли фотографий в Загрузках» → `find_duplicates`
- «Сколько места освободится, если почистить temp?» → `clean_temp` (сначала dry-run!)
- «Покажи hosts / заблокируй ads.example.com» → `read_hosts` / `add_hosts`
- «Какие Wi-Fi сети рядом и на каких каналах?» → `scan_wifi`
- «Забыл пароль от Wi-Fi» → `get_wifi_passwords`

## Безопасность

Большинство инструментов — только чтение. Мутирующие:

- `add_hosts` — пишет в hosts-файл; нужен админ; откат через `remove_hosts`
- `remove_hosts` — **по умолчанию безопасен**: `dry_run=true` лишь показывает, что будет удалено; для реального удаления — `dry_run=false`
- `clean_temp` — **по умолчанию безопасен**: `dry_run=true` только считает освобождаемое место; `dry_run=false` удаляет (занятые файлы пропускаются)
- `set_dns` — меняет DNS на адаптере; нужен админ; действует, пока не вернёте обратно (или DHCP)
- `flush_dns` — очищает DNS-кеш; безвреден
- `wake_on_lan` — один UDP broadcast-пакет; может включить спящий ПК
- `organize_folder` — **по умолчанию безопасен**: `dry_run=true` показывает только план сортировки; `dry_run=false` реально перемещает файлы по подпапкам (существующие файлы не перезаписываются, автоматического отката нет)
- `backup_hosts` — копирует hosts в файл бэкапа; трогает только выбранную цель
- `restore_hosts` — **по умолчанию безопасен**: `dry_run=true` показывает превью; реальное восстановление (`dry_run=false`) перезаписывает hosts и требует админа; сначала сделайте `backup_hosts`
- `find_empty_folders` — **по умолчанию безопасен**: `dry_run=true` только показывает пустые папки; реальный запуск (`dry_run=false`) удаляет их через os.rmdir, который физически не может удалить непустую папку
- `batch_rename` — **по умолчанию безопасен**: `dry_run=true` показывает только план переименования; `dry_run=false` реально переименовывает (существующие файлы не перезаписываются, коллизии и недопустимые имена пропускаются с причинами)
- `empty_recycle_bin` — **по умолчанию безопасен**: `dry_run=true` только сообщает размер и число объектов; `dry_run=false` очищает Корзину навсегда (отката нет)

`get_wifi_passwords` показывает сохранённые пароли Wi-Fi — выводите только владельцу машины.

## License

MIT — see [LICENSE](LICENSE).
