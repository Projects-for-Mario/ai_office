"""Знак ИИ-офиса в Windows: ярлыки, закреплённая кнопка на панели задач, значок открытого окна.

Windows запоминает картинку ярлыка по пути к файлу и новую по тому же пути не перечитывает. Поэтому ярлыкам отдаём копию,
в имени которой отпечаток картинки: сменился знак — сменился путь, и после обновления офиса ярлыки меняются сами.
Заодно ставим ярлыкам номер приложения, чтобы на панели задач был офис, а не Python. Чужие ярлыки не трогаем."""
import ctypes
import hashlib
import os
import subprocess
import sys
import uuid
from pathlib import Path

BASE = Path(__file__).resolve().parent
APP_ID, TITLE = "AIOffice.App", "ИИ-офис"
LINK, EXE = "AI-Office", BASE / "AI-Office.exe"             # так зовутся ярлык и программа окна; в самом офисе имя прежнее
MARK = BASE / "runtime" / ".pinfix"
P, I, W, U = ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p, ctypes.c_ulong


class GUID(ctypes.Structure):
    _fields_ = [("b", ctypes.c_ubyte * 16)]

    def __init__(self, s: str):
        super().__init__((ctypes.c_ubyte * 16)(*uuid.UUID(s).bytes_le))


class PKey(ctypes.Structure):
    _fields_ = [("fmt", GUID), ("pid", U)]


