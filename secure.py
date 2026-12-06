"""Шифрование секретов офиса средствами Windows (DPAPI).

Значение шифруется ключом учётной записи Windows этого пользователя на этом ПК: скопированный на другой ПК
или под другую учётку settings.txt / файл ключа расшифровать нельзя. В файле хранится как  dpapi:<base64>.
На не-Windows (разработка) значения хранятся как есть.
"""
import base64
import os

PREFIX = "dpapi:"
_ENTROPY = b"ai-office/v1"
IS_WIN = os.name == "nt"

if IS_WIN:
    import ctypes
    from ctypes import wintypes

    class _BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32

    def _blob(b: bytes) -> _BLOB:
        buf = ctypes.create_string_buffer(b, len(b))
        return _BLOB(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    def _take(out: _BLOB) -> bytes:
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(out.pbData)

    def protect_bytes(data: bytes) -> bytes:
        inp, ent, out = _blob(data), _blob(_ENTROPY), _BLOB()
        if not _crypt32.CryptProtectData(ctypes.byref(inp), "ai-office", ctypes.byref(ent), None, None, 0x1, ctypes.byref(out)):
            raise OSError("CryptProtectData не сработал")
        return _take(out)

    def unprotect_bytes(data: bytes) -> bytes:
        inp, ent, out = _blob(data), _blob(_ENTROPY), _BLOB()
        if not _crypt32.CryptUnprotectData(ctypes.byref(inp), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out)):
            raise OSError("CryptUnprotectData не сработал (другой ПК или другая учётная запись Windows?)")
        return _take(out)
else:
    def protect_bytes(data: bytes) -> bytes:
        return data

    def unprotect_bytes(data: bytes) -> bytes:
        return data


def enc(value: str) -> str:
    if not value or value.startswith(PREFIX) or not IS_WIN:
        return value
    return PREFIX + base64.b64encode(protect_bytes(value.encode("utf-8"))).decode("ascii")


def dec(value: str) -> str:
    if not value or not value.startswith(PREFIX):
        return value
    try:
        return unprotect_bytes(base64.b64decode(value[len(PREFIX):])).decode("utf-8")
    except Exception:
        return ""          # чужой ПК / учётка — секрет недоступен, офис попросит ввести заново
