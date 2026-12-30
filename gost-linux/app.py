"""Local UI and terminal entry points."""
import argparse
import json
import os
import secrets
import sys
import time
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock, Thread
from engine import (CAUTION, CHECKS, VERSION, LOCAL_LABELS, MAX_REPORT, MODES, STAGES,
                    distro, options, read_file, scan, text_report)


def save_report(report, ext):
    path = Path(f"gost-{report['session']}.{ext}")
    data = text_report(report) if ext == "txt" else json.dumps(report, ensure_ascii=False, indent=2)
    try:
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                       "w", encoding="utf-8") as file:
            file.write(data)
        print(f"Готово · {path.name} в текущей папке")
    except FileExistsError:
        print("Файл с таким именем уже существует.")
    except OSError:
        print("Ошибка записи. Проверьте права на текущую папку и свободное место.")


def terminal(context):
    accent, reset = ("\033[38;5;202m", "\033[0m") if sys.stdout.isatty() and "NO_COLOR" not in os.environ else ("", "")
    report = None
    local = {}
    while True:
        print(accent + r"""
       /|     /|
    __/ |_/\/ /__     gost.gg linux checker x D3X
   /   _  >   __/     CS2  /  LINUX
  <_/\_\\ /|_/        """ + context["system"] + "  v" + VERSION + reset)
        print("\n  1  Полная проверка       2  Быстрая проверка\n"
              "  3  Что проверяем         4  Последний отчёт\n"
              "  5  Поиск без CS2         6  Локальные детали\n"
              "  0  Выход")
        choice = input("\nВыбор > ").strip()
        if choice == "0":
            return
        if choice == "3":
            for title, description in CHECKS:
                print(f"\n{title}\n  {description}")
            print("\nБыстрая проверка включает первые три раздела.\n" + CAUTION)
        elif choice == "4":
            if report:
                print(text_report(report))
            else:
                print("В этом сеансе ещё нет отчёта.")
        elif choice == "6":
            if not any(local.values()):
                print("Нет локальных записей в последнем отчёте.")
            for key, title in LOCAL_LABELS.items():
                if local.get(key):
                    print("\n" + title)
                    print("\n".join(local[key]))
        elif choice in ("1", "2", "5"):
            mode = {"1": "full", "2": "quick", "5": "offline"}[choice]
            count = len(STAGES[mode])
            print("\nТолько чтение, без отправки данных.")
            for idx in STAGES[mode]:
                title, description = CHECKS[idx]
                print(f"  · {title} — {description}")
            if mode != "quick":
                print("Будут прочитаны история команд, скрипты и списки пакетов. Имена в пункте 6 видны при демонстрации экрана.")
                if context.get("extra"):
                    print("Дополнительных папок из параметров запуска —", len(context["extra"]))
            code = input("Код от проверяющего (можно пропустить) > ").strip()
            request = dict(mode=mode, code=code, extended=mode != "quick")
            try:
                if mode == "full":
                    ref = input("Путь к доверенному JSON для сравнения (Enter — без эталона) > ").strip()
                    if ref:
                        request["reference"] = json.loads(read_file(Path(ref).expanduser(), MAX_REPORT))
                options(request)
            except (ValueError, OSError, RuntimeError):
                print("Проверьте код (до 24 знаков A–Z, a–z, 0–9, _ или -) и JSON эталона.")
                continue
            if input("Разрешить проверку? [д/N] > ").strip().lower() not in ("да", "д", "y", "yes"):
                continue
            previous = -1
            updated = 0
            def progress(i, detail, completed):
                nonlocal previous, updated
                now = time.monotonic()
                if previous != i or now - updated >= 1:
                    print(f"{accent}[{i+1}/{count}]{reset} {detail}", flush=True)
                    previous = i
                    updated = now
            report = scan(request, **context, local=local, progress=progress)
            print(text_report(report))
            if any(local.values()):
                print("Пункт 6 покажет локальные имена и даты. Эти списки не входят в TXT и JSON.")
        else:
            continue
        if choice in ("1", "2", "4", "5") and report:
            target = input("Сохранить в текущей папке? 1 — TXT, 2 — JSON, Enter — меню > ").strip()
            if target in ("1", "2"):
                save_report(report, "txt" if target == "1" else "json")


