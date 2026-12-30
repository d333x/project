"""Bounded local scan of user-owned scripts and executable files."""
import heapq
import os
import re
import sys
from collections import deque
from pathlib import Path

from evidence import SCRIPT, SIGNAL, clock_text, local_name, record, regular, safe_location

GAME = re.compile(rb"(?<![a-z0-9])(?:cs2(?:\.exe)?|counter[-_ ]?strike[ _-]?2|libclient\.so|csgo)(?![a-z0-9])", re.I)
FEATURE = re.compile(rb"aimbot|triggerbot|wallhack|silent[_ -]?aim|radar[_ -]?hack|aim[_ -]?assist|auto[_ -]?aim", re.I)
EXTRA = {".so", ".dll", ".exe", ".appimage", ".elf", ".bin", ".pyc", ".jar", ".cpp", ".rs", ".c"}
ARCHIVES = {".rar", ".7z", ".zip", ".tar", ".gz", ".xz", ".zst"}
# Restrict the search to program locations. Never traverse browser, key, or document stores.
EXCLUDE = {".ssh", ".gnupg", ".mozilla", ".pki", ".git", ".password-store", ".aws", ".kube",
           ".docker", ".wallet", ".thunderbird", "google-chrome", "chrome", "chromium", "firefox",
           "bravesoftware", "opera", "vivaldi", "microsoft-edge", "tor-browser", "keyrings",
           "discord", "telegramdesktop", "signal", "slack", "code", "steam", ".steam", ".var",
           "node_modules", ".venv", "venv", "site-packages", "__pycache__", "trash", "gost_checker"}
MAX_SCAN = 512 * 1024 * 1024
MAX_HEAD = 512 * 1024


def checker_source(name, head, size):
    """Avoid reporting our own extracted rule definitions as a match."""
    if size != len(head) or name not in ("engine.py", "disk_scan.py", "evidence.py"):
        return False
    module = sys.modules.get(name[:-3])
    try:
        return module.__loader__.get_data(module.__file__) == head
    except (AttributeError, OSError):
        return False


def roots(home, system_root, extra):
    for index, path in enumerate(extra, 1):
        yield path, f"Каталог {index}", 6
    for name in ("Downloads", "Загрузки", "Desktop", "Рабочий стол", "Scripts", "scripts",
                 "bin", ".local/bin", ".config/autostart", ".local/share/applications",
                 ".config/systemd/user", ".config", ".local/share", ".cache"):
        folder = home / name
        if safe_location(home, folder):
            yield folder, "~/" + name, 5 if name not in (".config", ".local/share", ".cache") else 3
    for name in ("tmp", "var/tmp", "dev/shm"):
        yield system_root / name, "/" + name, 3
    yield home, "~", 3


def disk_files(home, uid, system_root, extra, names, section, local, publish):
    stats = section.stats
    stats.update(directories=0, files=0, scripts=0, inspected=0, bytes=0, truncated=0,
                 signals=0, inaccessible=0, hidden=0, linked_names=0)
    latest, visited = [], set()
    for root, label, depth in roots(home, system_root, extra):
        publish("Поиск файлов · " + label)
        pending = deque([(root, depth, label.startswith("~/.") or root.name.startswith("."))])
        quota = 15000
        while pending:
            folder, left, hidden = pending.popleft()
            try:
                meta = folder.lstat()
                if folder.is_symlink() or not folder.is_dir():
                    continue
                if folder != root and meta.st_uid != uid:
                    continue
                identity = (meta.st_dev, meta.st_ino)
                if identity in visited:
                    continue
                visited.add(identity)
                stats["directories"] += 1
                with os.scandir(folder) as entries:
                    for entry in entries:
                        quota -= 1
                        if quota < 0:
                            section.gap(f"{label} · достигнут предел в 15 000 записей.")
                            pending.clear()
                            break
                        name = entry.name
                        try:
                            if entry.is_symlink() or name.lower() in EXCLUDE:
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                if left and (folder != home or (name.startswith(".") and name != ".local")):
                                    pending.append((Path(entry.path), left - 1, hidden or name.startswith(".")))
                                continue
                            if not entry.is_file(follow_symlinks=False):
                                continue
                            st = entry.stat(follow_symlinks=False)
                            if st.st_uid != uid:
                                continue
                            stats["files"] += 1
                            path = Path(entry.path)
                            ext = path.suffix.lower()
                            marker = SIGNAL.search(name)
                            script = ext in SCRIPT
                            is_hidden = hidden or name.startswith(".")
                            if is_hidden:
                                stats["hidden"] += 1
                            if not (script or ext in EXTRA or ext in (".desktop", ".service")
                                    or ".so." in name or (not ext and st.st_mode & 0o111)
                                    or (marker and ext in ARCHIVES)):
                                continue
                            relative = "/".join(local_name(part) for part in path.relative_to(root).parts)
                            label_name = f"{label}/{relative}" + (" · скрытый" if is_hidden else "")
                            if script:
                                recent_script(latest, stats, st, label_name)
                            seen = name in names
                            stats["linked_names"] += int(seen)
                            content_signal = False
                            if ext not in ARCHIVES and st.st_size:
                                amount = min(MAX_HEAD, MAX_SCAN - stats["bytes"])
                                if amount <= 0:
                                    section.gap("Достигнут предел чтения содержимого в 512 МиБ. Проверка имён продолжается.")
                                else:
                                    with regular(path, uid) as stream:
                                        head = stream.read(amount)
                                    stats["inspected"] += 1
                                    stats["bytes"] += len(head)
                                    stats["truncated"] += int(st.st_size > len(head))
                                    if not script and head.startswith(b"#!"):
                                        recent_script(latest, stats, st, label_name)
                                    content_signal = bool(GAME.search(head) and FEATURE.search(head)
                                                          and not checker_source(name, head, st.st_size))
                                    if stats["inspected"] % 64 == 0:
                                        publish(f"Проверено содержимое файлов — {stats['inspected']}")
                            if not (marker or content_signal):
                                continue
                            reason = "в содержимом есть упоминания CS2 и функций автоматизации" if content_signal else (
                                f"совпадение в имени «{marker[1].lower()}»")
                            if seen:
                                reason += " · такое же имя в истории команд"
                            record(section, local, reason + ". Уточните назначение файла.", label_name)
                        except OSError:
                            stats["inaccessible"] += 1
            except FileNotFoundError:
                if label.startswith("Каталог "):
                    section.gap(f"{label} не найден.")
            except OSError:
                stats["inaccessible"] += 1
    local["modified"] = [s for _, s in sorted(latest, reverse=True)]
    section.summary = (f"Проверено имён — {stats['files']} · скрытых файлов — {stats['hidden']} · скриптов — "
                       f"{stats['scripts']} · прочитано файлов — {stats['inspected']}")
    section.note(f"Прочитано байт — {stats['bytes']}, до 512 КиБ на файл. "
                 f"Частично прочитано — {stats['truncated']}. Архивы проверяются по имени.")
    if not stats["directories"]:
        section.gap("Не найдено доступных каталогов пользователя.")
    if stats["inaccessible"]:
        section.gap(f"Не удалось прочитать объекты — {stats['inaccessible']}.")


def recent_script(latest, stats, st, label_name):
    stats["scripts"] += 1
    item = (st.st_mtime_ns, f"{clock_text(st.st_mtime)} · {label_name}")
    if len(latest) < 15:
        heapq.heappush(latest, item)
    else:
        heapq.heappushpop(latest, item)
