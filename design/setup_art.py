"""Второй шаг после setup_art.js: png → bmp для установщика, значки ico/png для офиса, телефона и сервера."""
import base64
import sys
from pathlib import Path

from PIL import Image

SRC, ROOT = Path(sys.argv[1]), Path(__file__).resolve().parent.parent
for f in SRC.glob("ui_*.png"):
    Image.open(f).convert("RGB").save(ROOT / "design" / "setup_ui" / f"{f.stem[3:]}.bmp")
for kind, outs in (("app", ("logo.ico", "office.ico")), ("setup", ("setup.ico",))):
    im = [Image.open(SRC / f"ic_{kind}_{n}.png").convert("RGBA") for n in (256, 128, 64, 48, 40, 32, 24, 20, 16)]
    for o in outs:
        im[0].save(ROOT / o, sizes=[i.size for i in im], append_images=im[1:])
Image.open(SRC / "ic_app_256.png").save(ROOT / "office_icon.png", optimize=True)
Image.open(SRC / "ic_phone_512.png").convert("RGB").save(ROOT / "phone_icon.png", optimize=True)
small = Image.new("RGB", (138, 138), "#0e0e10")
big = Image.open(SRC / "ic_app_256.png").convert("RGBA").resize((110, 110), Image.LANCZOS)
small.paste(big, (14, 14), big)
small.save(ROOT / "wizard_small.bmp")
p192 = SRC / "p192.png"
Image.open(SRC / "ic_phone_192.png").convert("RGB").save(p192, optimize=True)
(ROOT / "license_server" / "src" / "icon.js").write_text(
    "// значок ИИ-офиса (phone_icon.png, 192 px) для экрана телефона\n"
    f'export const PHONE_ICON = "{base64.b64encode(p192.read_bytes()).decode()}";\n', encoding="utf-8")
