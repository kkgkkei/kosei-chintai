#!/usr/bin/env python3
"""各物件の元ページを1回だけ取得し、写真を最大5枚（1枚目は既存写真）にそろえる。

- data/catalog.json の物件のうち、data/gallery.json にまだ記録がないURLだけを処理する。
- 取得は curl で1ページずつ、間隔をあけて行う。ログインやブロック回避はしない。
- 追加写真は gallery/ に 480px 幅の JPEG で保存し、data/gallery.json に URL をキーとして記録する。
  （sync-data.sh は data/catalog.json と photos/ しか触らないので、ここに置けば毎日の同期で消えない）
- 間取り図: 同じページ取得のついでに、元ページが間取り図として出している画像を最大1枚だけ探し、
  gallery/<id>-plan.jpg に保存して data/gallery.json の該当エントリに "plan"（なければ null）と "plan_checked" を記録する。
  すでに "plan_checked" があるエントリは再取得しない。
使い方: python3 fetch-gallery.py [--limit N] [--delay 1.5]
        python3 fetch-gallery.py --plans-only [--plans-date YYYY-MM-DD] [--limit N]
          （--plans-only: 記録済みの物件のうち間取り図が未確認のものだけ、ページを1回ずつ取得して間取り図を足す。
            --plans-date を付けると、その掲載日の物件だけが対象）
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


PICKERS = {"goodroom": pick_goodroom, "ガレージ賃貸": pick_garage, "東京R不動産": pick_rtokyo,
           "REISM": pick_reism, "R-STORE": pick_rstore,
           "リノベ百貨店": pick_renodept, "東京スタイルCC": pick_tokyostyle,
           "ジョイライフスタイル": pick_joy, "TPO": pick_tpo,
           "TATO DESIGN": pick_tato}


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


# ============ 間取り図 ============
PLAN_WIDTH = 960  # 文字が読めるように写真（480px）より大きめに保存


def _abs(u, base):
    return urljoin(base, html.unescape(u.strip())).replace("http://", "https://")


def plan_rstore(page, url):
    m = re.search(r'<img[^>]+src=["\']([^"\']+)["\'][^>]*alt=["\']間取り図["\']', page)
    return [_abs(m.group(1), url)] if m else []


def plan_garage(page, url):
    m = re.search(r'<img[^>]+src=["\']([^"\']+)["\'][^>]*class=["\']floor_plan_map_img["\']', page)
    return [_abs(m.group(1), url)] if m else []


def plan_goodroom(page, url):
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)<\/script>', page, re.S)
    if not m:
        return []
    try:
        d = json.loads(m.group(1))
    except Exception:
        return []
    gal = d.get("props", {}).get("pageProps", {}).get("view", {}).get("gallery", [])
    return [_abs(g["src"], url) for g in gal if isinstance(g, dict) and g.get("floorPlan") is True and g.get("src")][:1]


def plan_renodept(page, url):
    """リノベ百貨店: alt="図面" または alt に「間取り図」を含む画像（ふつう <ID>_1）"""
    m = re.search(r'<img[^>]+src=["\']([^"\']+)["\'][^>]*alt=["\'](?:図面|[^"\']*間取り図[^"\']*)["\']', page)
    if not m:
        return []
    u = _abs(m.group(1), url)
    return [u] if "/images/sell/" in u else []


def plan_joy(page, url):
    """ジョイライフスタイル: 詳細欄の #second_img（title/alt に「間取り」）のリンク先が原寸の間取り図"""
    i = page.find('id="second_img"')
    if i < 0:
        return []
    seg = page[i:i + 800]
    m = re.search(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*title=["\'][^"\']*間取', seg)
    if not m:
        m = re.search(r'<a[^>]+href=["\']([^"\']+\.(?:jpe?g|png))["\']', seg, re.I)
    return [_abs(m.group(1), url)] if m else []


def plan_tpo(page, url):
    """TPO: alt が「…の間取り」の画像（本文中）。「間取り別の空室一覧」にある他の部屋の図（…の間取り図）は使わない"""
    for m in re.finditer(r'<img[^>]+>', page):
        t = m.group(0)
        alt = re.search(r'\salt=["\']([^"\']*)["\']', t)
        src = re.search(r'\ssrc=["\']([^"\']+)["\']', t)
        if alt and src and alt.group(1).strip().endswith("の間取り"):
            return [_abs(src.group(1), url)]
    return []


def plan_tato(page, url):
    hid = parse_qs(urlparse(url).query).get("houseno", [""])[0]
    for m in re.finditer(r'<div class="slide([^"]*)"[^>]*style="background-image:\s*url\(([^)]+)\)', page):
        if "layoutSlide" not in m.group(1):
            continue
        u = _abs(m.group(2).strip("'\""), url)
        if hid and f"/room/img/up/{hid}/" not in urlparse(u).path:
            continue
        if os.path.basename(urlparse(u).path).startswith("thum_"):
            continue
        return [u]
    return []


def plan_rtokyo(page, url):
    m = re.search(r'<img[^>]+class=["\'][^"\']*propertyInformationFloorImg[^"\']*["\'][^>]*src=["\']([^"\']+)["\']', page)
    if not m:
        m = re.search(r'<img[^>]+src=["\']([^"\']+)["\'][^>]*class=["\'][^"\']*propertyInformationFloorImg', page)
    return [_abs(m.group(1), url)] if m else []


def plan_reism(page, url):
    """REISM: 物件情報セクション（section_property-info）の画像が間取り図"""
    i = page.find("section_property-info")
    if i < 0:
        return []
    seg = page[i:i + 1500]
    m = re.search(r'<img[^>]+(?:data-src|src)=["\']([^"\']+\.(?:jpe?g|png|webp))["\']', seg, re.I)
    return [_abs(m.group(1), url)] if m else []


def plan_tokyostyle(page, url):
    """東京スタイルCC: 本文の最後（物件情報ボックス c_box の直前）の画像が間取り図。
    ファイル名が -0.jpg ならそれを優先し、候補は後ろから最大3枚返す（保存時に図面らしいか確かめる）"""
    j = page.find("c_box intitle")
    seg = page[:j] if j > 0 else page
    imgs = []
    for m in re.finditer(r'<img[^>]*\ssrc=["\'](https?://tokyo-style\.cc/wp-content/uploads/\d{4}/\d{2}/[^"\']+?\.(?:jpe?g|png))["\']', seg, re.I):
        u = m.group(1)
        if "/face/" not in u and u not in imgs:
            imgs.append(u)
    if not imgs:
        return []
    zero = [u for u in imgs if re.search(r"-0\.(?:jpe?g|png)$", u, re.I)]
    rest = [u for u in reversed(imgs) if u not in zero]
    return (zero[-1:] + rest)[:3]


PLAN_PICKERS = {"R-STORE": plan_rstore, "ガレージ賃貸": plan_garage, "goodroom": plan_goodroom,
                "リノベ百貨店": plan_renodept, "ジョイライフスタイル": plan_joy, "TPO": plan_tpo,
                "TATO DESIGN": plan_tato, "東京R不動産": plan_rtokyo, "REISM": plan_reism,
                "東京スタイルCC": plan_tokyostyle}


def is_drawing(im):
    """図面らしいか：明るい背景が多く、彩度が低い"""
    sm = im.convert("RGB").resize((64, 48))
    px = list(sm.getdata())
    light = sum(1 for r, g, b in px if r > 200 and g > 200 and b > 200) / len(px)
    sat = ImageStat.Stat(sm.convert("HSV")).mean[1]
    return light > 0.45 and sat < 70


def fetch_plan(site, page, url, base_id):
    """間取り図を1枚保存してパスを返す。なければ None"""
    pick = PLAN_PICKERS.get(site)
    if not pick:
        return None
    cands = pick(page, url)
    for n, u in enumerate(cands):
        time.sleep(0.5)
        c, data = curl(u, binary=True)
        if c != 200 or len(data) < 1500:
            continue
        try:
            im = Image.open(io.BytesIO(data)); im.load()
        except Exception:
            continue
        if im.width < 150 or im.height < 150:
            continue
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, "white"); bg.paste(im, mask=im.split()[-1]); im = bg
        else:
            im = im.convert("RGB")
        # 東京スタイルCCは印がないので、図面らしくない画像は飛ばして次の候補へ
        if site == "東京スタイルCC" and not is_drawing(im):
            continue
        if im.width > PLAN_WIDTH:
            im = im.resize((PLAN_WIDTH, max(1, round(im.height * PLAN_WIDTH / im.width))), Image.LANCZOS)
        name = f"{GDIR}/{base_id}-plan.jpg"
        im.save(name, "JPEG", quality=82, optimize=True, progressive=True)
        return name
    return None


