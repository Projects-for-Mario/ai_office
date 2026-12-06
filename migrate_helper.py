"""Переезд офисных папок в F:\\ai_office — запускается офисом и работает, когда офис уже закрыт
(офис сам может работать из папки агента, поэтому переносить «на ходу» нельзя).
python migrate_helper.py <plan.json>
plan: {"base", "office_pid", "moves": [[старый, новый], ...], "extra": [[старый, новый], ...] (уже перенесённые — только пути),
       "old_dirs": [[папка, куда]], "restart": [python, "office.py"]}"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

NOWIN = 0x08000000 if os.name == "nt" else 0
plan = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
BASE = Path(plan["base"])
LOGF = BASE / "migrate_log.json"
LOG = []


def log(m):
    LOG.append(time.strftime("%H:%M:%S ") + m)
    LOGF.write_text(json.dumps(LOG, ensure_ascii=False, indent=1), encoding="utf-8")
    with open(BASE / "office.log", "a", encoding="utf-8") as f:
        f.write(time.strftime("%d.%m %H:%M:%S  ") + "📦 переезд: " + m + "\n")


def alive(pid):
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, creationflags=NOWIN, errors="replace")
    return str(pid) in (r.stdout or "")


def kill_in(folder):
    if os.name != "nt":
        return
    f = folder.replace("'", "''").lower()
    ps = (f"Get-CimInstance Win32_Process | Where-Object {{ $_.CommandLine -and $_.ProcessId -ne {os.getpid()} -and "
          f"$_.CommandLine.ToLower().Contains('{f}') }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=120, creationflags=NOWIN)


def forms(old, new):
    out = []
    for o, n in ((old, new), (old.replace("\\", "/"), new.replace("\\", "/")),
                 (old.replace("\\", "\\\\"), new.replace("\\", "\\\\"))):
        out.append((o, n))
        if o[:1].isalpha() and o[1:2] == ":":
            out.append((o[0].swapcase() + o[1:], n))
    return out


def rewrite_text(f: Path, fm):
    try:
        raw = f.read_bytes()
        if len(raw) > 5_000_000:
            return 0
        bom = raw.startswith(b"\xef\xbb\xbf")
        t = raw.decode("utf-8-sig")
    except Exception:
        return 0
    n = sum(t.count(o) for o, _ in fm)
    if n:
        for o, nn in fm:
            t = t.replace(o, nn)
        f.write_bytes((b"\xef\xbb\xbf" if bom else b"") + t.encode("utf-8"))
    return n


def rewrite_db(dbf: Path, fm):
    n = 0
    try:
        con = sqlite3.connect(dbf, timeout=60)
        for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            for c in [r[1] for r in con.execute(f'PRAGMA table_info("{t}")').fetchall()]:
                for o, nn in fm:
                    cur = con.execute(f'UPDATE "{t}" SET "{c}"=replace("{c}",?,?) WHERE typeof("{c}")=\'text\' AND instr("{c}",?)>0',
                                      (o, nn, o))
                    n += cur.rowcount or 0
        con.commit()
        con.close()
    except Exception as e:
        log(f"база {dbf}: {e}")
    return n


def main():
    log("жду, пока офис закроется…")
    for _ in range(120):
        if not alive(plan["office_pid"]):
            break
        time.sleep(1)
    time.sleep(3)
    done = list(plan.get("extra", []))
    for old, new in plan.get("moves", []):
        src, dst = Path(old), Path(new)
        if not src.exists():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            log(f"{dst} уже есть — {src} не трогаю")
            continue
        ok = False
        for k in range(40):
            kill_in(str(src))
            try:
                os.rename(src, dst)
                ok = True
                break
            except OSError as e:
                if k in (0, 10, 25):
                    log(f"{src.name}: занято ({e.strerror}) — жду и повторяю")
                time.sleep(10)
        if ok:
            done.append([old, new])
            log(f"✅ {src} → {dst}")
        else:
            log(f"⚠️ {src} не получилось перенести (открыт в другой программе?) — оставил на месте")
    for old, new in plan.get("old_dirs", []):
        try:
            if Path(old).exists():
                Path(new).parent.mkdir(parents=True, exist_ok=True)
                os.rename(old, new)
                log(f"✅ {old} → {new}")
        except OSError as e:
            log(f"{old}: {e.strerror} — оставил")
    if done:
        fm = [f for o, n in done for f in forms(o, n)]
        bk = BASE / "backups" / f"before_layout_{time.strftime('%Y%m%d_%H%M')}"
        bk.mkdir(parents=True, exist_ok=True)
        dbs = [BASE / "office.db"] + [Path(n) / "data" / "state.db" for o, n in done]
        for d in dbs:
            if d.exists():
                shutil.copy2(d, bk / f"{d.parent.parent.name}_{d.parent.name}_{d.name}")
        if (BASE / "agents.json").exists():
            shutil.copy2(BASE / "agents.json", bk / "agents.json")
        n_db = sum(rewrite_db(d, fm) for d in dbs if d.exists())
        skip = {"tts", "voices", "backups", "node_modules", "remotion_studio", "agents", "tools", "dist", "workshops",
                "_old", ".git", "__pycache__", "venv", ".venv", "_tools", "agency-agents"}
        files = []
        for root, dirs, fs in os.walk(BASE):
            if "Local State" in fs or "Preferences" in fs:
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if d not in skip and not d.startswith(("chrome", "Default", "Profile"))]
            files += [Path(root) / f for f in fs if f.lower().endswith((".json", ".txt", ".bat", ".cmd", ".ps1", ".toml", ".ini", ".cfg"))
                      and f != "migrate_log.json"]
        for o, n in done:
            nd = Path(n)
            files += [f for f in nd.glob("*") if f.suffix.lower() in (".txt", ".bat", ".cmd", ".toml", ".json", ".ini", ".cfg", ".env")]
            if (nd / "data").exists():
                files += list((nd / "data").glob("*.json"))
        n_f = sum(rewrite_text(f, fm) for f in files if f.is_file())
        log(f"пути обновлены: в базах {n_db}, в файлах {n_f}")
    left = [o for o, n in plan.get("moves", []) if Path(o).exists()]
    try:
        con = sqlite3.connect(BASE / "office.db", timeout=60)
        con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('layout_v1', ?)", ("partial" if left else "done",))
        con.commit()
        con.close()
    except Exception as e:
        log(f"отметка: {e}")
    # запускаем офис снова (питон тот же, что в start_office.bat — уже с новыми путями)
    py = "pythonw"
    bat = BASE / "start_office.bat"
    if bat.exists():
        for line in bat.read_text(encoding="utf-8", errors="replace").splitlines():
            if "if exist" in line.lower() and "pythonw.exe" in line.lower():
                p = line.split('"')[1] if '"' in line else ""
                if p and Path(p).exists():
                    py = p
    subprocess.Popen([py, "office.py", "--no-browser"], cwd=str(BASE), creationflags=(0x00000008 | NOWIN) if os.name == "nt" else 0,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log("офис запущен снова" + (f"; не перенесены: {', '.join(left)}" if left else " — переезд завершён"))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"ошибка: {type(e).__name__}: {e}")
