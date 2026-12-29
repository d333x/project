"""Read the player's saved shell history locally. Never evaluate commands."""
import re
import shlex
from collections import deque
from pathlib import Path

from evidence import SCRIPT, SIGNAL, clock_text, local_name, record, regular, safe_location

INTERPRETER = re.compile(r"(pythonw?|pypy|nodejs|node|lua|ruby|perl|php|bash|dash|sh|zsh|fish|pwsh|"
                         r"deno|bun|wine64|wine)(?:\d+(?:\.\d+)*)?$", re.I)
PY_RUN = re.compile(r"""(?:runpy\.run_path|execfile|exec\(\s*open)\(\s*['"]([^'"\n]+\.pyw?)['"]""")
LIMIT = 4 * 1024 * 1024


def lines_with_time(text, shell):
    when, pending = None, None
    for line in text.splitlines():
        if shell == "Fish":
            if line.startswith("- cmd: "):
                if pending:
                    yield pending, when
                pending, when = line[7:], None
            elif line.strip().startswith("when: "):
                when = line.strip()[6:]
            continue
        if shell == "Bash" and re.fullmatch(r"#\d{9,11}", line):
            when = line[1:]
            continue
        prefix = re.match(r"^: (\d+):\d+;", line) if shell == "Zsh" else None
        if prefix:
            when, line = prefix[1], line[prefix.end():]
        yield line, when
        when = None
    if pending:
        yield pending, when


def invocation(words):
    # Parse only a command position, never arbitrary arguments of unrelated programs.
    if not words:
        return
    args = iter(words)
    for word in args:
        if (word in ("sudo", "env", "nohup", "command", "exec", "time", "setsid")
                or re.fullmatch(r"[a-zA-Z_]\w*=.*", word)):
            continue
        break
    else:
        return
    if word in ("uv", "poetry", "pipenv", "conda"):
        if next(args, None) != "run":
            return
        word = next(args, "")
    name = Path(word).name
    kind = INTERPRETER.fullmatch(name)
    if kind:
        tool = kind[1].lower()
        for arg in args:
            if arg in ("-c", "-e", "--eval", "-Command", "-"):
                if tool.startswith(("python", "pypy")):
                    return tool, "встроенная команда"
                return
            if arg == "-m" and tool.startswith(("python", "pypy")):
                mod = next(args, "")
                if re.fullmatch(r"[a-zA-Z_][\w.]{0,80}", mod):
                    return "Python -m", mod
                return
            if arg in ("-W", "-X", "--require", "-r"):
                next(args, None)
                continue
            if arg.startswith("-"):
                continue
            if not arg.startswith(("$", "http:", "https:")) and "/" != arg and "=" not in arg:
                return tool, Path(arg).name
            return
    if word.startswith(("./", "../", "/", "~/")) or Path(name).suffix.lower() in SCRIPT or SIGNAL.search(name):
        return "Файл", name


def parsed(line, shell):
    if shell == "Python":
        match = PY_RUN.match(line.strip())
        if match:
            yield "Python REPL", Path(match[1]).name
        return
    lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|")
    lexer.whitespace_split = True
    args = []
    try:
        for token in lexer:
            if token and all(c in ";&|" for c in token):
                item = invocation(args)
                if item:
                    yield item
                args = []
            else:
                args.append(token)
        item = invocation(args)
        if item:
            yield item
    except ValueError:
        return


def history(home, uid, xdg, section, local, publish):
    data = Path(xdg) if xdg and Path(xdg).is_absolute() else home / ".local/share"
    sources = [("Bash", home / ".bash_history"), ("Zsh", home / ".zsh_history"),
               ("Zsh", home / ".histfile"), ("Zsh", home / ".config/zsh/.zsh_history"),
               ("Fish", data / "fish/fish_history"), ("Python", home / ".python_history")]
    stats = section.stats
    stats.update(sources=0, lines=0, entries=0, signals=0, truncated=0, python=0)
    names, read = set(), []
    for shell, path in sources:
        try:
            if not safe_location(home if shell != "Fish" else data, path):
                continue
            with regular(path, uid) as stream:
                size = stream.seek(0, 2)
                stream.seek(max(0, size - LIMIT))
                raw = stream.read(LIMIT)
                if size > LIMIT:
                    raw = raw.partition(b"\n")[2]
                    stats["truncated"] += 1
        except FileNotFoundError:
            continue
        except OSError:
            section.gap(f"{shell} · история недоступна.")
            continue
        stats["sources"] += 1
        read.append(shell)
        publish("История · " + shell)
        recent = deque(maxlen=10)
        rows = deque(lines_with_time(raw.decode("utf-8", "replace"), shell), maxlen=10001)
        if len(rows) > 10000:
            rows.popleft()
            stats["truncated"] += 1
        for line, stamp in rows:
            stats["lines"] += 1
            if not line.strip() or len(line) > 8192:
                continue
            for tool, name in parsed(line, shell):
                if not name or name in ("gost.py", "gost.pyz", "gost.zip"):
                    continue
                stats["entries"] += 1
                stats["python"] += int(tool.lower().startswith(("python", "pypy")))
                names.add(name)
                entry = f"{shell} · {clock_text(stamp)} · {tool} · {local_name(name)}"
                recent.append(entry)
                marker = SIGNAL.search(name)
                if marker:
                    record(section, local, f"{shell} · в имени команды «{marker[1].lower()}». "
                           "История не подтверждает успешный запуск.", entry)
        local.setdefault("recent", []).extend(reversed(recent))
    section.summary = (f"Источников — {stats['sources']} · записей — {stats['lines']} · "
                       f"команд со скриптами и файлами — {stats['entries']} · Python — {stats['python']}")
    if not stats["lines"]:
        section.gap("Нет сохранённых команд. История может быть отключена или ещё не записана.")
    else:
        section.note("Прочитано из " + ", ".join(sorted(set(read))) +
                     ". В каждом источнике новые записи идут первыми. Команда могла завершиться ошибкой.")
    if stats["truncated"]:
        section.note("Обработано до 10 000 последних записей и 4 МиБ из каждого файла.")
    return names
