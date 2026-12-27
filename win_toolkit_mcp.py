# -*- coding: utf-8 -*-
"""
win-toolkit-mcp — MCP server for Windows files, disks, hosts and network diagnostics.
Disk usage and health, folder sizes, file search/duplicates/hashes, temp cleanup,
hosts file management, Wi-Fi scan/passwords, DNS control, Wake-on-LAN,
empty-folder cleanup, recent-file audit, batch rename and Recycle Bin control —
all via JSON-RPC 2.0 over stdio (protocol 2024-11-05).
Single file, standard library only. No dependencies. Windows only.

Companion of win-admin-mcp (system core: services, startup, processes, PowerShell)
and net-admin-mcp (cross-platform network tools: ping, ports, public IP, speed).

Claude Desktop config (%APPDATA%\\Claude\\claude_desktop_config.json):
{
  "mcpServers": {
    "win-toolkit": {
      "command": "python",
      "args": ["C:\\path\\to\\win_toolkit_mcp.py"]
    }
  }
}
"""
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

IS_WINDOWS = os.name == "nt"


def require_windows():
    if not IS_WINDOWS:
        raise RuntimeError("Этот инструмент доступен только на Windows")

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "win-toolkit-mcp"
SERVER_VERSION = "1.5.0"


# --------------------------------------------------------------------------- #
#  helpers
# --------------------------------------------------------------------------- #
def _decode(data):
    """Decode console output: UTF-8 if valid, else OEM (cp866 on Russian Windows)."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp866", errors="replace")


def run_hidden(args, timeout=60):
    """Run a console command without flashing a window; return stdout."""
    r = subprocess.run(
        args, capture_output=True, timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return _decode(r.stdout), _decode(r.stderr), r.returncode


def ps_json(command, timeout=60):
    """PowerShell command that must output JSON."""
    out, err, code = run_hidden(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command], timeout)
    if code != 0 or not out.strip():
        raise RuntimeError(err.strip() or "PowerShell вернул пустой ответ")
    return json.loads(out)


def text_result(text):
    return {"content": [{"type": "text", "text": text}]}


def err_result(text):
    return {"content": [{"type": "text", "text": "Ошибка: " + text}], "isError": True}


# --------------------------------------------------------------------------- #
#  tools implementation
# --------------------------------------------------------------------------- #
HOSTS = r"C:\Windows\System32\drivers\etc\hosts"
HOSTS_BACKUP = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "hosts_backup.txt")


def tool_read_hosts(args=None):
    require_windows()
    try:
        with open(HOSTS, encoding="utf-8", errors="replace") as fh:
            return text_result(fh.read())
    except OSError as exc:
        return err_result(str(exc))


def tool_add_hosts(args):
    require_windows()
    ip, hostname = args.get("ip", ""), args.get("hostname", "")
    if not ip or not hostname:
        return err_result("Нужны ip и hostname")
    try:
        with open(HOSTS, "a", encoding="utf-8") as fh:
            fh.write(f"\n{ip}\t{hostname}\n")
        run_hidden(["ipconfig", "/flushdns"])
        return text_result(f"Добавлено: {ip} → {hostname} (DNS-кеш сброшен)")
    except PermissionError:
        return err_result("Нужны права администратора для записи в hosts")
    except OSError as exc:
        return err_result(str(exc))


def tool_remove_hosts(args):
    require_windows()
    hostname = (args.get("hostname") or "").strip().lower()
    if not hostname:
        return err_result("Укажите hostname (имя из read_hosts)")
    dry_run = bool(args.get("dry_run", True))
    try:
        with open(HOSTS, encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
    except OSError as exc:
        return err_result(str(exc))
    removed, kept = [], []
    for line in lines:
        stripped = line.strip()
        hit = False
        if stripped and not stripped.startswith("#"):
            parts = stripped.split()
            hit = hostname in [p.lower() for p in parts[1:]]
        (removed if hit else kept).append(line)
    if not removed:
        return text_result(f"Записей с именем «{hostname}» в hosts не найдено — файл не изменён.")
    if dry_run:
        preview = "".join("  " + l for l in removed)
        return text_result(
            f"DRY-RUN: будут удалены {len(removed)} строк(и) с «{hostname}»:\n{preview}"
            f"Файл не изменён. Для реального удаления вызовите с dry_run=false.")
    try:
        with open(HOSTS, "w", encoding="utf-8") as fh:
            fh.writelines(kept)
        run_hidden(["ipconfig", "/flushdns"])
    except PermissionError:
        return err_result("Нужны права администратора для записи в hosts")
    except OSError as exc:
        return err_result(str(exc))
    shown = "".join("  " + l for l in removed)
    return text_result(
        f"Удалено {len(removed)} строк(и) с «{hostname}» (DNS-кеш сброшен):\n{shown}")


def _dir_size_fast(path, deadline):
    """Быстрый подсчёт размера папки через scandir; по дедлайну выходит с частичным."""
    total = 0
    stack = [path]
    while stack:
        if time.monotonic() > deadline:
            return total, False
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                        elif entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue
    return total, True


def tool_clean_temp(args):
    import threading
    dry_run = bool(args.get("dry_run", True))
    targets = [tempfile.gettempdir(),
               r"C:\Windows\Temp",
               os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Microsoft\Windows\INetCache")]
    deadline = time.monotonic() + 25  # не дольше ~25 секунд на подсчёт
    results = {"total": 0, "removed": 0, "skipped": 0, "partial": False}
    lock = threading.Lock()

    def process(target):
        if not os.path.isdir(target):
            return
        try:
            entries = list(os.scandir(target))
        except OSError:
            return
        for entry in entries:
            p = entry.path
            try:
                if entry.is_file(follow_symlinks=False) or entry.is_symlink():
                    size = entry.stat(follow_symlinks=False).st_size
                    if not dry_run:
                        os.remove(p)
                    with lock:
                        results["total"] += size
                        results["removed"] += 1
                elif entry.is_dir(follow_symlinks=False):
                    if dry_run:
                        size, complete = _dir_size_fast(p, deadline)
                        with lock:
                            results["total"] += size
                            results["removed"] += 1
                            if not complete:
                                results["partial"] = True
                    else:
                        shutil.rmtree(p, ignore_errors=True)
                        with lock:
                            results["removed"] += 1
            except (OSError, PermissionError):
                with lock:
                    results["skipped"] += 1

    threads = [threading.Thread(target=process, args=(t,), daemon=True) for t in targets]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    mb = results["total"] / (1024 * 1024)
    if dry_run:
        note = " (подсчёт неполный — большие папки)" if results["partial"] else ""
        return text_result(
            f"МОЖНО освободить (dry-run): {mb:.1f} МБ{note}\n"
            f"Объектов: {results['removed']}, пропущено (заняты/нет доступа): {results['skipped']}")
    return text_result(
        f"Очистка завершена\nОбработано объектов: {results['removed']}, "
        f"пропущено (заняты/нет доступа): {results['skipped']}")


def tool_find_duplicates(args):
    folder = args.get("path", "")
    min_size = int(args.get("min_size_kb", 100)) * 1024
    limit_groups = int(args.get("limit", 20))
    if not folder or not os.path.isdir(folder):
        return err_result("Укажите существующий path")
    by_size = {}
    for dp, _, fs in os.walk(folder):
        for f in fs:
            p = os.path.join(dp, f)
            try:
                size = os.path.getsize(p)
                if size >= min_size:
                    by_size.setdefault(size, []).append(p)
            except OSError:
                continue
    groups = []
    for size, paths in by_size.items():
        if len(paths) < 2:
            continue
        by_hash = {}
        for p in paths:
            try:
                h = hashlib.sha256()
                with open(p, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        h.update(chunk)
                by_hash.setdefault(h.hexdigest(), []).append(p)
            except OSError:
                continue
        for paths2 in by_hash.values():
            if len(paths2) > 1:
                groups.append((size, paths2))
        if len(groups) >= limit_groups:
            break
    if not groups:
        return text_result("Дублей не найдено.")
    lines = []
    for i, (size, paths) in enumerate(groups[:limit_groups], 1):
        lines.append(f"Группа {i} — {size // 1024} КБ × {len(paths)}:")
        lines.extend("  " + p for p in paths)
    return text_result("\n".join(lines))


def tool_hash_file(args):
    path = args.get("path", "")
    algo = args.get("algorithm", "sha256").lower()
    if algo not in ("md5", "sha1", "sha256", "sha512"):
        return err_result("algorithm: md5|sha1|sha256|sha512")
    if not os.path.isfile(path):
        return err_result("Файл не найден: " + path)
    h = hashlib.new(algo)
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return text_result(f"{algo}({os.path.basename(path)}) = {h.hexdigest()}")


def _drive_usage(root):
    """(total, free) bytes for a drive root like 'C:\\' via WinAPI (stdlib only)."""
    import ctypes
    total = ctypes.c_uint64(0)
    free = ctypes.c_uint64(0)
    if not ctypes.windll.kernel32.GetDiskFreeSpaceExW(
            root, None, ctypes.byref(total), ctypes.byref(free)):
        raise OSError(root)
    return total.value, free.value


def tool_get_disk_usage(args=None):
    lines = [f"{'Диск':4} {'Всего':>10} {'Свободно':>10} {'Занято':>7}"]
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        root = letter + ":\\"
        try:
            total, free = _drive_usage(root)
        except OSError:
            continue
        if not total:
            continue
        pct = (total - free) / total * 100
        bar = "#" * int(pct // 10) + "-" * (10 - int(pct // 10))
        lines.append(f"{root:4} {total // (1024**3):>8} GB {free // (1024**3):>8} GB [{bar}] {pct:.0f}%")
    return text_result("\n".join(lines))


def tool_get_network_info(args=None):
    lines = ["=== Адаптеры и IP ==="]
    try:
        for iface, addrs in socket.getaddrinfo(socket.gethostname(), None):
            pass
    except Exception:
        pass
    out, _, _ = run_hidden(["ipconfig"])
    lines.append(out.strip())
    return text_result("\n".join(lines)[:6000])


def tool_scan_wifi(args=None):
    require_windows()
    out, err, code = run_hidden(["netsh", "wlan", "show", "networks", "mode=bssid"], timeout=20)
    if code != 0 or not out.strip():
        return err_result("Wi-Fi адаптер не найден или выключен")
    return text_result(out.strip()[:6000])


def tool_wake_on_lan(args):
    mac = args.get("mac", "").replace("-", ":").replace(".", "").strip()
    parts = mac.split(":") if ":" in mac else [mac[i:i+2] for i in range(0, len(mac), 2)]
    if len(parts) != 6:
        return err_result("Неверный MAC (формат aa:bb:cc:dd:ee:ff)")
    mac_bytes = bytes(int(p, 16) for p in parts)
    packet = b"\xff" * 6 + mac_bytes * 16
    broadcast = args.get("broadcast", "255.255.255.255")
    port = int(args.get("port", 9))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.sendto(packet, (broadcast, port))
    return text_result(f"Magic-пакет отправлен на {':'.join(parts)} (через {broadcast}:{port})")


def tool_find_files(args):
    folder = args.get("path", "")
    pattern = (args.get("pattern") or "*").lower()
    limit = int(args.get("limit", 50))
    if not folder or not os.path.isdir(folder):
        return err_result("Укажите существующий path")
    import fnmatch
    found = []
    deadline = time.monotonic() + 30
    for dp, dns, fns in os.walk(folder):
        if time.monotonic() > deadline:
            break
        dns[:] = [d for d in dns if d.lower() not in
                  ("node_modules", ".git", "$recycle.bin", "windows", "appdata")]
        for f in fns:
            if fnmatch.fnmatch(f.lower(), pattern):
                found.append(os.path.join(dp, f))
                if len(found) >= limit:
                    break
        if len(found) >= limit:
            break
    if not found:
        return text_result(f"Файлы по шаблону «{pattern}» не найдены.")
    return text_result(f"Найдено {len(found)}:\n" + "\n".join(found))


def tool_set_dns(args):
    require_windows()
    adapter = args.get("adapter", "")
    primary = args.get("primary", "")
    secondary = args.get("secondary", "")
    if not adapter or not primary:
        return err_result("Нужны adapter (имя из get_network_info) и primary DNS")
    out, err, code = run_hidden(
        ["netsh", "interface", "ip", "set", "dns", f"name={adapter}", "static", primary], timeout=20)
    result = out.strip() or err.strip()
    if code == 0 and secondary:
        run_hidden(["netsh", "interface", "ip", "add", "dns", f"name={adapter}", secondary, "index=2"], timeout=20)
        result += f"\nДобавлен вторичный: {secondary}"
    if code != 0:
        return err_result(f"Не удалось (нужны права администратора): {result}")
    run_hidden(["ipconfig", "/flushdns"])
    return text_result(f"DNS для «{adapter}» установлен: {primary}" + (f", {secondary}" if secondary else ""))


def tool_flush_dns(args=None):
    require_windows()
    out, _, _ = run_hidden(["ipconfig", "/flushdns"])
    return text_result("DNS-кеш сброшен\n" + out.strip()[:500])


SKIP_DIRS = ("node_modules", ".git", "$recycle.bin", "windows", "appdata", "system volume information")


def tool_get_disk_health(args=None):
    require_windows()
    out, err, code = run_hidden(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         "Get-PhysicalDisk | Select-Object FriendlyName, MediaType, BusType, HealthStatus, OperationalStatus, @{n='SizeGB';e={[math]::Round($_.Size/1GB,1)}} | Format-Table -AutoSize | Out-String -Width 200"],
        timeout=30)
    if code != 0 or not out.strip():
        return err_result("Не удалось получить данные дисков: " + err.strip()[:300])
    return text_result(out.strip())


def tool_get_wifi_passwords(args=None):
    require_windows()
    out, err, code = run_hidden(["netsh", "wlan", "show", "profiles"], timeout=20)
    if code != 0:
        return err_result("Wi-Fi профили недоступны (нет адаптера?): " + err.strip()[:200])
    profiles = []
    for line in out.splitlines():
        if ":" in line and ("профиль" in line.lower() or "profile" in line.lower()):
            name = line.split(":", 1)[1].strip()
            if name:
                profiles.append(name)
    if not profiles:
        return text_result("Сохранённых Wi-Fi профилей нет")
    export_path = (args.get("export_path") or "").strip()
    lines = [f"Сохранённые Wi-Fi сети ({len(profiles)}):"]
    export_rows = []
    for name in profiles:
        out2, _, _ = run_hidden(["netsh", "wlan", "show", "profile", f"name={name}", "key=clear"], timeout=15)
        pwd = "—"
        auth = ""
        for l2 in out2.splitlines():
            ll = l2.strip().lower()
            if ("key content" in ll) or ("содержимое ключа" in ll):
                pwd = l2.split(":", 1)[1].strip() if ":" in l2 else "—"
            if ll.startswith(("authentication", "проверка подлинности")) and ":" in l2:
                auth = l2.split(":", 1)[1].strip()
        lines.append(f"  {name} [{auth}]: {pwd}")
        export_rows.append((name, auth, pwd))
    if export_path:
        try:
            with open(export_path, "w", encoding="utf-8") as fh:
                fh.write("SSID;Auth;Password\n")
                for row_name, row_auth, row_pwd in export_rows:
                    fh.write(f"{row_name};{row_auth};{row_pwd}\n")
        except OSError as exc:
            return err_result(f"Не удалось записать файл: {exc}")
        return text_result(
            f"Экспортировано {len(export_rows)} профилей в {export_path} "
            f"(формат: SSID;Auth;Password, UTF-8). "
            f"Пароли в чат не выводятся — файл храните в безопасном месте.")
    return text_result("\n".join(lines))


def tool_find_large_files(args):
    folder = args.get("path", "")
    if not os.path.isdir(folder):
        return err_result(f"Папка не найдена: {folder}")
    limit = int(args.get("limit", 20))
    min_mb = float(args.get("min_size_mb", 100))
    min_bytes = int(min_mb * 1024 * 1024)
    found = []
    deadline = time.time() + 30
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
        if time.time() > deadline:
            break
        for f in files:
            fp = os.path.join(root, f)
            try:
                st = os.stat(fp)
                if st.st_size >= min_bytes:
                    found.append((st.st_size, fp))
            except OSError:
                pass
    found.sort(reverse=True)
    if not found:
        return text_result(f"Файлов больше {min_mb:.0f} MB не найдено в {folder}")
    lines = [f"Топ-{min(limit, len(found))} файлов от {min_mb:.0f} MB в {folder}:"]
    for size, fp in found[:limit]:
        lines.append(f"{size / (1024**3):6.2f} GB  {fp}" if size >= 1024**3
                     else f"{size / (1024**2):6.0f} MB  {fp}")
    return text_result("\n".join(lines))


def tool_get_folder_size(args):
    folder = args.get("path", "")
    if not os.path.isdir(folder):
        return err_result(f"Папка не найдена: {folder}")
    depth_deadline = time.time() + 60
    rows = []

    def dir_size(path):
        total = 0
        for root, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
            if time.time() > depth_deadline:
                break
            for f in files:
                try:
                    total += os.stat(os.path.join(root, f)).st_size
                except OSError:
                    pass
        return total

    try:
        entries = [e for e in os.scandir(folder) if e.is_dir(follow_symlinks=False)]
    except OSError as e:
        return err_result(f"Нет доступа: {e}")
    for e in entries:
        rows.append((dir_size(e.path), e.name))
    rows.sort(reverse=True)
    lines = [f"Размер папок в {folder}:"]
    total_shown = 0
    for size, name in rows[:30]:
        total_shown += size
        lines.append(f"{size / (1024**3):8.2f} GB  {name}" if size >= 1024**3
                     else f"{size / (1024**2):8.0f} MB  {name}")
    lines.append(f"---\nИтого (показано): {total_shown / (1024**3):.2f} GB")
    return text_result("\n".join(lines))


def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _snapshot_tree(root, deadline):
    """relative path -> size for all files, skipping junk dirs."""
    snap = {}
    for dp, dns, fns in os.walk(root):
        if time.monotonic() > deadline:
            break
        dns[:] = [d for d in dns if d.lower() not in SKIP_DIRS]
        for f in fns:
            fp = os.path.join(dp, f)
            try:
                snap[os.path.relpath(fp, root)] = os.path.getsize(fp)
            except OSError:
                continue
    return snap


def tool_compare_folders(args):
    a = args.get("path_a", "")
    b = args.get("path_b", "")
    if not os.path.isdir(a):
        return err_result(f"Папка не найдена: {a}")
    if not os.path.isdir(b):
        return err_result(f"Папка не найдена: {b}")
    limit = int(args.get("limit", 50))
    use_hash = bool(args.get("hash", False))
    deadline = time.monotonic() + 60
    snap_a = _snapshot_tree(a, deadline)
    snap_b = _snapshot_tree(b, deadline)
    only_a = sorted(set(snap_a) - set(snap_b))
    only_b = sorted(set(snap_b) - set(snap_a))
    common = sorted(set(snap_a) & set(snap_b))
    differ = []
    for rel in common:
        if time.monotonic() > deadline:
            break
        if snap_a[rel] != snap_b[rel]:
            differ.append(rel)
        elif use_hash:
            try:
                ha = _file_sha256(os.path.join(a, rel))
                hb = _file_sha256(os.path.join(b, rel))
            except OSError:
                differ.append(rel + "  (не удалось прочитать)")
                continue
            if ha != hb:
                differ.append(rel)
    lines = [f"Только в A ({a}): {len(only_a)}",
             f"Только в B ({b}): {len(only_b)}",
             f"Различаются: {len(differ)}",
             f"Одинаковых: {len(common) - len(differ)}"]

    def _show(title, items):
        if not items:
            return
        lines.append("")
        lines.append(title)
        for rel in items[:limit]:
            lines.append("  " + rel)
        if len(items) > limit:
            lines.append(f"  ... и ещё {len(items) - limit}")

    _show("--- Только в A:", only_a)
    _show("--- Только в B:", only_b)
    _show("--- Различаются:", differ)
    return text_result("\n".join(lines))


_ORGANIZE_CATEGORIES = {
    "Images": (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg",
               ".ico", ".tiff", ".heic"),
    "Documents": (".pdf", ".doc", ".docx", ".txt", ".md", ".rtf", ".odt",
                  ".xls", ".xlsx", ".csv", ".ppt", ".pptx"),
    "Videos": (".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm"),
    "Music": (".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac"),
    "Archives": (".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".iso"),
    "Code": (".py", ".js", ".ts", ".html", ".css", ".json", ".xml", ".yml",
             ".yaml", ".java", ".c", ".cpp", ".h", ".cs", ".go", ".rs",
             ".php", ".sql"),
    "Apps": (".exe", ".msi", ".bat", ".cmd", ".ps1", ".lnk"),
}


def tool_organize_folder(args):
    folder = args.get("path", "")
    if not os.path.isdir(folder):
        return err_result(f"Папка не найдена: {folder}")
    dry_run = bool(args.get("dry_run", True))
    ext_to_cat = {}
    for cat, exts in _ORGANIZE_CATEGORIES.items():
        for e in exts:
            ext_to_cat[e] = cat
    try:
        entries = list(os.scandir(folder))
    except OSError as exc:
        return err_result(str(exc))
    plan = {}
    for entry in entries:
        if not entry.is_file(follow_symlinks=False):
            continue
        ext = os.path.splitext(entry.name)[1].lower()
        plan.setdefault(ext_to_cat.get(ext, "Other"), []).append(entry.name)
    if not plan:
        return text_result("Файлов для сортировки нет "
                           "(папка пуста или содержит только подпапки).")
    if dry_run:
        lines = [f"DRY-RUN: план сортировки {folder}:"]
        for cat in sorted(plan):
            lines.append(f"  {cat}/ ← {len(plan[cat])} файл(ов)")
        lines.append("")
        for cat in sorted(plan):
            for name in plan[cat][:10]:
                lines.append(f"  {name} → {cat}/")
            if len(plan[cat]) > 10:
                lines.append(f"  ... и ещё {len(plan[cat]) - 10} в {cat}/")
        lines.append("Файлы не перемещены. "
                     "Для реальной сортировки вызовите с dry_run=false.")
        return text_result("\n".join(lines))
    moved = skipped = 0
    lines = [f"Сортировка {folder}:"]
    for cat in sorted(plan):
        target_dir = os.path.join(folder, cat)
        os.makedirs(target_dir, exist_ok=True)
        for name in plan[cat]:
            src = os.path.join(folder, name)
            dst = os.path.join(target_dir, name)
            if os.path.exists(dst):
                skipped += 1
                continue
            try:
                os.replace(src, dst)
                moved += 1
            except OSError:
                skipped += 1
        lines.append(f"  {cat}/ ← {len(plan[cat])} файл(ов)")
    lines.append(f"Итого: перемещено {moved}, "
                 f"пропущено (занято/уже существует): {skipped}")
    return text_result("\n".join(lines))


def tool_backup_hosts(args):
    require_windows()
    target = (args.get("path") or "").strip() or HOSTS_BACKUP
    try:
        shutil.copyfile(HOSTS, target)
    except OSError as exc:
        return err_result(str(exc))
    size = os.path.getsize(target)
    return text_result(
        f"Резервная копия hosts сохранена: {target} ({size} байт). "
        f"Восстановить: restore_hosts.")


def tool_restore_hosts(args):
    require_windows()
    source = (args.get("path") or "").strip() or HOSTS_BACKUP
    dry_run = bool(args.get("dry_run", True))
    if not os.path.isfile(source):
        return err_result(
            f"Резервная копия не найдена: {source} (сначала backup_hosts)")
    with open(source, encoding="utf-8", errors="replace") as fh:
        backup_text = fh.read()
    try:
        with open(HOSTS, encoding="utf-8", errors="replace") as fh:
            current = fh.read()
    except OSError as exc:
        return err_result(str(exc))
    if dry_run:
        same = ("совпадает с текущим" if backup_text == current
                else "ОТЛИЧАЕТСЯ от текущего")
        return text_result(
            f"DRY-RUN: восстановление hosts из {source}\n"
            f"Бэкап: {len(backup_text.splitlines())} строк(и), {same}\n"
            f"Файл не изменён. "
            f"Для реального восстановления вызовите с dry_run=false.")
    try:
        shutil.copyfile(source, HOSTS)
    except PermissionError:
        return err_result("Нужны права администратора для записи в hosts")
    except OSError as exc:
        return err_result(str(exc))
    run_hidden(["ipconfig", "/flushdns"])
    return text_result(f"hosts восстановлен из {source} (DNS-кеш сброшен)")


def tool_find_empty_folders(args):
    folder = args.get("path", "")
    if not os.path.isdir(folder):
        return err_result(f"Папка не найдена: {folder}")
    dry_run = bool(args.get("dry_run", True))
    limit = int(args.get("limit", 100))
    empty = []
    deadline = time.time() + 30
    # снизу вверх: сначала самые глубокие каталоги
    for root, dirs, files in os.walk(folder, topdown=False):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
        if time.time() > deadline:
            break
        if not dirs and not files:
            empty.append(root)
    empty.sort()
    if not empty:
        return text_result(f"Пустых папок не найдено: {folder}")
    shown = empty[:limit]
    header = (f"Найдено пустых папок: {len(empty)}"
              + (f" (показаны первые {limit})" if len(empty) > limit else ""))
    if dry_run:
        return text_result(
            header + ":\n" + "\n".join(shown) +
            "\n\nDRY-RUN: ничего не удалено. "
            "Для удаления вызовите с dry_run=false "
            "(удаляются только реально пустые папки, os.rmdir).")
    deleted, failed = 0, 0
    for path in empty:
        try:
            os.rmdir(path)  # удалит только действительно пустую папку
            deleted += 1
        except OSError:
            failed += 1
    result = f"Удалено пустых папок: {deleted}"
    if failed:
        result += f", пропущено (не пустые/нет доступа): {failed}"
    result += ("\nЗаметьте: родительские папки, ставшие пустыми после "
               "удаления, будут найдены при повторном запуске.")
    return text_result(result)


def tool_recent_files(args):
    folder = args.get("path", "")
    if not os.path.isdir(folder):
        return err_result(f"Папка не найдена: {folder}")
    days = float(args.get("days", 7))
    if days <= 0:
        return err_result("days должен быть больше 0")
    limit = int(args.get("limit", 50))
    cutoff = time.time() - days * 86400
    found = []
    deadline = time.time() + 30
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
        if time.time() > deadline:
            break
        for f in files:
            fp = os.path.join(root, f)
            try:
                st = os.stat(fp)
            except OSError:
                continue
            if st.st_mtime >= cutoff:
                found.append((st.st_mtime, st.st_size, fp))
    if not found:
        return text_result(
            f"Файлов, изменённых за последние {days:g} дн., не найдено: {folder}")
    found.sort(reverse=True)
    lines = [f"Изменены за последние {days:g} дн.: {len(found)} файлов"
             + (f" (показаны новейшие {limit})" if len(found) > limit else "")]
    for mtime, size, fp in found[:limit]:
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))
        lines.append(f"{stamp}  {_fmt_size(size):>10}  {fp}")
    return text_result("\n".join(lines))


def _fmt_size(n):
    if n < 1024:
        return f"{n} B"
    if n < 1024 ** 2:
        return f"{n / 1024:.1f} KB"
    if n < 1024 ** 3:
        return f"{n / 1024 ** 2:.1f} MB"
    return f"{n / 1024 ** 3:.2f} GB"


def tool_batch_rename(args):
    folder = args.get("path", "")
    if not os.path.isdir(folder):
        return err_result(f"Папка не найдена: {folder}")
    pattern = (args.get("pattern") or "*").lower()
    template = (args.get("template") or "").strip()
    if not template:
        return err_result(
            "Нужен template, например {name}_old{ext} или img_{n}{ext}")
    dry_run = bool(args.get("dry_run", True))
    import fnmatch
    plan = []
    n = 0
    for f in sorted(os.listdir(folder)):
        fp = os.path.join(folder, f)
        if not os.path.isfile(fp):
            continue
        if not fnmatch.fnmatch(f.lower(), pattern):
            continue
        stem, ext = os.path.splitext(f)
        n += 1
        new_name = (template.replace("{name}", stem)
                    .replace("{ext}", ext).replace("{n}", str(n)))
        if new_name and new_name != f:
            plan.append((fp, os.path.join(folder, new_name), f, new_name))
    if not plan:
        return text_result(
            f"Файлов по шаблону «{pattern}» не найдено или имена не меняются.")
    seen = set()
    final, skipped = [], []
    for src, dst, old, new in plan:
        if any(ch in new for ch in '<>:"/\\|?*'):
            skipped.append(f"{new}: недопустимые символы в имени")
        elif new.lower() in seen:
            skipped.append(f"{new}: дублирующееся целевое имя")
        elif os.path.exists(dst):
            skipped.append(f"{new}: файл уже существует")
        else:
            seen.add(new.lower())
            final.append((src, dst, old, new))
    shown = final[:50]
    lines = [f"Переименовать: {len(final)} из {len(plan)} "
             f"(шаблон «{pattern}», пропущено: {len(skipped)})"]
    lines += [f"{old} -> {new}" for _, _, old, new in shown]
    if len(final) > 50:
        lines.append(f"... и ещё {len(final) - 50}")
    for s in skipped[:10]:
        lines.append(f"ПРОПУСК: {s}")
    if dry_run:
        lines.append("\nDRY-RUN: ничего не переименовано. "
                     "Для реального переименования вызовите с dry_run=false.")
        return text_result("\n".join(lines))
    renamed, failed = 0, 0
    for src, dst, old, new in final:
        try:
            os.rename(src, dst)
            renamed += 1
        except OSError:
            failed += 1
    result = f"Переименовано: {renamed}"
    if failed:
        result += f", ошибок: {failed}"
    if skipped:
        result += f", пропущено: {len(skipped)}"
        result += "\n" + "\n".join(f"ПРОПУСК: {s}" for s in skipped[:10])
    return text_result(result)


def tool_empty_recycle_bin(args):
    require_windows()
    import ctypes

    class SHQUERYRBINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_ulong),
                    ("i64Size", ctypes.c_longlong),
                    ("i64NumItems", ctypes.c_longlong)]

    info = SHQUERYRBINFO()
    info.cbSize = ctypes.sizeof(info)
    shell32 = ctypes.windll.shell32
    hr = shell32.SHQueryRecycleBinW(None, ctypes.byref(info))
    if hr != 0:
        return err_result(
            f"SHQueryRecycleBin вернул ошибку 0x{hr & 0xFFFFFFFF:08X}")
    size_txt = _fmt_size(info.i64Size)
    if info.i64NumItems == 0:
        return text_result("Корзина пуста.")
    dry_run = bool(args.get("dry_run", True))
    if dry_run:
        return text_result(
            f"DRY-RUN: в корзине {info.i64NumItems} объектов, {size_txt}.\n"
            f"Ничего не удалено. Для очистки вызовите с dry_run=false.")
    # SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND
    hr = shell32.SHEmptyRecycleBinW(None, None, 0x0007)
    if hr != 0:
        return err_result(
            f"SHEmptyRecycleBin вернул ошибку 0x{hr & 0xFFFFFFFF:08X}")
    return text_result(
        f"Корзина очищена: удалено {info.i64NumItems} объектов, "
        f"освобождено {size_txt}.")


# --------------------------------------------------------------------------- #
#  tools schema
# --------------------------------------------------------------------------- #
TOOLS = [
    {"name": "get_disk_health", "description": "Show SMART-style health status of physical drives: name, media type (SSD/HDD), bus, health and operational status, capacity (Get-PhysicalDisk). Use when the user suspects disk problems or asks about drive health. Do NOT use for free space (use get_disk_usage) or per-folder sizes (use get_folder_size). Returns: a table, one row per physical disk; a clear error when the disk query fails (some VMs hide physical disk data).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_wifi_passwords", "description": "Recover saved Wi-Fi network passwords from Windows profiles (netsh wlan show profile ... key=clear). Use when the user forgot their Wi-Fi password. Do NOT use for networks this PC never connected to - Windows only stores profiles of known networks. Sensitive: show results only to the machine owner. With export_path the profiles are written to that file (SSID;Auth;Password lines, UTF-8) and passwords are NOT printed in the response - use this to back up or migrate credentials. Returns: every saved SSID with its auth type and stored password (a dash when none is stored), or with export_path a confirmation with the profile count and file path; a 'no saved profiles' message; a clear error when there is no Wi-Fi adapter or the file is not writable.",
     "inputSchema": {"type": "object", "properties": {
         "export_path": {"type": "string", "description": "optional file to export profiles to (SSID;Auth;Password per line, UTF-8); when set, passwords are not printed in the response"}}}},
    {"name": "find_large_files", "description": "Find the biggest files in a folder tree: walks recursively (skipping junk folders, 30s deadline) and returns the top files at or above min_size_mb, largest first. Use to hunt what is eating disk space. Do NOT use for per-folder totals (use get_folder_size) or identical content (use find_duplicates). Returns: size plus absolute path per line (top 'limit', default 20); a not-found message when nothing exceeds min_size_mb; an error when the path is not a folder.",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "folder to scan, e.g. C:/Users/ivan"},
         "min_size_mb": {"type": "number", "description": "only files at least this big (default 100 MB)"},
         "limit": {"type": "number", "description": "max files to return (default 20)"}},
         "required": ["path"]}},
    {"name": "get_folder_size", "description": "Show the total size of every subfolder inside a folder, sorted descending (up to 30 rows, 60s deadline). Use to find which directory consumes disk space, then drill into the biggest one and call again on that subfolder. Do NOT use for individual big files (use find_large_files) or drive-level space (use get_disk_usage). Returns: size plus folder name per line with a grand total of the shown rows; an error when the path is not a folder or access is denied.",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "parent folder to measure, e.g. C:/Users/ivan"}},
         "required": ["path"]}},
    {"name": "read_hosts", "description": "Read the Windows hosts file (C:/Windows/System32/drivers/etc/hosts). Use to inspect DNS overrides or blocked domains. Do NOT use to modify entries (use add_hosts / remove_hosts) - this tool is strictly read-only. Returns: the raw file content including comments; a clear error when the file cannot be read.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "add_hosts", "description": "Append an ip-to-hostname mapping to the Windows hosts file and flush the DNS cache. Use to block a domain (e.g. 0.0.0.0 example.com) or create a local alias. Do NOT use for bulk edits or to remove entries (use remove_hosts) - this only appends a single line per call. Requires administrator rights. Returns: a confirmation line; a clear error when admin rights are missing. To undo an entry use remove_hosts (dry_run previews first).",
     "inputSchema": {"type": "object", "properties": {
         "ip": {"type": "string", "description": "IP address, e.g. 0.0.0.0 to block"}, "hostname": {"type": "string", "description": "domain to map, e.g. ads.example.com"}},
         "required": ["ip", "hostname"]}},
    {"name": "remove_hosts", "description": "Remove entries for a hostname from the Windows hosts file (C:/Windows/System32/drivers/etc/hosts): every active (non-comment) line containing that name is deleted and the DNS cache is flushed. Mutating counterpart of add_hosts. dry_run=true (default) only PREVIEWS the lines that would be deleted without touching the file; call with dry_run=false to actually remove them. Use to unblock a domain or drop a stale alias; to inspect current entries use read_hosts first. Output: the list of removed (or would-be-removed) lines; a clear not-found message when the hostname is absent; a clear error when administrator rights are missing.",
     "inputSchema": {"type": "object", "properties": {
         "hostname": {"type": "string", "description": "exact hostname to remove, e.g. ads.example.com"},
         "dry_run": {"type": "boolean", "description": "true (default) = only show which lines would be deleted, without changing the file"}},
         "required": ["hostname"]}},
    {"name": "clean_temp", "description": "Clean Windows temp folders (user Temp, C:/Windows/Temp, INetCache). dry_run=true (default) only reports how much space can be freed without deleting anything; call dry_run=false to actually clean. Use when the user asks to free disk space safely. Do NOT use for arbitrary folders - only the three known-safe temp locations are touched. Locked files are skipped, never force-deleted. Returns: for dry-run - the reclaimable MB plus object and skipped counts (with a note when the sizing was partial); for real cleaning - processed and skipped object counts.",
     "inputSchema": {"type": "object", "properties": {
         "dry_run": {"type": "boolean", "description": "true (default) = only report how much space could be freed, without deleting anything"}}}},
    {"name": "find_duplicates", "description": "Find duplicate files in a folder recursively by comparing CONTENT: files above min_size_kb are grouped by size, then hashed with SHA-256. Unlike find_files (search by name), this detects identical content regardless of file names. Returns numbered groups with size and one path per line; a not-found message when there are no duplicates; an error when the path is not a folder.",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "folder to scan, e.g. C:/Users/ivan/Downloads"},
         "min_size_kb": {"type": "number", "description": "ignore files smaller than this (default 100 KB)"},
         "limit": {"type": "number", "description": "max duplicate groups to return (default 20)"}}, "required": ["path"]}},
    {"name": "hash_file", "description": "Compute MD5, SHA-1, SHA-256 or SHA-512 hash of a local file (default sha256). Use to verify file integrity or compare against a published checksum. Do NOT use for whole folders - hash one file at a time; to compare many files by content use find_duplicates. Returns: 'algorithm(filename) = hex' on one line; a clear error when the file does not exist or the algorithm name is invalid.",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "absolute file path"},
         "algorithm": {"type": "string", "enum": ["md5", "sha1", "sha256", "sha512"], "description": "hash algorithm, default sha256"}},
         "required": ["path"]}},
    {"name": "get_disk_usage", "description": "Show total, free and used space with a usage bar for every drive letter (C:, D:, ...). Use when the user asks about disk space or which disk is full. Do NOT use for drive health (use get_disk_health) or to find what consumes the space (use get_folder_size, then find_large_files). Returns: a table with one row per present drive - total GB, free GB, a 10-char usage bar and percent; empty drives and card readers are skipped.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_network_info", "description": "Show network adapters with IPv4/IPv6 addresses, subnet masks, gateways and DNS servers (ipconfig). Use for local network configuration questions and to get adapter names for set_dns. Do NOT use for public IP, ping, port checks or DNS benchmarking - that is the net-admin-mcp server. Returns: the ipconfig sections per adapter, truncated at 6000 chars.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "scan_wifi", "description": "Scan nearby Wi-Fi networks and report SSID, signal strength, channel, band and authentication per BSSID (netsh wlan show networks mode=bssid). Use for wireless environment audits and channel planning; for adapter configuration use get_network_info instead. Requires a Wi-Fi adapter - returns a clear error on desktops without one. Output mirrors the netsh layout, one block per network.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "wake_on_lan", "description": "Send a Wake-on-LAN magic packet to a MAC address to power on a sleeping or powered-off PC on the local network. Use when the user wants to wake a machine remotely; the target must have WoL enabled in BIOS/NIC settings. Do NOT use to wake machines over the internet or without knowing their MAC - the packet is a LAN broadcast. Accepts MAC with colons, dashes or dots; optional broadcast address and port (default 9). Returns: a confirmation with the normalized MAC and target; a clear error when the MAC format is invalid.",
     "inputSchema": {"type": "object", "properties": {
         "mac": {"type": "string", "description": "target MAC, e.g. aa:bb:cc:dd:ee:ff"}, "broadcast": {"type": "string", "description": "broadcast address (default 255.255.255.255)"}, "port": {"type": "number", "description": "UDP port (default 9)"}},
         "required": ["mac"]}},
    {"name": "find_files", "description": "Search files recursively by NAME using a wildcard pattern (e.g. *.log, report*.docx) inside a folder. Unlike find_duplicates (which groups identical file CONTENT), this finds files by name. Skips system junk folders (node_modules, .git, Windows), capped by limit and a 30s deadline. Returns a header with the count plus one absolute path per line; returns a not-found message when nothing matches or an error when the path is not a folder.",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "folder to search in"}, "pattern": {"type": "string", "description": "wildcard like *.log or report*.docx (default *)"}, "limit": {"type": "number", "description": "max files to return (default 50)"}},
         "required": ["path"]}},
    {"name": "set_dns", "description": "Set primary (and optional secondary) DNS server on a network adapter by its name from get_network_info, then flush the DNS cache. Use when the user wants to switch to another resolver, e.g. 1.1.1.1 / 1.0.0.1. Do NOT use to inspect current DNS (use get_network_info) or to measure resolver speed (that is test_dns in the net-admin-mcp server). Requires administrator rights. Returns: a confirmation with the adapter and new servers; a clear error when rights are missing or the adapter name is wrong.",
     "inputSchema": {"type": "object", "properties": {
         "adapter": {"type": "string", "description": "adapter name from get_network_info, e.g. Ethernet"}, "primary": {"type": "string", "description": "primary DNS IP, e.g. 1.1.1.1"}, "secondary": {"type": "string", "description": "optional secondary DNS IP, e.g. 1.0.0.1"}},
         "required": ["adapter", "primary"]}},
    {"name": "flush_dns", "description": "Flush the Windows DNS resolver cache (ipconfig /flushdns). Use when sites resolve incorrectly or after manual DNS changes - note that add_hosts, remove_hosts and set_dns already flush automatically. Do NOT use to change DNS settings (use set_dns) or to measure resolver latency (that is test_dns in the net-admin-mcp server). Returns: a confirmation plus the ipconfig output.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "compare_folders", "description": "Compare two directory trees recursively and report what is missing on each side and which files differ. Files are compared by size; with hash=true same-sized files are additionally SHA-256-verified (slower but exact). Junk folders (.git, node_modules, Windows) are skipped; 60s deadline. Use before syncing folders or after a copy to verify completeness. Do NOT use to find duplicates inside ONE folder (use find_duplicates) or to sync anything - this tool only reports, it never modifies files. Returns: counts plus up to 'limit' (default 50) paths per section: only-in-A, only-in-B, differing; an error when either path is not a folder.",
     "inputSchema": {"type": "object", "properties": {
         "path_a": {"type": "string", "description": "first folder, e.g. D:/Photos"},
         "path_b": {"type": "string", "description": "second folder, e.g. E:/Backup/Photos"},
         "hash": {"type": "boolean", "description": "also SHA-256-verify same-sized files (default false)"},
         "limit": {"type": "number", "description": "max paths per section (default 50)"}},
         "required": ["path_a", "path_b"]}},
    {"name": "organize_folder", "description": "Sort the files sitting directly inside a folder into categorized subfolders (Images, Documents, Videos, Music, Archives, Code, Apps, Other) by extension. dry_run=true (default) only shows the plan - nothing is moved; call with dry_run=false to actually move. Existing files are never overwritten - conflicts are skipped and reported. Use to clean up a messy Downloads or Desktop folder. Do NOT use for recursive organization (subfolders are left untouched) and note there is no automatic undo - files are moved back manually if needed. Returns: for dry-run - per-category counts plus up to 10 example names each; for the real run - moved and skipped counts per category; an error when the path is not a folder.",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "folder to organize, e.g. C:/Users/ivan/Downloads"},
         "dry_run": {"type": "boolean", "description": "true (default) = only show the plan without moving anything"}},
         "required": ["path"]}},
    {"name": "backup_hosts", "description": "Save a backup copy of the Windows hosts file. Default target is hosts_backup.txt next to the server script; 'path' overrides it (an existing file at the target is overwritten). Use before experimenting with add_hosts / remove_hosts so you can roll back. Do NOT use for scheduled or versioned backups - this is a one-shot manual copy. Returns: the backup path and byte size; an error when the hosts file cannot be read or the target is not writable. Restore with restore_hosts (dry_run previews first).",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "target backup file (default hosts_backup.txt next to the server script)"}}}},
    {"name": "restore_hosts", "description": "Restore the Windows hosts file from a backup created by backup_hosts (or any file given in 'path'), then flush the DNS cache. dry_run=true (default) only reports what would happen - including whether the backup differs from the current hosts file - without changing anything; call with dry_run=false to actually restore. Use to roll back hosts edits. Do NOT use to inspect line-level differences (use read_hosts and compare manually). Requires administrator rights for the real restore. Returns: for dry-run - the preview report; for the real restore - a confirmation with the source path; a clear error when the backup is missing or admin rights are absent.",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "backup file to restore from (default hosts_backup.txt next to the server script)"},
         "dry_run": {"type": "boolean", "description": "true (default) = only preview, do not change the file"}}}},
    {"name": "find_empty_folders", "description": "Locate empty directories inside a folder tree: walks bottom-up (deepest first), skipping junk folders (.git, node_modules, Windows), with a 30s deadline. dry_run=true (default) only LISTS what was found; call with dry_run=false to delete the empty folders - deletion uses os.rmdir, which physically cannot remove a non-empty directory, so it is safe by construction. Use before/after cleanups to spot leftover skeleton directories. Do NOT use for finding empty FILES (0 bytes) - use find_files and sort by size; note that folders containing only empty subfolders are reported after the inner ones are removed, so run again to catch parents that just became empty. Returns: the count plus up to 'limit' (default 100) absolute paths, then for the real run the deleted/skipped counts; a not-found message when there are no empty folders; an error when the path is not a folder.",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "folder to scan, e.g. D:/Projects"},
         "dry_run": {"type": "boolean", "description": "true (default) = only list empty folders without deleting anything"},
         "limit": {"type": "number", "description": "max folders to list (default 100)"}},
         "required": ["path"]}},
    {"name": "recent_files", "description": "List files modified within the last N days (default 7) inside a folder tree, newest first, with modification timestamp and size per line. Skips junk folders (.git, node_modules, Windows), 30s deadline. Use to recall what changed recently in a project, find a file you just edited or audit unexpected modifications. Do NOT use for files created long ago (use find_files by name pattern) or for content comparison (use compare_folders). Returns: a header with the total count plus up to 'limit' (default 50) lines 'YYYY-MM-DD HH:MM  size  path'; a not-found message when nothing changed within the window; an error when the path is not a folder.",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "folder to scan, e.g. C:/Users/ivan/Documents"},
         "days": {"type": "number", "description": "look back this many days (default 7)"},
         "limit": {"type": "number", "description": "max files to return (default 50)"}},
         "required": ["path"]}},
    {"name": "batch_rename", "description": "Rename files sitting directly inside a folder (not recursive) by applying a template: placeholders {name} = original stem, {ext} = original extension with dot, {n} = 1-based counter in alphabetical order. 'pattern' filters which files match (wildcard like *.jpg, default *). dry_run=true (default) only shows the rename plan; call with dry_run=false to actually rename. Existing files are never overwritten - collisions, duplicate target names and invalid characters are skipped and reported. Use to normalize photo/export/report names in bulk. Do NOT use for moving files into category folders (use organize_folder) or for recursive renames. Returns: planned 'old -> new' lines (up to 50) with skip reasons, then for the real run the renamed/failed/skipped counts; an error when the path is not a folder or template is missing.",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "folder with the files, e.g. D:/Photos/2026"},
         "pattern": {"type": "string", "description": "wildcard filter, e.g. *.jpg (default *)"},
         "template": {"type": "string", "description": "new name template with {name}, {ext}, {n} placeholders, e.g. vacation_{n}{ext}"},
         "dry_run": {"type": "boolean", "description": "true (default) = only show the plan without renaming"}},
         "required": ["path", "template"]}},
    {"name": "empty_recycle_bin", "description": "Report what the Windows Recycle Bin holds (total size and item count across all drives, via SHQueryRecycleBin) and optionally empty it. dry_run=true (default) only reports; call with dry_run=false to empty the bin silently (SHEmptyRecycleBin with no confirmation UI). Use when the user wants to reclaim disk space held by deleted files. Do NOT use to delete specific files - the bin is all-or-nothing, and once emptied the contents are gone for good. Returns: for dry-run - the object count and total size with a dry-run note; for the real run - the emptied counts; 'Корзина пуста' when there is nothing to do. Windows only.",
     "inputSchema": {"type": "object", "properties": {
         "dry_run": {"type": "boolean", "description": "true (default) = only report bin size and count without emptying"}}}},
]

# MCP annotations: помогают клиенту понять безопасность инструментов
_ANNOTATIONS = {
    "get_disk_health": {"readOnlyHint": True, "destructiveHint": False},
    "get_wifi_passwords": {"readOnlyHint": False, "destructiveHint": False},
    "find_large_files": {"readOnlyHint": True, "destructiveHint": False},
    "get_folder_size": {"readOnlyHint": True, "destructiveHint": False},
    "read_hosts": {"readOnlyHint": True, "destructiveHint": False},
    "add_hosts": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False},
    "remove_hosts": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True},
    "clean_temp": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False},
    "find_duplicates": {"readOnlyHint": True, "destructiveHint": False},
    "hash_file": {"readOnlyHint": True, "destructiveHint": False},
    "get_disk_usage": {"readOnlyHint": True, "destructiveHint": False},
    "get_network_info": {"readOnlyHint": True, "destructiveHint": False},
    "scan_wifi": {"readOnlyHint": True, "destructiveHint": False},
    "wake_on_lan": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    "find_files": {"readOnlyHint": True, "destructiveHint": False},
    "set_dns": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    "flush_dns": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    "compare_folders": {"readOnlyHint": True, "destructiveHint": False},
    "organize_folder": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False},
    "backup_hosts": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True},
    "restore_hosts": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True},
    "find_empty_folders": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True},
    "recent_files": {"readOnlyHint": True, "destructiveHint": False},
    "batch_rename": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False},
    "empty_recycle_bin": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True},
}

for _tool in TOOLS:
    _tool["annotations"] = _ANNOTATIONS.get(
        _tool["name"], {"readOnlyHint": True, "destructiveHint": False})

HANDLERS = {
    "get_disk_health": tool_get_disk_health,
    "get_wifi_passwords": tool_get_wifi_passwords,
    "find_large_files": tool_find_large_files,
    "get_folder_size": tool_get_folder_size,
    "read_hosts": tool_read_hosts,
    "add_hosts": tool_add_hosts,
    "remove_hosts": tool_remove_hosts,
    "clean_temp": tool_clean_temp,
    "find_duplicates": tool_find_duplicates,
    "hash_file": tool_hash_file,
    "get_disk_usage": tool_get_disk_usage,
    "get_network_info": tool_get_network_info,
    "scan_wifi": tool_scan_wifi,
    "wake_on_lan": tool_wake_on_lan,
    "find_files": tool_find_files,
    "set_dns": tool_set_dns,
    "flush_dns": tool_flush_dns,
    "compare_folders": tool_compare_folders,
    "organize_folder": tool_organize_folder,
    "backup_hosts": tool_backup_hosts,
    "restore_hosts": tool_restore_hosts,
    "find_empty_folders": tool_find_empty_folders,
    "recent_files": tool_recent_files,
    "batch_rename": tool_batch_rename,
    "empty_recycle_bin": tool_empty_recycle_bin,
}


# --------------------------------------------------------------------------- #
#  JSON-RPC over stdio
# --------------------------------------------------------------------------- #
def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(msg):
    method = msg.get("method", "")
    mid = msg.get("id")

    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}}})
    elif method == "notifications/initialized":
        pass
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        params = msg.get("params", {})
        name = params.get("name", "")
        args = params.get("arguments", {}) or {}
        handler = HANDLERS.get(name)
        if not handler:
            send({"jsonrpc": "2.0", "id": mid,
                  "result": err_result("Неизвестный инструмент: " + name)})
            return
        try:
            send({"jsonrpc": "2.0", "id": mid, "result": handler(args)})
        except Exception as exc:
            send({"jsonrpc": "2.0", "id": mid, "result": err_result(str(exc)[:500])})
    else:
        if mid is not None:
            send({"jsonrpc": "2.0", "id": mid,
                  "error": {"code": -32601, "message": "Method not found: " + method}})


def main():
    # Запущен вручную, а не MCP-клиентом — объясняем и выходим
    if sys.stdin.isatty():
        print(f"{SERVER_NAME} {SERVER_VERSION}")
        print("Это MCP-сервер: он работает через AI-клиент (Claude Desktop, Cursor и др.),")
        print("а не сам по себе. Добавьте его в конфиг клиента — пример в README.md:")
        print()
        print('  "mcpServers": {')
        print('    "win-toolkit": {')
        print('      "command": "python",')
        print(f'      "args": ["{os.path.abspath(__file__)}"]')
        print("    }")
        print("  }")
        print()
        input("Нажмите Enter для выхода...")
        return
    # stdin/stdout в бинарно-безопасном UTF-8 режиме
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.write(f"{SERVER_NAME} {SERVER_VERSION} running (stdio)\n")
    sys.stderr.flush()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        try:
            handle(msg)
        except Exception as exc:
            sys.stderr.write(f"handle error: {exc}\n")
            sys.stderr.flush()


if __name__ == "__main__":
    main()
