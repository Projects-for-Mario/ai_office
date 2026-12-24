"""Статус в Discord: пока окно офиса открыто, у человека в профиле видно «Играет в AI-Office».

Discord на этом же ПК слушает локальный канал (named pipe). Отправляем туда только номер приложения и время запуска: ни цехов, ни роликов,
ни названий страниц. Номер приложения (Application ID) создаёт владелец офиса на discord.com/developers, он открытый и лежит в discord_app.txt.
Пока номера нет, модуль ничего не делает. Выключается в «Настройках»."""
import json
import os
import re
import struct
import threading
import time
import uuid
from pathlib import Path

BASE = Path(__file__).resolve().parent
PIPES = [rf"\\.\pipe\discord-ipc-{n}" for n in range(10)]


def _cfg(key: str) -> str:
    try:
        m = re.search(rf"(?m)^\s*{key}\s*=\s*(\S+)", (BASE / "settings.txt").read_text(encoding="utf-8-sig", errors="replace"))
        return m.group(1) if m else ""
    except OSError:
        return ""


def app_id() -> str:
    """Номер приложения: из settings.txt (проверить у себя) или общий, из поставки."""
    for t in (_cfg("DISCORD_APP_ID"), _read(BASE / "discord_app.txt")):
        if re.fullmatch(r"\d{17,20}", t.strip()):
            return t.strip()
    return ""


def _read(f: Path) -> str:
    try:
        return f.read_text(encoding="utf-8-sig")
    except OSError:
        return ""


def wanted() -> bool:
    return bool(app_id()) and _cfg("DISCORD_STATUS") != "0"


class Link:
    """Соединение с Discord. Любая ошибка — OSError: Discord закрыли или ещё не открыли."""

    def __init__(self, aid: str):
        self.aid, self.f = aid, None
        for p in PIPES:
            try:
                self.f = open(p, "r+b", buffering=0)
                break
            except OSError:
                pass
        if not self.f:
            raise OSError("Discord не запущен")
        op, d = self.ask(0, {"v": 1, "client_id": aid})
        if op != 1:
            self.close()
            raise OSError(f"Discord не принял номер приложения: {str(d.get('message') or d)[:120]}")

    def _get(self, n: int) -> bytes:
        b = b""
        while len(b) < n:
            c = self.f.read(n - len(b))
            if not c:
                raise OSError("Discord закрыл соединение")
            b += c
        return b

    def _send(self, op: int, d: dict):
        raw = json.dumps(d).encode("utf-8")
        self.f.write(struct.pack("<II", op, len(raw)) + raw)

    def ask(self, op: int, d: dict) -> tuple[int, dict]:
        self._send(op, d)
        while True:
            got, n = struct.unpack("<II", self._get(8))
            if n > 1 << 20:
                raise OSError("непонятный ответ Discord")
            ans = json.loads(self._get(n) or b"{}")
            if got == 3:                                  # Discord проверяет связь
                self._send(4, ans)
                continue
            if op == 1 and got == 1 and ans.get("nonce") != d.get("nonce"):
                continue                                  # чужое событие, наш ответ ещё идёт
            return got, ans

    def show(self, start: int | None):
        a = {"timestamps": {"start": start}, "instance": False} if start else None
        op, d = self.ask(1, {"cmd": "SET_ACTIVITY", "args": {"pid": os.getpid(), "activity": a}, "nonce": str(uuid.uuid4())})
        if op != 1 or d.get("evt") == "ERROR":
            raise OSError(f"Discord не показал статус: {str((d.get('data') or d).get('message'))[:120]}")

    def ping(self):
        if self.ask(3, {})[0] == 2:
            raise OSError("Discord закрыл соединение")

    def close(self):
        try:
            self.f.close()
        except OSError:
            pass


def loop(note=None, every: float = 20.0, stop=None):
    start, link, said = int(time.time()), None, ""
    while not (stop and stop.is_set()):
        try:
            if link and (not wanted() or app_id() != link.aid):
                link.show(None)
                link.close()
                link = None
            elif link:
                link.ping()
            elif wanted():
                link = Link(app_id())
                link.show(start)
                said = ""
        except (OSError, ValueError, struct.error) as e:
            if link:
                link.close()
            link, t = None, str(e)[:160]
            if note and getattr(e, "errno", None) is None and "не запущен" not in t and "закрыл" not in t and t != said:
                said = t
                note(f"Discord: {t}")
        time.sleep(every)


def start(note=None):
    if os.name == "nt":
        threading.Thread(target=loop, args=(note,), daemon=True).start()
