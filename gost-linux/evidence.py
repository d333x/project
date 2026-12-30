"""Shared file safety and local-only display helpers for the offline checks."""
import os
import re
import stat
from datetime import datetime
from pathlib import Path

SCRIPT = {".py", ".pyw", ".sh", ".bash", ".zsh", ".fish", ".js", ".mjs", ".cjs",
          ".ts", ".lua", ".pl", ".rb", ".ps1", ".pyz", ".php"}
SIGNAL = re.compile(r"(?:^|[^a-z0-9])(?:lib)?(aimtux|gamesneeze|osiris(?:andextra)?|"
                    r"cs2[-_.]?(?:cheat|esp|aimbot|radar)|aimbot|triggerbot|wallhack|"
                    r"silentaim|radarhack|neverlose)(?:$|[^a-z0-9])", re.I)


def local_name(name):
    return re.sub(r"[^\w .()+@-]", "_", Path(name).name)[:96] or "—"


def clock_text(stamp):
    try:
        if stamp:
            return datetime.fromtimestamp(int(stamp)).astimezone().strftime("%d.%m.%Y %H:%M:%S %z")
    except (ValueError, OverflowError, OSError):
        pass
    return "без даты"


def regular(path, owner=None):
    """Only plain files. Refuse pipes even if a directory entry changes during a scan."""
    def opener(name, flags):
        return os.open(name, flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))

    stream = open(path, "rb", opener=opener)
    try:
        meta = os.fstat(stream.fileno())
        if not stat.S_ISREG(meta.st_mode) or (owner is not None and owner != meta.st_uid):
            raise OSError("not a regular owned file")
        return stream
    except Exception:
        stream.close()
        raise


def safe_location(root, path):
    try:
        return path.resolve().is_relative_to(root.resolve()) and not path.is_symlink()
    except (OSError, RuntimeError):
        return False


def record(section, local, label, detail):
    """Never include private file names in the shared report."""
    section.stats["signals"] += 1
    ident = section.stats["signals"]
    if ident <= 24:
        section.review(f"#{ident} · {label}")
        local.setdefault("matches", []).append(f"{section.title} #{ident} · {detail}")
    else:
        section.note("Подробности ограничены первыми 24 совпадениями раздела.")
