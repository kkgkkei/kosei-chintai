#!/usr/bin/env python3
"""各物件の元ページを1回だけ取得し、写真を最大5枚（1枚目は既存写真）にそろえる。

- data/catalog.json の物件のうち、data/gallery.json にまだ記録がないURLだけを処理する。
- 取得は curl で1ページずつ、間隔をあけて行う。ログインやブロック回避はしない。
- 追加写真は gallery/ に 480px 幅の JPEG で保存し、data/gallery.json に URL をキーとして記録する。
  （sync-data.sh は data/catalog.json と photos/ しか触らないので、ここに置けば毎日の同期で消えない）
使い方: python3 fetch-gallery.py [--limit N] [--delay 1.5]
"""
import argparse, hashlib, html, io, json, os, re, subprocess, sys, time, warnings
warnings.filterwarnings("ignore", category=DeprecationWarning)
from datetime import date
from urllib.parse import urljoin, urlparse, parse_qs

try:
    from PIL import Image, ImageStat
except ImportError:
    print("Pillow がないため写真集めをスキップします", file=sys.stderr)
    sys.exit(0)

os.chdir(os.path.dirname(os.path.abspath(__file__)))
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
MAX_TOTAL = 5      # 既存写真を含めた最大枚数
WIDTH = 480
GDIR = "gallery"
GJSON = "data/gallery.json"


def curl(url, binary=False, timeout=30):
    p = subprocess.run(["curl", "-sL", "--compressed", "-m", str(timeout), "-A", UA,
                        "-H", "Accept-Language: ja-JP,ja;q=0.9", "-w", "\n%{http_code}", "-o", "-", url],
                       capture_output=True)
    body = p.stdout
    i = body.rfind(b"\n")
    code = body[i + 1:].decode(errors="ignore").strip()
    body = body[:i]
    return (int(code) if code.isdigit() else 0), (body if binary else body.decode("utf-8", errors="ignore"))


def all_urls(page, base):
    """ページ内の画像URLを出てくる順に（重複なし）"""
    out, seen = [], set()
    for m in re.finditer(r'(?:src|data-src|data-lazy|data-original|href|content|srcset)\s*=\s*["\']([^"\']+?\.(?:jpe?g|png|webp)(?:\?[^"\']*)?)["\']', page, re.I):
        u = html.unescape(m.group(1).split(" ")[0])
        if u.startswith("<") or "php" in u:
            continue
        u = urljoin(base, u)
        if u not in seen:
            seen.add(u); out.append(u)
    return out


def og_image(page):
    m = re.search(r'og:image["\']\s+content=["\']([^"\']+)', page)
    return html.unescape(m.group(1)) if m else ""


def pick_goodroom(page, url):
    rid = url.rstrip("/").split("/")[-1]
    res = []
    for u in all_urls(page, url):
        if f"/rental_room_coverage/{rid}/" in u and not re.search(r"\.png/", u):
            res.append(u)
    return res


def pick_garage(page, url):
    og = og_image(page)
    ogpath = urlparse(og).path if og else ""
    name = re.sub(r"\.(jpe?g|png|webp)$", "", os.path.basename(ogpath), flags=re.I)
    if re.search(r"[-_＿]\d+$", name):
        stem = re.sub(r"\d+$", "", name)
    else:
        stem = name[:-2] if len(name) > 4 else name
    odir = os.path.dirname(ogpath)
    res = []
    for u in all_urls(page, url):
        b = os.path.basename(urlparse(u).path)
        if "/wp-content/uploads/" in u and stem and os.path.dirname(urlparse(u).path) == odir and b.startswith(stem) and re.search(r"\.jpe?g$", b, re.I):
            res.append(u.split("?")[0])
    return res


def pick_rtokyo(page, url):
    n = parse_qs(urlparse(url).query).get("n", [""])[0]
    og = og_image(page)
    ogp = os.path.basename(urlparse(og).path).split("_")[0] if og else ""
    ok = {n, ogp} - {""}
    res = []
    for u in all_urls(page, url):
        b = os.path.basename(urlparse(u).path)
        if "/tokyo/estate/" in u and b.endswith("_ORIG.jpg") and b.split("_")[0] in ok:
            res.append(u)
    return res


def pick_reism(page, url):
    res = []
    for m in re.finditer(r'data-src=["\']([^"\']+/wp-content/uploads/[^"\']+\.jpe?g)["\']', page, re.I):
        res.append(html.unescape(m.group(1)))
    return res


def pick_rstore(page, url):
    og = og_image(page)
    m = re.search(r"/building/(\d+)/", og or "")
    res = []
    for u in all_urls(page, url):
        if m and f"/building/{m.group(1)}/" in u and "_size6." in u:
            res.append(u.split("?")[0])
    return res