def base_id_of(item):
    url = item["url"]
    thumb = os.path.basename(str(item.get("image_thumb") or "")) or hashlib.md5(url.encode()).hexdigest()[:12] + ".jpg"
    return os.path.splitext(thumb)[0]


def is_external_manual(site, url):
    """Threads の投稿など、写真・間取り図を手動で登録する物件かどうか"""
    host = urlparse(url or "").netloc.lower()
    return site == "Threads" or host == "threads.com" or host.endswith(".threads.com") or host == "threads.net" or host.endswith(".threads.net")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--delay", type=float, default=1.5)
    ap.add_argument("--plans-only", action="store_true")
    ap.add_argument("--plans-date", default="")
    args = ap.parse_args()

    if args.plans_only:
        plans_only(args)
        return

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
        if is_external_manual(site, url):
            # Threads など、手動で登録する物件。ページを取りに行かず、記録もここでは作らない
            # （記録がないまま残しておけば、あとで手動登録した内容を上書きしない）。
            continue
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
                try:
                    entry["plan"] = fetch_plan(site, page, url, base_id)
                except Exception as e:
                    print("  間取り図の取得でエラー:", url, e); entry["plan"] = None
                entry["plan_checked"] = date.today().isoformat()
        gal[url] = entry
        stats[entry["status"]] = stats.get(entry["status"], 0) + 1
        if (idx + 1) % 10 == 0:
            json.dump(gal, open(GJSON, "w"), ensure_ascii=False, indent=1)
            print(f"  {idx + 1}/{len(todo)} {stats}")
    json.dump(gal, open(GJSON, "w"), ensure_ascii=False, indent=1)
    print("写真集め 完了:", stats)


