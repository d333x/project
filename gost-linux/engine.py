#!/usr/bin/env python3
"""gost.gg linux checker x D3X • локальный помощник проверки CS2 для Linux. Python 3.9+."""
import hashlib
import json
import os
import re
import secrets
import stat
import time
from datetime import datetime, timezone
from pathlib import Path
from disk_scan import disk_files
from history_scan import history
from packages import installed

VERSION = "1.1.0"
MB = 1024 * 1024
MAX_MODULES = 4096
MAX_HASH_BYTES = 8 * 1024 * MB
MAX_REPORT = 2 * MB
CHECKS = [
    ("Процессы и отладка", "Имена процессов и исполняемых файлов пользователя, признак отладки CS2 в /proc."),
    ("Параметры запуска", "Флаги CS2, LD_PRELOAD, LD_AUDIT и явно заданные слои Vulkan."),
    ("Загруженные модули", "Имена исполняемых файлов из карты памяти CS2, временные и удалённые модули."),
    ("Файлы игры", "Имена файлов в каталогах bin и addons. Поиск CS2 в библиотеках Steam."),
    ("Сверка файлов", "SHA-256 основных файлов и библиотек .so в bin, csgo/bin и csgo/addons. Без эталона сравнения нет."),
    ("Конфигурации CS2", "Файлы CFG и VCFG игры и профилей Steam. Поиск команд автоматизации в биндах и алиасах."),
    ("История команд", "Сохранённые команды Bash, Zsh, Fish и Python. Поиск вызовов скриптов, без сохранения аргументов."),
    ("Скрипты и скрытые файлы", "Файлы пользователя в загрузках, на рабочем столе, в папках скриптов, скрытых и временных каталогах. До 512 КиБ содержимого программы или скрипта."),
    ("Установленные пакеты", "Имена установленных пакетов pacman, dpkg или RPM, а также Flatpak, Python и pipx."),
]
MODES = {"full": "Полная", "quick": "Быстрая", "offline": "Без CS2"}
STAGES = {"full": list(range(9)), "quick": [0, 1, 2], "offline": [6, 7, 8]}
LOCAL_LABELS = {"matches": "Файлы и команды для разбора",
                "recent": "Последние команды по источникам · выполнение не подтверждено",
                "modified": "Недавно изменённые скрипты"}
KEY_FILES = (
    "bin/linuxsteamrt64/cs2", "bin/linuxsteamrt64/libengine2.so",
    "csgo/bin/linuxsteamrt64/libclient.so", "csgo/bin/linuxsteamrt64/libserver.so",
)
CAUTION = ("Совпадение требует ручной проверки. Отсутствие совпадений не исключает читы. "
           "Локальный отчёт можно изменить.")
# Only explicit tokens, never a generic match for 'aim', 'hack', 'esp', etc.
MARKERS = re.compile(
    r"(?:^|[^a-z0-9])(?:lib)?(osiris(?:andextra)?|aimtux|gamesneeze|fuzion|"
    r"cs2[-_]?cheat|cs2[-_]?esp|cs2[-_]?aimbot|aimbot|wallhack|triggerbot|"
    r"radarhack|silentaim|skeet|neverlose|fatality|midnight[-_]?cs2)(?:$|[^a-z0-9])", re.I)
NORMAL = {
    "gameoverlayrenderer.so": "Steam Overlay", "libmangohud.so": "MangoHud",
    "libmangohud_dlsym.so": "MangoHud", "libgamemodeauto.so": "GameMode",
    "libgamemode.so": "GameMode", "libvkbasalt.so": "vkBasalt",
    "libobs_vkcapture.so": "OBS", "libobs_glcapture.so": "OBS",
    "libvk_layer_steam_overlay.so": "Steam Overlay", "libvk_layer_mesa_overlay.so": "Mesa",
}
LABELS = {"review": "Разобрать", "gap": "Пропуск", "info": "Справка"}


def read_file(path, limit=MB):
    # Avoid blocking on pipes and devices disguised as ordinary files.
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError("not a regular file")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise OSError("file too large")
        return data.decode("utf-8", "replace")