class Session:
    def __init__(self, context):
        self.context = context
        self.lock = Lock()
        self.closed = Event()
        self.last = time.monotonic()
        self.state = {"phase": "ready"}

    def begin(self, request):
        options(request)
        with self.lock:
            if self.state["phase"] == "running":
                raise ValueError("Проверка уже идёт.")
            self.state = {"phase": "running", "index": 0, "mode": request["mode"]}
        Thread(target=self.run, args=(request,), daemon=True).start()

    def run(self, request):
        def progress(index, detail, completed):
            with self.lock:
                self.state.update(index=index, detail=detail, completed=completed)
        try:
            local = {}
            report = scan(request, **self.context, progress=progress, local=local)
            state = {"phase": "done", "report": report, "text": text_report(report), "local": local}
        except Exception:
            state = {"phase": "error", "message": "Сбой проверки. Попробуйте ещё раз в терминале."}
        with self.lock:
            self.state = state


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_data(self, status, data=b"", mime="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                         "style-src 'unsafe-inline'; img-src data:; connect-src 'self'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def valid(self, action):
        return self.headers.get("Host") == self.server.host and self.path == self.server.base + action

    def do_GET(self):
        if not self.valid(""):
            return self.send_data(404)
        self.server.session.last = time.monotonic()
        self.send_data(200, self.server.page, "text/html")

    def do_POST(self):
        if (self.headers.get("Origin") != "http://" + self.server.host
                or self.headers.get("Content-Type") != "application/json"
                or self.headers.get("Transfer-Encoding")
                or not any(self.valid(x) for x in ("start", "state", "quit"))):
            return self.send_data(403)
        session = self.server.session
        try:
            length = int(self.headers.get("Content-Length", "-1"))
            if not 0 <= length <= MAX_REPORT:
                return self.send_data(413)
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            session.last = time.monotonic()
            if self.valid("start"):
                session.begin(data)
            elif self.valid("quit"):
                session.closed.set()
                return self.send_data(200, {"phase": "closed"})
            with session.lock:
                state = dict(session.state)
            return self.send_data(200, state)
        except (json.JSONDecodeError, UnicodeError, RecursionError):
            return self.send_data(400, {"message": "Ошибка чтения JSON."})
        except ValueError as err:
            return self.send_data(400, {"message": str(err)})


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def __init__(self, context):
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = "127.0.0.1:" + str(self.server_port)
        self.base = "/" + secrets.token_urlsafe(24) + "/"
        self.session = Session(context)
        self.timeout = 0.4
        config = dict(system=context["system"], version=VERSION, checks=CHECKS, stages=STAGES, modes=MODES,
                      labels=LOCAL_LABELS, extra=len(context.get("extra", ())))
        self.page = UI.replace("__BOOT__", json.dumps(config).replace("<", "\\u003c")).encode()

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(8)
        return sock, addr


def main():
    parser = argparse.ArgumentParser(description="gost.gg linux checker x D3X • Локальная проверка CS2 на Linux")
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--game-dir", type=Path, help="Каталог CS2 или его подкаталог game")
    parser.add_argument("--scan-dir", action="append", type=Path, default=[],
                        help="Дополнительная папка со скриптами внутри домашней папки игрока")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--terminal", action="store_true", help="Текстовое меню без браузера")
    group.add_argument("--no-browser", action="store_true", help="Вывести локальную ссылку без открытия браузера")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("Нужен Linux. Запускайте файл на компьютере с CS2.")
    if os.geteuid() == 0:
        parser.error("Запустите без sudo от имени игрока.")
    home = Path.home().resolve()
    extra = [p.expanduser().resolve() for p in args.scan_dir]
    if len(extra) > 5 or any(not p.is_relative_to(home) or p == home or not p.is_dir() for p in extra):
        parser.error("Укажите до пяти существующих подпапок домашнего каталога через --scan-dir.")
    context = dict(home=home, uid=os.getuid(), proc=Path("/proc"), system=distro(), extra=extra,
                   xdg=os.environ.get("XDG_DATA_HOME"), manual=args.game_dir.expanduser() if args.game_dir else None)
    if args.terminal or (not args.no_browser and not any(os.environ.get(k) for k in ("DISPLAY", "WAYLAND_DISPLAY"))):
        return terminal(context)
    try:
        server = LocalServer(context)
    except OSError:
        print("Не удалось открыть локальный интерфейс. Используйте текстовое меню.")
        return terminal(context)
    with server:
        url = "http://" + server.host + server.base
        print(f"gost.gg linux checker x D3X • {context['system']}  /  {VERSION}\nОткройте на этом компьютере\n{url}\n"
              "Не пересылайте эту ссылку. Для выхода нажмите Ctrl+C.\n"
              "Если браузер не открылся, скопируйте ссылку или запустите с --terminal.", flush=True)
        if not args.no_browser:
            Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        session = server.session
        while not session.closed.is_set() and time.monotonic() - session.last < 1800:
            server.handle_request()
        print("Сеанс завершён.")


def load_ui():
    import base64
    directory = Path(__file__).parent
    if directory.is_file():
        with zipfile.ZipFile(directory) as archive:
            html, image = archive.read("ui.html"), archive.read("dragon.webp")
    else:
        html, image = (directory / "ui.html").read_bytes(), (directory / "dragon.webp").read_bytes()
    return html.decode("utf-8").replace("__DRAGON__", base64.b64encode(image).decode())


UI = load_ui()
if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nСеанс завершён.")