class PVar(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r", ctypes.c_ushort * 3), ("p", P), ("p2", P)]


def _call(obj, idx: int, *args, types=()) -> int:
    """Метод COM-объекта по номеру в таблице."""
    tab = ctypes.cast(ctypes.cast(obj, ctypes.POINTER(P))[0], ctypes.POINTER(P))
    return ctypes.WINFUNCTYPE(ctypes.c_long, P, *types)(tab[idx])(obj, *args)


def _ask(obj, iid: str):
    r = P()
    if _call(obj, 0, ctypes.byref(GUID(iid)), ctypes.byref(r), types=(P, P)):
        raise OSError("нет интерфейса")
    return r


def fix_link(f: Path, icon: str, ours: tuple[str, str], create: bool = False) -> bool:
    """Наш ярлык — новая картинка и номер приложения. True — ярлык изменён."""
    ole = ctypes.windll.ole32
    link = P()
    if ole.CoCreateInstance(ctypes.byref(GUID("00021401-0000-0000-C000-000000000046")), None, 1,
                            ctypes.byref(GUID("000214F9-0000-0000-C000-000000000046")), ctypes.byref(link)):
        return False
    objs = [link]
    try:
        disk = _ask(link, "0000010b-0000-0000-C000-000000000046")
        objs.append(disk)
        pyw, launcher = ours
        buf = ctypes.create_unicode_buffer(2048)
        if not create:
            if _call(disk, 5, str(f), 2, types=(W, U)):
                return False
            _call(link, 3, buf, 2048, None, 4, types=(P, I, P, U))
            target = buf.value
            _call(link, 10, buf, 2048, types=(P, I))
            args = buf.value
            # наш — это запуск нашего launcher.pyw; закреплённый с панели задач бывает и просто нашим pythonw без параметров
            if launcher.lower() not in args.lower() and not (not args.strip() and target.lower() in (pyw.lower(), str(EXE).lower(), _pythonw().lower())):
                return False
        _call(link, 20, pyw, types=(W,))
        _call(link, 11, f'"{launcher}"', types=(W,))
        _call(link, 9, str(BASE), types=(W,))
        _call(link, 17, icon, 0, types=(W, I))
        store = _ask(link, "886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")
        objs.append(store)
        key, val = PKey(GUID("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), 5), PVar(31)
        text = ctypes.create_unicode_buffer(APP_ID)
        val.p = ctypes.cast(text, P)                       # хранилище копирует строку себе
        _call(store, 6, ctypes.byref(key), ctypes.byref(val), types=(P, P))
        _call(store, 7)
        return _call(disk, 6, str(f), 1, types=(W, I)) == 0
    finally:
        for o in reversed(objs):
            _call(o, 2)


def _folder(csidl: int) -> Path | None:
    b = ctypes.create_unicode_buffer(1024)
    return Path(b.value) if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, b) == 0 and b.value else None


def links() -> list[Path]:
    """Где бывают ярлыки офиса: папка программы, рабочий стол, «Пуск», закреплённые на панели задач."""
    out = list(BASE.glob("*.lnk"))
    for csidl, deep in ((0x10, False), (0x19, False), (0x02, True), (0x17, True)):
        if (d := _folder(csidl)) and d.is_dir():
            out += d.rglob("*.lnk") if deep else d.glob("*.lnk")
    pins = Path(os.environ.get("APPDATA", "")) / "Microsoft/Internet Explorer/Quick Launch/User Pinned"
    if os.environ.get("APPDATA") and pins.is_dir():
        out += pins.rglob("*.lnk")
    return list(dict.fromkeys(out))


def icon_copy() -> Path:
    src = BASE / "logo.ico"
    data = src.read_bytes()
    dst = BASE / "runtime" / f"logo-{hashlib.sha1(data).hexdigest()[:8]}.ico"
    if not dst.exists() or dst.stat().st_size != len(data):
        dst.parent.mkdir(exist_ok=True)
        dst.write_bytes(data)
    return dst


def _pythonw() -> str:
    f = BASE / "runtime" / "venv" / "Scripts" / "pythonw.exe"
    return str(f if f.exists() else Path(sys.executable).with_name("pythonw.exe"))


def exe_ok() -> bool:
    """AI-Office.exe на месте и запускается (антивирус мог его убрать или запретить). Нет — ярлыки ведут на pythonw, как раньше."""
    if not EXE.exists():
        return False
    try:
        return subprocess.run([str(EXE), "-c", "import sys; sys.exit(7)"], cwd=str(BASE), timeout=40, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, creationflags=0x08000000).returncode == 7
    except (OSError, subprocess.SubprocessError):
        return False


def rename(f: Path, exe: bool) -> Path:
    """Ярлык со старым именем → «AI-Office». Закреплённые на панели задач не переименовываем: Windows помнит их по имени файла."""
    if f.stem.lower() not in (TITLE.lower(), "ші-офіс") or "user pinned" in str(f).lower():
        return f
    if f.parent == BASE and exe:                  # рядом лежит сама AI-Office.exe — второй такой же значок только путает
        f.unlink(missing_ok=True)
        return f
    new = f.with_name(LINK + f.suffix)
    try:
        if new.exists():
            f.unlink()
        else:
            f.replace(new)
        return new
    except OSError:
        return f


def refresh_links() -> int:
    """Один раз на каждый новый знак. Возвращает, сколько ярлыков обновлено."""
    icon = icon_copy()
    want = f"v4 {icon.name}" + (" exe" if EXE.exists() else "")
    was = MARK.read_text(encoding="utf-8", errors="replace").strip() if MARK.exists() else ""
    if was == want:
        return 0
    ours = (str(EXE) if exe_ok() else _pythonw(), str(BASE / "launcher.pyw"))
    ctypes.windll.ole32.CoInitialize(None)
    done, note = [], ctypes.windll.shell32.SHChangeNotify
    note.argtypes = (ctypes.c_long, ctypes.c_uint, P, P)
    try:
        for f in links():
            try:
                if fix_link(f, str(icon), ours):
                    new = rename(f, ours[0] == str(EXE))
                    done.append(new)
                    if new != f:
                        note(0x00000004, 0x1005, ctypes.cast(ctypes.c_wchar_p(str(f)), P), None)      # старого имени больше нет
            except OSError:
                pass
        menu = _folder(0x02)
        if not was and menu and not any(menu in f.parents for f in done):      # без ярлыка в «Пуске» закрепился бы Python
            f = menu / f"{LINK}.lnk"
            if not f.exists() and fix_link(f, str(icon), ours, create=True):
                done.append(f)
        for f in done:
            note(0x00002000, 0x1005, ctypes.cast(ctypes.c_wchar_p(str(f)), P), None)      # этот ярлык изменился
        note(0x08000000, 0x1000, None, None)                                              # перечитать значки
    finally:
        ctypes.windll.ole32.CoUninitialize()
    MARK.write_text(want, encoding="utf-8")
    return len(done)


def _is_ours(hwnd) -> bool:
    """Окно с таким же заголовком бывает и у Проводника (папка «ИИ-офис») — берём только окно нашей программы."""
    k, pid = ctypes.windll.kernel32, U()
    ctypes.windll.user32.GetWindowThreadProcessId(P(hwnd), ctypes.byref(pid))
    if pid.value == os.getpid():
        return True
    k.OpenProcess.restype = P
    h = k.OpenProcess(0x1000, False, pid.value)
    if not h:
        return False
    b, n = ctypes.create_unicode_buffer(1024), U(1024)
    ok = k.QueryFullProcessImageNameW(P(h), 0, b, ctypes.byref(n))
    k.CloseHandle(P(h))
    return bool(ok) and b.value.lower().startswith(str(BASE).lower())


def window(title: str = TITLE):
    u, got = ctypes.windll.user32, []
    u.FindWindowW.restype = P
    h = u.FindWindowW(None, title)
    if h and _is_ours(h):
        return h
    b = ctypes.create_unicode_buffer(256)                    # первым нашлось чужое окно с тем же именем — смотрим все

    def each(w, _):
        if u.GetWindowTextW(P(w), b, 256) and b.value == title and _is_ours(w):
            got.append(w)
        return 0 if got else 1
    u.EnumWindows(ctypes.WINFUNCTYPE(I, P, P)(each), None)
    return got[0] if got else None


def set_window_icon(hwnd) -> bool:
    u = ctypes.windll.user32
    u.LoadImageW.restype, u.LoadImageW.argtypes = P, (P, W, ctypes.c_uint, I, I, ctypes.c_uint)
    u.SendMessageTimeoutW.argtypes = (P, ctypes.c_uint, P, P, ctypes.c_uint, ctypes.c_uint, P)
    ok = False
    for kind, size in ((1, 256), (0, 32)):
        ic = u.LoadImageW(None, str(BASE / "logo.ico"), 1, size, size, 0x10)
        if ic:
            ok = bool(u.SendMessageTimeoutW(hwnd, 0x80, kind, ic, 2, 3000, None)) or ok
    return ok


def refresh(log=None):
    """После обновления офиса: новый знак на ярлыках и в уже открытом окне. Мешать запуску офиса не должно ничем."""
    if os.name != "nt" or not (BASE / "logo.ico").exists():
        return
    try:
        if n := refresh_links():
            if log:
                log(f"обновил знак офиса на ярлыках: {n}")
    except Exception as e:
        if log:
            log(f"знак на ярлыках не обновился: {type(e).__name__}: {str(e)[:120]}")
    try:
        if h := window():
            set_window_icon(h)
    except Exception:
        pass
