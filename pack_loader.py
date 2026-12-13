"""Загрузчик зашифрованного пакета ролей и навыков (pk/bundle.bin).

Пакет лежит в поставке зашифрованным: по папке не видно ни имён ролей, ни файлов навыков.
Расшифровка только в памяти, на диск ничего не пишется. Формат:
  MAGIC(5) | nonce(16) | tag(32) | шифртекст
Шифртекст = zlib(json) XOR SHAKE-256(key || nonce); tag = HMAC-SHA256(key, nonce || шифртекст).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import zlib
from pathlib import Path

_MAGIC = b"AIPK1"
_HERE = Path(__file__).resolve().parent
_BUNDLE = _HERE / "pk" / "bundle.bin"
_CACHE: dict | None = None


_KEYS_CACHE = _HERE / "pk" / "keys.bin"      # доп. ключи бандла с сервера лицензий (DPAPI-шифрованы)


def _key() -> bytes:
    from pack_key import KEY_HEX
    return bytes.fromhex(KEY_HEX)


def _extra_keys() -> list[bytes]:
    """Ключи, полученные от сервера лицензий (для ротации ключа бандла). Нет файла/не читается — пусто."""
    try:
        if not _KEYS_CACHE.exists():
            return []
        text = _KEYS_CACHE.read_text(encoding="utf-8").strip()
        try:
            import secure
            if text.startswith(getattr(secure, "PREFIX", "dpapi:")):
                text = secure.dec(text)
        except Exception:
            pass
        out = []
        for line in text.splitlines():
            line = line.strip()
            if re.fullmatch(r"[0-9a-fA-F]{32,}", line):
                out.append(bytes.fromhex(line))
        return out
    except Exception:
        return []


def _keys() -> list[bytes]:
    """Все ключи-кандидаты: сначала встроенный, затем выданные сервером. Порядок не важен — проверяем по HMAC."""
    keys, seen = [], set()
    for k in [_key()] + _extra_keys():
        if k not in seen:
            seen.add(k)
            keys.append(k)
    return keys


def _keystream(key: bytes, nonce: bytes, n: int) -> bytes:
    return hashlib.shake_256(key + nonce).digest(n)


def pack(files: dict[str, bytes], key: bytes | None = None) -> bytes:
    """Упаковывает {путь: байты} в зашифрованный пакет."""
    key = key or _key()
    raw = zlib.compress(json.dumps({p: b.hex() for p, b in files.items()}, ensure_ascii=False).encode("utf-8"), 9)
    nonce = hashlib.sha256(raw + key).digest()[:16]
    ks = _keystream(key, nonce, len(raw))
    ct = bytes(a ^ b for a, b in zip(raw, ks))
    tag = hmac.new(key, nonce + ct, hashlib.sha256).digest()
    return _MAGIC + nonce + tag + ct


def unpack(blob: bytes, key: bytes | None = None) -> dict[str, bytes]:
    if not blob.startswith(_MAGIC):
        raise ValueError("не пакет ИИ-офиса")
    nonce, tag, ct = blob[5:21], blob[21:53], blob[53:]
    # перебираем ключи-кандидаты (встроенный + выданные сервером) — подходит тот, чей HMAC совпал
    for k in ([key] if key else _keys()):
        if hmac.compare_digest(tag, hmac.new(k, nonce + ct, hashlib.sha256).digest()):
            key = k
            break
    else:
        raise ValueError("пакет повреждён или ключ не тот")
    ks = _keystream(key, nonce, len(ct))
    raw = zlib.decompress(bytes(a ^ b for a, b in zip(ct, ks)))
    return {p: bytes.fromhex(h) for p, h in json.loads(raw.decode("utf-8")).items()}


def load() -> dict[str, bytes]:
    """Все файлы пакета (кэшируется в памяти процесса). Если пакета нет — пустой словарь."""
    global _CACHE
    if _CACHE is None:
        try:
            _CACHE = unpack(_BUNDLE.read_bytes()) if _BUNDLE.exists() else {}
        except Exception:
            _CACHE = {}
    return _CACHE


def get(path: str) -> bytes | None:
    return load().get(path)


def names(prefix: str) -> list[str]:
    return sorted(p for p in load() if p.startswith(prefix))
