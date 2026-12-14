#!/usr/bin/env bash
# data/catalog.json を元データからコピーし、写真を photos/ に約480px幅のJPEGで用意する。
# 使い方: ./sync-data.sh
set -euo pipefail
cd "$(dirname "$0")"

SRC_CATALOG="${SRC_CATALOG:-/workspace/property-digest/catalog.json}"
SRC_PHOTOS="${SRC_PHOTOS:-/workspace/property-digest-photos/thumbs}"
WIDTH="${WIDTH:-480}"

mkdir -p data photos
cp "$SRC_CATALOG" data/catalog.json

python3 - "$SRC_PHOTOS" "$WIDTH" <<'PY'
import json, os, shutil, sys
from PIL import Image

src_dir, width = sys.argv[1], int(sys.argv[2])
cat = json.load(open("data/catalog.json"))
listings = cat.get("listings", [])

def thumb_name(item):
    t = item.get("image_thumb")
    if isinstance(t, str) and t.strip():
        return os.path.basename(t.strip())
    img = item.get("image")
    if isinstance(img, str):
        img = img.strip()
        if img.startswith("asset:"):
            img = img[len("asset:"):]
            if img.startswith("p"):
                img = img[1:]
        if img:
            return os.path.basename(img)
    return None

made = copied = missing = have = 0
referenced = set()
for item in listings:
    name = thumb_name(item)
    if not name:
        missing += 1
        continue
    src = os.path.join(src_dir, name)
    if not os.path.isfile(src):
        missing += 1
        continue
    referenced.add(name)
    dst = os.path.join("photos", name)
    if os.path.exists(dst) and os.path.getmtime(dst) >= os.path.getmtime(src):
        have += 1
        continue
    with Image.open(src) as im:
        im.load()
        if im.format == "JPEG" and im.width <= width and im.mode == "RGB":
            shutil.copyfile(src, dst)
            copied += 1
        else:
            im = im.convert("RGB")
            if im.width > width:
                h = max(1, round(im.height * width / im.width))
                im = im.resize((width, h), Image.LANCZOS)
            im.save(dst, "JPEG", quality=72, optimize=True)
            made += 1

# 参照されなくなった写真を片付ける（全件の記録は元データ側に残る）
removed = 0
for f in os.listdir("photos"):
    if f.lower().endswith(".jpg") and f not in referenced:
        os.remove(os.path.join("photos", f))
        removed += 1

with_photo = sum(1 for i in listings if (n := thumb_name(i)) and n in referenced)
print(f"listings={len(listings)} with_photo={with_photo} without_photo={len(listings) - with_photo} "
      f"photos={len(referenced)} copied={copied} resized={made} unchanged={have} removed={removed}")
PY