def pick_renodept(page, url):
    """リノベ百貨店: images/sell/<ID>_<n>.jpg（n>=2）。_1 は図面・間取り図なので除く。sell_trim と他物件（_b）は対象外"""
    og = og_image(page)
    m = re.search(r"/images/sell/([A-Za-z]?\d+)_\d+\.\w+", og or "")
    pid = m.group(1) if m else ""
    if not pid:
        m = re.search(r"/images/sell(?:_trim)?/([A-Za-z]?\d+)_\d+", page)
        pid = m.group(1) if m else ""
    res = []
    for u in all_urls(page, url):
        mm = re.search(r"/images/sell/([A-Za-z]?\d+)_(\d+)\.jpe?g$", urlparse(u).path, re.I)
        if mm and pid and mm.group(1) == pid and int(mm.group(2)) >= 2:
            res.append(u.split("?")[0])
    return res


def pick_tokyostyle(page, url):
    """東京スタイルCC: wp-content/uploads/YYYY/MM/<code>-N.jpg。face/（キャラ画像）と -120x120（関連記事）は除く"""
    res = []
    for u in all_urls(page, url):
        path = urlparse(u).path
        if "/wp-content/uploads/face/" in path or re.search(r"-120x120\.", path):
            continue
        if re.search(r"/wp-content/uploads/\d{4}/\d{2}/[^/]+\.jpe?g$", path, re.I):
            res.append(u.split("?")[0])
    return res


def pick_joy(page, url):
    """ジョイライフスタイル: wp/images/<code>_*.jpg。150x150 サムネ、間取り図（lmsbp、*_p.jpg）は除く"""
    res = []
    for u in all_urls(page, url):
        path = urlparse(u).path
        b = os.path.basename(path)
        if "/wp/images/" not in path or not re.search(r"\.jpe?g$", b, re.I):
            continue
        if re.search(r"-150x150\.", b) or "lmsbp" in b.lower() or re.search(r"_p(-\d+x\d+)?\.jpe?g$", b, re.I):
            continue
        if not re.search(r"_\w+", b):
            continue
        res.append(urljoin(url, u.split("?")[0]).replace("http://", "https://"))
    return res


def pick_tpo(page, url):
    """TPO: /rentroom/<id>/ の .r-detail-images 内の img だけ"""
    if "/rentroom/" not in urlparse(url).path:
        return []
    i = page.find('class="r-detail-images')
    if i < 0:
        return []
    seg = page[i:]
    j = seg.find("</ul>")
    if j > 0:
        seg = seg[:j]
    res, seen = [], set()
    for m in re.finditer(r'<img[^>]+src=["\']([^"\']+)["\']', seg, re.I):
        u = urljoin(url, html.unescape(m.group(1)))
        if re.search(r"\.(jpe?g|png|webp)(\?|$)", u, re.I) and u not in seen:
            seen.add(u); res.append(u)
    return res


def pick_tato(page, url):
    """TATO DESIGN: detail.html?houseno=<id> の写真スライダー div.slide の background-image。
    間取り図（class に layoutSlide）、thum_ サムネイル、他物件（SIMILAR）の写真は除く"""
    hid = parse_qs(urlparse(url).query).get("houseno", [""])[0]
    res = []
    for m in re.finditer(r'<div class="slide([^"]*)"[^>]*style="background-image:\s*url\(([^)]+)\)', page):
        if "layoutSlide" in m.group(1):
            continue
        u = urljoin(url, html.unescape(m.group(2).strip("'\" ")))
        path = urlparse(u).path
        b = os.path.basename(path)
        if hid and f"/room/img/up/{hid}/" not in path:
            continue
        if b.startswith("thum_") or not re.search(r"\.jpe?g$", b, re.I):
            continue
        res.append(u)
    return res


def pick_cocohouse(page, url):
    """COCO-HOUSE（ココハウス）: /photo/<id>.jpeg と /photo/<id>_N.jpeg（本体スライダー、data-lazy）。
    _thum / _s / _on の小画像、photo_housing（スタッフ等）、他物件の写真は除く"""
    pid = parse_qs(urlparse(url).query).get("id", [""])[0]
    res = []
    for m in re.finditer(r'(?:src|data-lazy|data-src|content)\s*=\s*["\']([^"\']*?/photo/[^"\']+?\.(?:jpe?g|png|webp)(?:\?[^"\']*)?)["\']', page, re.I):
        u = urljoin(url, html.unescape(m.group(1)))
        b = os.path.basename(urlparse(u).path)
        mm = re.match(r"(\d+)(?:_(\d+))?\.(?:jpe?g|png|webp)$", b, re.I)
        if not mm or (pid and mm.group(1) != pid):
            continue
        res.append(u.split("?")[0])
    return res


