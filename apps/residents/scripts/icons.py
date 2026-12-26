"""App icons for the native projects from platform/web/resident/icon-512.png (the Opcare "Op" mark), with Pillow:
Android launcher icons (legacy and adaptive foreground) at each density, and the iOS 1024 px App Store icon.
Run after `npx cap add android|ios`:  python3 scripts/icons.py android|ios"""
import pathlib
import sys

from PIL import Image

APP = pathlib.Path(__file__).resolve().parents[1]
SRC = APP.parents[1] / "platform" / "web" / "resident" / "icon-512.png"
NAVY = (11, 31, 77, 255)


def square(size: int, pad: float = 0.0) -> Image.Image:
    src = Image.open(SRC).convert("RGBA")
    inner = int(size * (1 - 2 * pad))
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0) if pad else NAVY)
    im.alpha_composite(src.resize((inner, inner), Image.LANCZOS), ((size - inner) // 2, (size - inner) // 2))
    return im


def android():
    res = APP / "android" / "app" / "src" / "main" / "res"
    for d, px in {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}.items():
        folder = res / f"mipmap-{d}"
        folder.mkdir(parents=True, exist_ok=True)
        square(px).save(folder / "ic_launcher.png")
        square(px).save(folder / "ic_launcher_round.png")
        square(int(px * 108 / 48), pad=0.2).save(folder / "ic_launcher_foreground.png")   # adaptive: 108 dp canvas, safe zone inside
    bg = res / "values" / "ic_launcher_background.xml"
    bg.parent.mkdir(parents=True, exist_ok=True)
    bg.write_text('<?xml version="1.0" encoding="utf-8"?>\n<resources>\n    <color name="ic_launcher_background">#0B1F4D</color>\n</resources>\n')
    print("android icons written")


def ios():
    folder = APP / "ios" / "App" / "App" / "Assets.xcassets" / "AppIcon.appiconset"
    folder.mkdir(parents=True, exist_ok=True)
    square(1024).convert("RGB").save(folder / "AppIcon-512@2x.png")       # the App Store icon: no transparency
    print("ios icon written")


if __name__ == "__main__":
    {"android": android, "ios": ios}[sys.argv[1]]()