def plans_only(args):
    cat = json.load(open("data/catalog.json"))
    gal = json.load(open(GJSON))
    os.makedirs(GDIR, exist_ok=True)
    todo = []
    for x in cat.get("listings", []):
        url = x.get("url")
        if not url or url not in gal or "plan_checked" in gal[url]:
            continue
        if args.plans_date and x.get("date") != args.plans_date:
            continue
        if is_external_manual(x.get("site", ""), url):
            continue
        todo.append(x)
    if args.limit:
        todo = todo[: args.limit]
    print(f"間取り図: 未確認 {len(todo)} 件")
    got = 0
    for idx, item in enumerate(todo):
        url, site = item["url"], item.get("site", "")
        if idx:
            time.sleep(args.delay)
        code, page = curl(url)
        if code == 0 or code >= 400:
            print(f"  取得できず（HTTP {code}）次回に回します:", url); continue
        low = page.lower()
        if (not og_image(page)) and ("captcha" in low or "access denied" in low):
            print("  ブロックされているようなので次回に回します:", url); continue
        try:
            plan = fetch_plan(site, page, url, base_id_of(item))
        except Exception as e:
            print("  間取り図の取得でエラー:", url, e); continue
        gal[url]["plan"] = plan
        gal[url]["plan_checked"] = date.today().isoformat()
        got += bool(plan)
        print(f"  {site} {url} -> {plan or 'なし'}")
        if (idx + 1) % 10 == 0:
            json.dump(gal, open(GJSON, "w"), ensure_ascii=False, indent=1)
    json.dump(gal, open(GJSON, "w"), ensure_ascii=False, indent=1)
    print(f"間取り図 完了: {got}/{len(todo)} 件")


if __name__ == "__main__":
    main()