def file_digest(path, remaining):
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, flags), "rb") as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= min(remaining, 512 * MB):
            raise OSError("unexpected game file")
        total = 0
        while total <= st.st_size:
            data = stream.read(MB)
            if not data:
                break
            total += len(data)
            digest.update(data)
        if total != st.st_size or os.fstat(stream.fileno()).st_mtime_ns != st.st_mtime_ns:
            raise OSError("file changed")
    return digest.hexdigest(), total


def distro(paths=("/etc/os-release", "/usr/lib/os-release")):
    for path in paths:
        try:
            fields = {}
            for line in read_file(Path(path).resolve(), 65536).splitlines():
                key, _, val = line.partition("=")
                fields[key] = val.strip("\"' ")
            name = {"arch": "Arch Linux", "cachyos": "CachyOS"}.get(
                fields.get("ID"), fields.get("NAME", "Linux"))
            return re.sub(r"[^\w .()+/-]", "", name)[:32] or "Linux"
        except (OSError, RuntimeError):
            pass
    return "Linux"


def options(data):
    """No client-supplied paths. Accept only a code, a mode and a fixed set of digests."""
    if not isinstance(data, dict):
        raise ValueError("Неверный формат запроса.")
    mode, code, ref = data.get("mode"), data.get("code", ""), data.get("reference")
    if not isinstance(mode, str) or mode not in MODES:
        raise ValueError("Выберите режим проверки.")
    if mode == "offline" and data.get("extended") is not True:
        raise ValueError("Не подтверждён доступ к истории и скриптам.")
    if not isinstance(code, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{0,24}", code):
        raise ValueError("Код — до 24 латинских букв, цифр, дефисов или подчёркиваний.")
    if ref is not None:
        if (mode != "full" or not isinstance(ref, dict) or ref.get("format") not in ("gost.gg/1", "ghost.gg/1")
                or ref.get("mode") != "full" or ref.get("demo") is not False
                or not isinstance(ref.get("build"), str) or not re.fullmatch(r"[0-9]{1,15}", ref["build"])
                or not isinstance(ref.get("hashes"), dict)
                or any(not isinstance(ref["hashes"].get(k), str)
                       or not re.fullmatch("[a-f0-9]{64}", ref["hashes"][k]) for k in KEY_FILES)):
            raise ValueError("Нужен полный JSON-отчёт gost.gg с номером сборки и четырьмя SHA-256.")
        # A v1 reference carries just the four known files. Never accept paths from the client.
        modules = ref.get("modules")
        if modules is not None and (
                ref.get("inventory_complete") is not True or not isinstance(modules, dict)
                or len(modules) > MAX_MODULES
                or any(not isinstance(s, str) or not re.fullmatch("[a-f0-9]{64}", s)
                       for pair in modules.items() for s in pair)):
            raise ValueError("Эталон содержит неполный или некорректный список библиотек.")
        ref = {"build": ref["build"], "hashes": {k: ref["hashes"][k] for k in KEY_FILES},
               "modules": modules}
    return mode, code, ref


class Section:
    def __init__(self, number):
        self.title = CHECKS[number][0]
        self.summary = ""
        self.items = []
        self.stats = {}
        self.elapsed_ms = 0
        self.status = "pending"

    def add(self, level, detail):
        item = {"level": level, "text": detail}
        if item not in self.items:
            self.items.append(item)

    def note(self, detail):
        self.add("info", detail)

    def gap(self, detail):
        self.add("gap", detail)

    def review(self, detail):
        self.add("review", detail)

    def match(self, filename, origin):
        match = MARKERS.search(filename)
        if match:
            # Do not expose a path, user name or unrelated parts of the file name.
            label = match[1].lower()
            if origin == "Запущенный процесс" and label in ("osiris", "skeet", "fatality", "fuzion"):
                self.note(f"Имя «{label}» неоднозначно. Связь с CS2 не установлена.")
            else:
                self.review(f"{origin} · совпадение в имени «{label}». Уточните назначение.")
        return bool(match)


def live_processes(proc, uid, section):
    games, visible, denied = [], 0, 0
    with os.scandir(proc) as entries:
        for entry in entries:
            if not entry.name.isdigit():
                continue
            folder = Path(entry.path)
            try:
                if entry.stat(follow_symlinks=False).st_uid != uid:
                    continue
                name = read_file(folder / "comm", 256).rstrip("\n")
                visible += 1
                try:
                    exe = os.readlink(folder / "exe").removesuffix(" (deleted)")
                except OSError:
                    exe = ""
                section.match(name, "Запущенный процесс")
                if exe:
                    section.match(Path(exe).name, "Запущенный процесс")
                if name.lower() not in ("cs2", "cs2.exe") and not exe.endswith("/game/" + KEY_FILES[0]):
                    continue
                games.append(folder)
                if name.lower() == "cs2.exe":
                    section.gap("Обнаружена версия для Windows. Проверки рассчитаны на нативную CS2.")
                status = read_file(folder / "status")
                tracer = re.search(r"^TracerPid:\s*(\d+)", status, re.M)
                if not tracer:
                    section.gap("Для CS2 недоступен признак отладки.")
                elif int(tracer[1]):
                    section.review("У CS2 активна трассировка. Это может быть отладчик или профилировщик.")
            except FileNotFoundError:
                if folder in games:
                    section.gap("CS2 завершилась во время проверки.")
            except OSError:
                denied += 1
    section.stats.update(processes=visible, clients=len(games), inaccessible=denied)
    section.summary = f"Процессов пользователя — {visible} · CS2 — {len(games)}"
    if denied:
        section.gap(f"Не удалось прочитать данные процессов — {denied}.")
    if not games:
        section.gap("CS2 не найдена. Запустите игру, оставьте её в главном меню и повторите проверку.")
    if len(games) > 1:
        section.gap("Несколько процессов CS2. Оставьте один клиент для однозначной проверки файлов.")
    return games


def known_library(name):
    return NORMAL.get(re.sub(r"\.so(?:\.\d+)+$", ".so", name.lower()))


def risky_origin(path):
    if path.startswith(("/tmp/", "/var/tmp/", "/dev/shm/")):
        return "временного каталога"
    if "/Downloads/" in path or "/Загрузки/" in path:
        return "папки загрузок"
    return None


def check_launch(games, section):
    section.stats.update(commands=0, environments=0, preloads=0)
    if not games:
        section.summary = "Нет запущенной CS2"
        section.gap("Параметры доступны только во время игры.")
        return
    preloads, known = set(), set()
    for folder in games:
        try:
            args = read_file(folder / "cmdline", 2 * MB).lower().split("\0")
            if not args[0]:
                section.gap("Командная строка CS2 пуста.")
            else:
                section.stats["commands"] += 1
            if "-insecure" in args:
                section.review("CS2 запущена с -insecure. Уточните причину запуска в этом режиме.")
            if "-allow_third_party_software" in args:
                section.note("Включён -allow_third_party_software. Флаг используют и программы захвата видео.")
            if "-dedicated" in args:
                section.gap("Обнаружен выделенный сервер. Для проверки нужен игровой клиент.")
        except OSError:
            section.gap("Командная строка CS2 недоступна.")
        try:
            env = read_file(folder / "environ", 4 * MB)
            if not env:
                section.gap("Сведения об окружении CS2 пусты.")
            else:
                section.stats["environments"] += 1
            for pair in env.split("\0"):
                key, _, value = pair.partition("=")
                if key not in ("LD_PRELOAD", "LD_AUDIT", "VK_INSTANCE_LAYERS"):
                    continue
                for path in filter(None, re.split(r"[\s:]+", value)):
                    name = path.rsplit("/", 1)[-1]
                    if key == "VK_INSTANCE_LAYERS":
                        section.match(name, "Слой Vulkan")
                        continue
                    preloads.add(path)
                    normal = known_library(name)
                    if normal:
                        known.add(normal)
                    if section.match(name, key):
                        continue
                    origin = risky_origin(path)
                    if origin:
                        section.review(f"{key} · библиотека из {origin}. Проверьте параметры запуска в Steam.")
                    elif key == "LD_AUDIT":
                        section.review("У CS2 задан LD_AUDIT. Уточните назначение библиотеки аудита.")
                    elif not normal:
                        section.note(f"{key} · есть дополнительная библиотека вне списка известных оверлеев.")
        except OSError:
            section.gap("Нет доступа к окружению CS2. Не меняйте системные ограничения.")
    section.stats["preloads"] = len(preloads)
    section.summary = (f"Прочитано командных строк — {section.stats['commands']} из {len(games)}"
                       f" · окружений — {section.stats['environments']} из {len(games)} · предзагрузка — {len(preloads)}")
    if known:
        section.note("Знакомые имена библиотек — " + ", ".join(sorted(known)) + ".")


def check_maps(games, section):
    section.stats.update(mapped=0, clients_seen=0)
    if not games:
        section.summary = "Нет запущенной CS2"
        section.gap("Карта модулей доступна только во время игры.")
        return
    loaded, known = set(), set()
    for folder in games:
        try:
            maps = read_file(folder / "maps", 16 * MB)
        except OSError:
            section.gap("Нет доступа к /proc для карты модулей CS2. Запустите чекер от имени игрока.")
            continue
        client = False
        for line in maps.splitlines():
            parts = line.split(None, 5)
            if len(parts) != 6 or "x" not in parts[1] or not parts[5].startswith("/"):
                continue
            path = parts[5].removesuffix(" (deleted)")
            name = path.rsplit("/", 1)[-1]
            client |= name.lower() in ("libclient.so", "client.dll")
            if parts[5] in loaded:
                continue
            loaded.add(parts[5])
            section.match(name, "Модуль CS2")
            normal = known_library(name)
            if normal:
                known.add(normal)
            origin = risky_origin(path)
            if origin:
                section.review(f"CS2 исполняет файл из {origin}. Возможен сторонний оверлей.")
            if parts[5] != path and ".so" in name:
                section.review("Загружена удалённая библиотека. Это бывает после обновления ПО.")
        if not client:
            section.gap("Клиентский модуль не виден. Дождитесь главного меню CS2 и повторите проверку.")
        else:
            section.stats["clients_seen"] += 1
    section.stats["mapped"] = len(loaded)
    section.summary = f"Исполняемых файлов в карте CS2 — {len(loaded)}"
    if known:
        section.note("Обнаружены знакомые имена — " + ", ".join(sorted(known)) + ".")


def steam_roots(home, xdg):
    flatpak = home / ".var/app/com.valvesoftware.Steam"
    snap = home / "snap/steam/common"
    candidates = [
        (home / ".local/share/Steam", "Steam"), (home / ".steam/steam", "Steam"),
        (home / ".steam/root", "Steam"), (home / ".steam/debian-installation", "Steam"),
        (flatpak / "data/Steam", "Flatpak"), (flatpak / ".local/share/Steam", "Flatpak"),
        (flatpak / ".steam/steam", "Flatpak"), (snap / ".local/share/Steam", "Snap"),
        (snap / ".steam/steam", "Snap"), (snap / ".steam/root", "Snap"),
    ]
    if xdg and Path(xdg).is_absolute():
        candidates.append((Path(xdg) / "Steam", "Steam"))
    result = {}
    for path, kind in candidates:
        try:
            if path.is_dir():
                result.setdefault(path.resolve(), kind)
        except (OSError, RuntimeError):
            continue
    return result


def libraries(roots, section):
    result = dict(roots)
    for root, kind in roots.items():
        try:
            data = read_file(root / "steamapps/libraryfolders.vdf", 2 * MB)
        except FileNotFoundError:
            continue
        except OSError:
            section.gap("Не удалось прочитать список библиотек Steam.")
            continue
        for match in re.finditer(r'"(?:path|\d+)"\s*"([^"\n]+)"', data, re.I):
            raw = match[1].replace("\\\\", "\\")
            if not Path(raw).is_absolute() or "\0" in raw or ".." in Path(raw).parts:
                continue
            if len(result) >= 64:
                section.gap("Достигнут лимит библиотек Steam.")
                break
            result.setdefault(Path(raw), kind)
    return result


def installation(roots, games, manual, section):
    found, active = {}, set()
    for folder in games:
        try:
            executable = Path(os.readlink(folder / "exe"))
            if executable.as_posix().endswith("/game/" + KEY_FILES[0]):
                active.add(executable.parents[2].resolve())
        except (OSError, RuntimeError):
            pass
    for lib, kind in libraries(roots, section).items():
        apps = lib / "steamapps"
        directory = "Counter-Strike Global Offensive"
        build = None
        try:
            data = read_file(apps / "appmanifest_730.acf")
            tag = re.search(r'"installdir"\s*"([^"/\\\0\n]+)"', data, re.I)
            if tag and tag[1] not in (".", ".."):
                directory = tag[1]
            number = re.search(r'"buildid"\s*"([0-9]{1,15})"', data, re.I)
            if number:
                build = number[1]
        except FileNotFoundError:
            pass
        except OSError:
            section.gap("Манифест CS2 недоступен.")
        path = apps / "common" / directory / "game"
        try:
            if path.is_dir():
                found[path.resolve()] = (kind, build)
        except (OSError, RuntimeError):
            section.gap("Не удалось открыть каталог установки.")
    if manual:
        target = manual / "game" if (manual / "game").is_dir() else manual
        target = target.resolve()
        if not (target / "csgo").is_dir() or not (target / "bin").is_dir():
            section.gap("В указанном каталоге нет структуры игры. Проверьте --game-dir.")
            return None, None
        if active and target not in active:
            section.gap("Выбранная папка отличается от пути запущенной CS2.")
    elif len(active) == 1 and next(iter(active)).is_dir():
        target = next(iter(active))
    elif len(found) == 1:
        target = next(iter(found))
        if active:
            section.gap("Путь запущенной CS2 недоступен. Использована установка из Steam.")
    elif found:
        section.gap("Найдено несколько установок. Выберите нужную через --game-dir.")
        return None, None
    else:
        section.gap("Установка CS2 не найдена. Укажите её через --game-dir.")
        return None, None
    kind, build = found.get(target, ("Выбранная папка" if manual else "Запущенная CS2", None))
    section.note(f"{kind} · сборка {build or 'не определена'}.")
    return target, build


def within(root, rel):
    """Do not follow links out of the selected game or Steam profile tree."""
    path = root / rel
    try:
        if not path.resolve().is_relative_to(root):
            raise OSError("external link")
    except RuntimeError as err:
        raise OSError("link loop") from err
    return path


def walk_files(directory, section, depth=4):
    pending, left = [(directory, depth)], 6000
    while pending:
        path, remaining = pending.pop()
        try:
            with os.scandir(path) as entries:
                for entry in entries:
                    left -= 1
                    if left < 0:
                        section.gap("Достигнут лимит обхода каталога.")
                        return
                    if entry.is_symlink():
                        section.match(entry.name, "Ссылка")
                        if entry.name.lower().endswith((".cfg", ".vcfg")):
                            section.gap("Символическая ссылка на конфиг пропущена.")
                        elif LIBRARY.search(entry.name):
                            section.note("Символические ссылки на библиотеки исключены из списка. Обычные файлы учитываются отдельно.")
                    elif entry.is_dir(follow_symlinks=False):
                        if remaining:
                            pending.append((Path(entry.path), remaining - 1))
                        else:
                            section.gap("Есть подкаталоги глубже лимита проверки.")
                    elif entry.is_file(follow_symlinks=False):
                        yield Path(entry.path)
        except OSError:
            section.gap("Часть каталога недоступна.")


LIBRARY = re.compile(r"\.so(?:\.\d+)*$", re.I)


def game_files(game, section):
    count, modules = 0, []
    for rel in ("bin", "csgo/bin", "csgo/addons"):
        try:
            folder = within(game, rel)
            if rel.endswith("addons") and not folder.exists():
                continue
            for path in walk_files(folder, section):
                count += 1
                section.match(path.name, rel)
                if LIBRARY.search(path.name):
                    name = path.relative_to(game).as_posix()
                    if name not in KEY_FILES:
                        if len(modules) < MAX_MODULES:
                            modules.append(name)
                        else:
                            section.gap("Достигнут лимит библиотек для расчёта SHA-256.")
        except OSError:
            section.gap("Не удалось проверить один из каталогов игры.")
    if not count:
        section.gap("В каталогах игры не удалось прочитать ни одного имени файла.")
    section.stats.update(names=count, extra_libraries=len(modules))
    section.summary = f"Проверено имён файлов — {count} · дополнительных библиотек — {len(modules)}"
    return sorted(modules)


def size_text(n):
    if n < 1024:
        return f"{n} Б"
    return f"{n / 1024:.1f} КиБ" if n < MB else f"{n / MB:.1f} МиБ"


def integrity(game, paths, reference, section, report, publish):
    hashes, modules = report["hashes"], report["modules"]
    stats = section.stats
    stats.update(total=len(KEY_FILES) + len(paths), hashed=0, bytes=0, compared=0,
                 changed=0, added=0, missing=0, unreadable=0)
    build = report["build"]
    same_build = bool(reference and build == reference["build"])
    extra_ref = reference["modules"] if same_build else None
    ids = set()
    for name in (*KEY_FILES, *paths):
        core = name in KEY_FILES
        # The report identifies extra libraries by their relative path digest only.
        key = name if core else hashlib.sha256(os.fsencode(name)).hexdigest()
        label = Path(name).name if core else "Библиотека #" + key[:10]
        if not core:
            ids.add(key)
        try:
            digest, length = file_digest(within(game, name), MAX_HASH_BYTES - stats["bytes"])
        except OSError:
            stats["unreadable"] += 1
            if core:
                section.gap(f"{label} · файл отсутствует, недоступен или изменился при чтении.")
            else:
                section.gap("Не все библиотеки прочитаны. Возможны ограничения доступа, размера или изменение файла.")
            continue
        (hashes if core else modules)[key] = digest
        stats["hashed"] += 1
        stats["bytes"] += length
        expected = reference["hashes"] if core and same_build else extra_ref
        if expected is not None:
            if key not in expected:
                stats["added"] += 1
            else:
                stats["compared"] += 1
                if digest != expected[key]:
                    stats["changed"] += 1
                    if stats["changed"] <= 8:
                        section.review(f"{label} · SHA-256 отличается от эталона сборки {build}. Проверьте файлы в Steam.")
        publish(f"SHA-256 · {stats['hashed']} из {stats['total']} · {size_text(stats['bytes'])}")
    report["inventory_complete"] = not stats["unreadable"] and report["inventory_complete"]
    if extra_ref is not None and report["inventory_complete"]:
        stats["missing"] = len(set(extra_ref) - ids)
    if stats["added"] or stats["missing"]:
        section.review(f"Дополнительные библиотеки — {stats['added']}, отсутствующие — {stats['missing']}. "
                       "Уточните различия установок.")
    summary = f"Вычислено SHA-256 — {stats['hashed']} из {stats['total']} · {size_text(stats['bytes'])}"
    if not reference:
        summary += " · без сравнения"
        section.note("Эталон не выбран. Целостность файлов не подтверждена.")
    elif not same_build:
        summary += " · без сравнения"
        section.gap("Сборки различаются или версия неизвестна. Нужен эталон той же сборки.")
    else:
        summary += f" · сверено — {stats['compared']} · изменено — {stats['changed']}"
        if extra_ref is None:
            section.note("Эталон версии 1.0 охватывает только четыре файла. Для сверки библиотек нужен новый JSON.")
        report["comparison_complete"] = (extra_ref is not None and report["inventory_complete"]
                                         and stats["compared"] == stats["total"] and not stats["missing"])
    section.summary = summary


ACTION = re.compile(r"^[+-](attack2?|forward|back|left|right|jump|duck|sprint|moveleft|moveright)\b", re.I)
BIND = re.compile(r'^(?:bind|alias)\s+(?:"[^"]*"|\S+)\s+(.+)$', re.I)
KEY = re.compile(r'^"[^"]+"\s+"(.*)"$')


def commands(line):
    """Split commands only outside quoted strings and ignore actual comments."""
    start, quoted, escaped = 0, False, False
    for i, char in enumerate(line):
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted and char == ";":
            yield line[start:i].strip()
            start = i + 1
        elif not quoted and char == "/" and line.startswith("//", i):
            yield line[start:i].strip()
            return
    yield line[start:].strip()


def binding_bodies(line, vcfg):
    for statement in commands(line.strip()):
        match = (KEY if vcfg else BIND).match(statement)
        if not match:
            continue
        body = match[1]
        if not vcfg and body.startswith('"') and body.endswith('"'):
            body = body[1:-1]
        yield body.replace('\\"', '"')


def config_sources(roots, game, section):
    if game:
        try:
            yield within(game, "csgo/cfg"), "Папка игры"
        except OSError:
            section.gap("Папка конфигурации игры недоступна.")
    else:
        section.gap("Не найдена папка конфигурации игры.")
    seen = set()
    for root in roots:
        try:
            directory = within(root, "userdata")
            if not directory.is_dir():
                continue
            for account in directory.iterdir():
                if not account.name.isdigit():
                    continue
                path = within(root, f"userdata/{account.name}/730/local/cfg")
                if not path.is_dir() or path in seen:
                    continue
                if len(seen) >= 32:
                    section.gap("Достигнут лимит профилей CS2.")
                    return
                seen.add(path)
                yield path, "Профиль Steam"
        except OSError:
            section.gap("Часть пользовательских настроек CS2 недоступна.")
    if not seen:
        section.note("Нет доступных пользовательских папок 730/local/cfg.")


def configs(roots, game, section):
    count, budget = 0, 32 * MB
    stats = section.stats
    stats.update(configs=0, bindings=0, bytes=0)
    for directory, origin in config_sources(roots, game, section):
        for path in walk_files(directory, section):
            if path.suffix.lower() not in (".cfg", ".vcfg"):
                continue
            if count >= 1024 or budget <= 0:
                section.gap("Достигнут лимит чтения конфигураций.")
                break
            try:
                content = read_file(path, min(MB, budget))
            except OSError:
                section.gap("Некоторые конфиги недоступны или больше лимита.")
                continue
            count += 1
            length = len(content.encode("utf-8"))
            budget -= length
            stats["bytes"] += length
            stats["configs"] = count
            section.match(path.name, origin)
            label = "autoexec.cfg" if path.name.lower() == "autoexec.cfg" else origin
            vcfg = path.suffix.lower() == ".vcfg"
            if path.name.lower().startswith("cs2_user_keys"):
                label = "Настройки клавиш Steam"
            elif vcfg:
                continue
            for number, raw in enumerate(content.splitlines(), 1):
                for body in binding_bodies(raw.lstrip("\ufeff"), vcfg):
                    stats["bindings"] += 1
                    parts = list(commands(body.lower()))
                    actions = {match[1] for cmd in parts if (match := ACTION.match(cmd))}
                    if len(actions) > 1:
                        section.review(f"{label} · строка {number} · несколько действий в одной команде. Проверьте, активна ли она.")
                    elif any(re.match(r"^[+-]?(?:aimbot|triggerbot|wallhack|silentaim)\b", cmd) for cmd in parts):
                        section.review(f"{label} · строка {number} · необычное имя в бинде или алиасе. Проверьте назначение.")
                if len(section.items) >= 24:
                    section.gap("Подробности ограничены первыми 24 сообщениями о конфигурации.")
                    section.summary = f"Прочитано CFG и VCFG — {count}"
                    return
    section.summary = f"Прочитано CFG и VCFG — {count} · разобрано назначений и алиасов — {stats['bindings']}"
    if not count:
        section.gap("Файлы конфигурации CS2 не прочитаны.")


def scan(request, *, home, proc, uid, system, xdg=None, manual=None, progress=None,
         system_root=Path("/"), extra=(), local=None):
    started = time.perf_counter()
    mode, code, reference = options(request)
    stages = STAGES[mode]
    if mode == "full" and request.get("extended") is not True:
        stages = stages[:6]
    local = {} if local is None else local
    local.clear()
    names = set()
    sections = [Section(i) for i in stages]
    report = dict(format="gost.gg/1", version=VERSION, demo=False, system=system, mode=mode,
                  code=code, session=secrets.token_hex(4).upper(),
                  utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  build=None, hashes={}, modules={}, inventory_complete=False, comparison_complete=False,
                  reference=reference is not None, caution=CAUTION)
    games, roots, game, paths = [], {}, None, []
    completed = []

    def publish(detail):
        if progress:
            progress(len(completed), detail, list(completed))

    for i, section in zip(stages, sections):
        tick = time.perf_counter()
        publish(section.title)
        try:
            if i == 0:
                games = live_processes(proc, uid, section)
            elif i == 1:
                check_launch(games, section)
            elif i == 2:
                check_maps(games, section)
            elif i == 3:
                roots = steam_roots(home, xdg)
                game, report["build"] = installation(roots, games, manual, section)
                if game:
                    paths = game_files(game, section)
                    report["inventory_complete"] = not any(x["level"] == "gap" for x in section.items)
                else:
                    section.summary = "Нет выбранной установки"
            elif i == 4:
                if game:
                    integrity(game, paths, reference, section, report, publish)
                else:
                    section.summary = "Нет файлов для сверки"
                    section.gap("Сначала укажите папку с игрой.")
            elif i == 5:
                configs(roots, game, section)
            elif i == 6:
                names = history(home, uid, xdg, section, local, publish)
            elif i == 7:
                disk_files(home, uid, system_root, extra, names, section, local, publish)
            elif i == 8:
                installed(home, system_root, section, local, publish)
        except (OSError, RuntimeError, ValueError):
            if i in (3, 4):
                report["inventory_complete"] = False
            section.gap("Раздел проверен не полностью. Проверьте доступ к файлам и повторите.")
            section.summary = section.summary or "Не удалось получить данные"
        section.elapsed_ms = round((time.perf_counter() - tick) * 1000, 2)
        levels = {x["level"] for x in section.items}
        if "gap" in levels:
            section.status = "gap"
        elif "review" in levels:
            section.status = "review"
        elif i == 4 and not report["comparison_complete"]:
            section.status = "unverified"
        else:
            section.status = "ok"
        completed.append(dict(summary=section.summary, status=section.status))
    report["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    report["sections"] = [vars(s) for s in sections]
    report["reviews"] = sum(x["level"] == "review" for s in sections for x in s.items)
    report["incomplete"] = sum(any(x["level"] == "gap" for x in s.items) for s in sections)
    if report["reviews"]:
        report["verdict"] = "Нужен разбор"
    elif mode == "offline":
        report["verdict"] = "Проверка неполная" if report["incomplete"] else "Поиск без CS2 завершён"
    elif not games:
        report["verdict"] = "CS2 не найдена" if "clients" in sections[0].stats else "Процессы недоступны"
    elif not sections[2].stats.get("clients_seen"):
        report["verdict"] = "Модуль клиента не проверен"
    elif report["incomplete"]:
        report["verdict"] = "Проверка неполная"
    elif mode == "quick":
        report["verdict"] = "Быстрая проверка завершена"
    elif not report["comparison_complete"]:
        report["verdict"] = "Файлы сверены частично" if reference else "Файлы без сверки"
    else:
        report["verdict"] = "Файлы совпали с эталоном"
    if mode == "offline":
        report["scope"] = "История, скрипты и установленные пакеты. Процесс и установка CS2 не проверялись."
    elif mode == "quick":
        report["scope"] = "Проверены доступные данные процессов. Файлы игры и конфиги не проверялись."
    else:
        info = sections[4].stats
        report["scope"] = (f"Для SHA-256 прочитано {size_text(info.get('bytes', 0))} · "
                           f"хешей — {info.get('hashed', 0)} · сверено с эталоном — {info.get('compared', 0)}.")
        if not games:
            report["scope"] = "Процесс CS2 не найден. " + report["scope"]
    if 7 in stages:
        disk = sections[stages.index(7)].stats
        report["scope"] += f" Содержимое скриптов и программ — {size_text(disk.get('bytes', 0))}."
    return report


def text_report(report):
    mode = MODES[report["mode"]]
    lines = [f"gost.gg linux checker x D3X {report['version']}  /  CS2  /  {report['system']}",
             f"Режим «{mode}»   {report['utc']}   {report['elapsed_ms']} мс",
             f"Сеанс {report['session']}   Код {report['code'] or '—'}",
             report["verdict"], report["scope"],
             f"Для разбора — {report['reviews']}   Неполных разделов — {report['incomplete']}"]
    for sec in report["sections"]:
        lines += ["", f"{sec['title']}  /  {sec['summary']}  /  {sec['elapsed_ms']} мс"]
        lines += [f"  [{LABELS[x['level']]}] {x['text']}" for x in sec["items"]]
    if report["hashes"]:
        lines += ["", "SHA-256"] + [f"{v}  {k}" for k, v in report["hashes"].items()]
    return "\n".join(lines + ["", CAUTION, ""])
