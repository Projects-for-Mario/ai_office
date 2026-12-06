"""Скачивает материалы рекламной кампании с Google Диска (публичная ссылка) и распаковывает, если это архив."""
import re, sys, zipfile, urllib.request, http.cookiejar
from pathlib import Path

fid, out = sys.argv[1], Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
cj = http.cookiejar.CookieJar()
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
op.addheaders = [("User-Agent", "Mozilla/5.0")]

def get(url):
    return op.open(url, timeout=300)

r = get(f"https://drive.google.com/uc?export=download&id={fid}")
cd = r.headers.get("Content-Disposition", "")
if "attachment" not in cd:          # большой файл: страница «не удалось проверить на вирусы» — берём ссылку из формы
    html = r.read().decode("utf-8", "replace")
    m = re.search(r'action="([^"]+)"', html)
    params = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', html))
    if not m:
        print("NO_FORM", html[:300]); sys.exit(1)
    url = m.group(1).replace("&amp;", "&") + "?" + "&".join(f"{k}={v}" for k, v in params.items())
    r = get(url)
    cd = r.headers.get("Content-Disposition", "")
name = re.search(r"filename\*=UTF-8''([^;]+)", cd) or re.search(r'filename="([^"]+)"', cd)
name = urllib.request.unquote(name.group(1)) if name else f"{fid}.bin"
dst = out / name
with open(dst, "wb") as f:
    while True:
        b = r.read(1 << 20)
        if not b:
            break
        f.write(b)
print("SAVED", dst, dst.stat().st_size)
if zipfile.is_zipfile(dst):
    with zipfile.ZipFile(dst) as z:
        z.extractall(out)
        for n in z.namelist():
            print("FILE", n)