PICKERS = {"goodroom": pick_goodroom, "ガレージ賃貸": pick_garage, "東京R不動産": pick_rtokyo,
           "REISM": pick_reism, "R-STORE": pick_rstore,
           "リノベ百貨店": pick_renodept, "東京スタイルCC": pick_tokyostyle,
           "ジョイライフスタイル": pick_joy, "TPO": pick_tpo,
           "TATO DESIGN": pick_tato, "COCO-HOUSE": pick_cocohouse}


def norm_key(u):
    """同じ写真のサイズ違いを同一とみなすためのキー"""
    p = urlparse(u).path
    p = re.sub(r"-\d+x\d+(?=\.\w+$)", "", p)
    p = re.sub(r"_(size\d|ORIG|square|top)(?=\.\w+$)", "", p)
    m = re.search(r"/([0-9a-f]{8}-[0-9a-f-]{27,})\.", p)
    return m.group(1) if m else p


def dhash(im):
    g = im.convert("L").resize((9, 8))
    px = list(g.getdata())
    return sum(1 << i for i in range(64) if px[(i // 8) * 9 + i % 8] > px[(i // 8) * 9 + i % 8 + 1])


def looks_like_plan(im):
    """間取り図・地図など（白っぽく彩度が低い画像）を除く"""
    sm = im.convert("RGB").resize((64, 48))
    px = list(sm.getdata())
    white = sum(1 for r, g, b in px if r > 225 and g > 225 and b > 225) / len(px)
    sat = ImageStat.Stat(sm.convert("HSV")).mean[1]
    return white > 0.55 and sat < 40


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--delay", type=float, default=1.5)
    args = ap.parse_args()

    cat = json.load(open("data/catalog.json"))
    gal = json.load(open(GJSON)) if os.path.exists(GJSON) else {}
    os.makedirs(GDIR, exist_ok=True)
    todo = [x for x in cat.get("listings", []) if x.get("url") and x["url"] not in gal]
    if args.limit:
        todo = todo[: args.limit]
    print(f"写真集め: 未処理 {len(todo)} 件")
    stats = {}
    for idx, item in enumerate(todo):
        url, site = item["url"], item.get("site", "")
        pick = PICKERS.get(site)
        thumb = os.path.basename(str(item.get("image_thumb") or "")) or hashlib.md5(url.encode()).hexdigest()[:12] + ".jpg"
        base_id = os.path.splitext(thumb)[0]
        entry = {"images": [], "checked": date.today().isoformat()}
        if not pick:
            entry["status"] = "unsupported-site"
        else:
            if idx:
                time.sleep(args.delay)
            code, page = curl(url)
            if code == 0:
                print("  通信エラーのため次回に回します:", url); continue
            low = page.lower()
            if code >= 400:
                entry["status"] = f"http-{code}"
            elif (not og_image(page)) and ("captcha" in low or "access denied" in low):
                entry["status"] = "blocked"
            else:
                cands = pick(page, url)
                main_src = str(item.get("image_src") or "")
                seen = {norm_key(main_src)} if main_src else set()
                hashes = []
                try:
                    with Image.open(os.path.join("photos", thumb)) as im0:
                        hashes.append(dhash(im0))
                except Exception:
                    pass
                for u in cands:
                    if len(entry["images"]) >= MAX_TOTAL - 1:
                        break
                    k = norm_key(u)
                    if k in seen:
                        continue
                    seen.add(k)
                    c2, data = curl(u, binary=True)
                    if c2 != 200 or len(data) < 3000:
                        continue
                    try:
                        im = Image.open(io.BytesIO(data)); im.load()
                    except Exception:
                        continue
                    if im.width < 300 or im.height < 200 or looks_like_plan(im):
                        continue
                    h = dhash(im)
                    if any(bin(h ^ o).count("1") <= 6 for o in hashes):
                        continue
                    hashes.append(h)
                    im = im.convert("RGB")
                    if im.width > WIDTH:
                        im = im.resize((WIDTH, max(1, round(im.height * WIDTH / im.width))), Image.LANCZOS)
                    name = f"{GDIR}/{base_id}-{len(entry['images']) + 2}.jpg"
                    im.save(name, "JPEG", quality=75, optimize=True, progressive=True)
                    entry["images"].append(name)
                entry["status"] = "ok" if entry["images"] else ("no-extra-photos" if cands else "no-photos-found")
        gal[url] = entry
        stats[entry["status"]] = stats.get(entry["status"], 0) + 1
        if (idx + 1) % 10 == 0:
            json.dump(gal, open(GJSON, "w"), ensure_ascii=False, indent=1)
            print(f"  {idx + 1}/{len(todo)} {stats}")
    json.dump(gal, open(GJSON, "w"), ensure_ascii=False, indent=1)
    print("写真集め 完了:", stats)


if __name__ == "__main__":
    main()
