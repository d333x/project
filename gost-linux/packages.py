"""Read installed package metadata. No installation, runtime imports or package hooks."""
import re
import subprocess
from pathlib import Path

from evidence import SIGNAL, clock_text, local_name, record, regular, safe_location


def installed(home, system_root, section, local, publish):
    stats = section.stats
    stats.update(packages=0, signals=0, inaccessible=0)
    sources = {}
    system_seen = False

    def inspect(source, name, stamp=None):
        if not name or len(name) > 256:
            return
        stats["packages"] += 1
        sources[source] = sources.get(source, 0) + 1
        marker = SIGNAL.search(name)
        if marker:
            date = " · установка " + clock_text(stamp) if stamp else ""
            record(section, local, f"{source} · совпадение в имени пакета «{marker[1].lower()}». "
                   "Установка не подтверждает использование.", source + " · " + local_name(name) + date)

    pacman = system_root / "var/lib/pacman/local"
    if pacman.is_dir():
        publish("Пакеты · pacman")
        try:
            for index, package in enumerate(pacman.iterdir()):
                if index > 20000:
                    section.gap("Достигнут лимит пакетов pacman.")
                    break
                if package.is_symlink() or not package.is_dir():
                    continue
                try:
                    with regular(package / "desc") as stream:
                        meta = stream.read(256 * 1024).decode("utf-8", "replace")
                    name = re.search(r"^%NAME%\n([^\n]+)", meta, re.M)
                    stamp = re.search(r"^%INSTALLDATE%\n(\d+)", meta, re.M)
                    if name:
                        inspect("pacman", name[1], stamp[1] if stamp else None)
                        system_seen = True
                    else:
                        stats["inaccessible"] += 1
                except OSError:
                    stats["inaccessible"] += 1
        except OSError:
            section.gap("База pacman недоступна.")

    dpkg = system_root / "var/lib/dpkg/status"
    if dpkg.is_file():
        publish("Пакеты · dpkg")
        try:
            with regular(dpkg) as stream:
                raw = stream.read(32 * 1024 * 1024)
            if len(raw) >= 32 * 1024 * 1024:
                section.gap("Достигнут лимит чтения базы dpkg.")
            for block in raw.decode("utf-8", "replace").split("\n\n"):
                if re.search(r"^Status: \S+ ok installed$", block, re.M):
                    name = re.search(r"^Package: (\S+)$", block, re.M)
                    if name:
                        inspect("dpkg", name[1])
                        system_seen = True
        except OSError:
            section.gap("База dpkg недоступна.")

    if system_root == Path("/") and Path("/usr/bin/rpm").is_file() and not system_seen:
        publish("Пакеты · RPM")
        try:
            result = subprocess.run(["/usr/bin/rpm", "-qa", "--qf", "%{NAME}\n"],
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
                                    check=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
            for name in result.stdout.decode("utf-8", "replace").splitlines():
                inspect("rpm", name)
                system_seen = True
        except (OSError, subprocess.SubprocessError):
            section.gap("Не удалось прочитать список RPM.")

    locations = [(home / ".local/share/flatpak/app", "Flatpak"),
                 (system_root / "var/lib/flatpak/app", "Flatpak"),
                 (home / ".local/share/pipx/venvs", "pipx")]
    for lib in (home / ".local/lib", system_root / "usr/lib"):
        if lib.is_dir() and not lib.is_symlink():
            locations.extend((p, "Python") for p in lib.glob("python3*/site-packages"))
    for folder, source in locations:
        if not folder.is_dir() or not safe_location(home if folder.is_relative_to(home) else system_root, folder):
            continue
        try:
            for i, path in enumerate(folder.iterdir()):
                if i > 20000:
                    section.gap("Достигнут лимит записей " + source + ".")
                    break
                if source == "Python" and not path.name.endswith((".dist-info", ".egg-info")):
                    continue
                if path.is_dir() and not path.is_symlink():
                    inspect(source, path.name)
        except OSError:
            section.gap("Часть пакетов " + source + " недоступна.")
    if not system_seen:
        section.gap("Нет доступной базы pacman, dpkg или RPM. Системные пакеты не подтверждены.")
    if stats["inaccessible"]:
        section.gap(f"Недоступных записей — {stats['inaccessible']}.")
    section.summary = f"Проверено записей — {stats['packages']}"
    if sources:
        section.note(" · ".join(f"{key} — {n}" for key, n in sources.items()))
