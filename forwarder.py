#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
comment2tg - дурын сайтын сэтгэгдлийг Telegram суваг руу автоматаар дамжуулагч.

Хэрэглээ:
    python forwarder.py --add https://site.mn/post/123       # ШИНЭ САЙТ НЭМЭХ (линк өгөхөд л болно)
    python forwarder.py --inspect https://site.mn/post/123   # бүтцийг нь гараар судлах
    python forwarder.py --test-telegram                      # ботын холболт шалгах
    python forwarder.py --seed                               # одоо байгаа бүх сэтгэгдлийг "уншсан" гэж тэмдэглэх
    python forwarder.py --once --dry-run                     # илгээхгүйгээр туршиж үзэх
    python forwarder.py --once --limit 1                     # зөвхөн 1 сэтгэгдэл илгээх (тест)
    python forwarder.py --loop                               # тасралтгүй ажиллуулах

Сайтуудаа --add-ээр эсвэл sites.json дотор гараар нэмнэ. Энэ файлыг өөрчлөх шаардлагагүй.

Дэмждэг: энгийн HTML сэтгэгдэл (классгүй / Tailwind блок ч), WordPress REST API,
сэтгэгдлийн RSS суваг, <script> доторх JS/JSON (ikon.mn, JSON-LD, Next.js), тусдаа хаягаас
(AJAX) ачаалагддаг сэтгэгдэл, Disqus. Сайт бүтцээ өөрчилбөл сэтгэгдлийн хэсгийг өөрөө дахин таньна.
"""

import argparse
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

import requests
from requests.adapters import HTTPAdapter
from bs4 import BeautifulSoup

# Зарим сайт (жишээ нь coo.mn) XML маягтай хуудас өгдөг тул гарах анхааруулгыг далдална
try:
    import warnings
    from bs4 import XMLParsedAsHTMLWarning
    warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
except Exception:
    pass

# Windows консол дээр кирилл үсэг зөв гарахын тулд
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "sites.json")
STATE_DIR = os.path.join(BASE_DIR, "state")
MAX_STATE_KEYS = 20000          # state файл хэт томрохоос сэргийлнэ
TG_LIMIT = 4000                 # Telegram-ийн 4096 тэмдэгтийн хязгаараас доогуур

DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

# Зарим сүлжээнд (ялангуяа Монголын зарим ISP) api.telegram.org руу залгах нь
# тогтворгүй/хаалттай байдаг тул нэрээр болон шууд IP-гээр ээлжлэн олон удаа оролдоно.
TG_HOST = "api.telegram.org"
TG_FALLBACK_IPS = ["149.154.167.220", "149.154.167.221", "149.154.167.222"]
_TG_ENDPOINT = None                # ажилласан хаягийг санаж, дараагийн удаа шууд ашиглана

# Сэтгэгдлээс арилгах (эсвэл тэр сэтгэгдлийг алгасах) эможи. sites.json-оос уншина.
_EMOJI_LIST = []
_EMOJI_MODE = "strip"              # "strip" = эможиг арилгана, "skip" = сэтгэгдлийг илгээхгүй
VARIATION_SELECTOR = "\ufe0f"      # эможийн ард ордог үл үзэгдэх тэмдэгт

# Утасны дугаарын шүүлтүүр. Монгол утас = 8 орон, 6/7/8/9-өөр эхэлдэг.
# Эхний оронг 6-9 гэж шаардсанаар он (19xx/20xx), огноо, ихэнх үнийг андуурахгүй.
_PHONE_ON = False
_PHONE_MODE = "strip"              # "strip" = дугаарыг арилгана, "skip" = сэтгэгдлийг илгээхгүй
_PHONE_TARGET_RE = None            # тодорхой дугаарууд заасан бол зөвхөн тэдгээрийг таьна
PHONE_RE = re.compile(
    r"(?<![\d+])(?:"
    r"\+?976[\s\-.]?[6-9]\d{7}"                      # +976 99112233
    r"|[6-9]\d[\s\-.]\d{2}[\s\-.]\d{2}[\s\-.]\d{2}"   # 99 11 22 33
    r"|[6-9]\d{3}[\s\-.]\d{4}"                        # 9911-2233
    r"|[6-9]\d{7}"                                      # 99112233
    r")(?!\d)"
)


# ---------------------------------------------------------------- туслах хэрэгсэл

def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def load_config(path=None):
    global CONFIG_PATH
    path = path or CONFIG_PATH
    CONFIG_PATH = os.path.abspath(path)          # --add ижил файл руу бичихийн тулд
    if not os.path.exists(path):
        log("Тохиргооны файл олдсонгүй: %s" % path)
        sys.exit(1)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def state_file(site_name):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", site_name)
    return os.path.join(STATE_DIR, "%s.json" % safe)


def load_state(site_name):
    p = state_file(site_name)
    if not os.path.exists(p):
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(site_name, state):
    os.makedirs(STATE_DIR, exist_ok=True)
    if len(state) > MAX_STATE_KEYS:                       # хамгийн хуучныг нь хасна
        items = sorted(state.items(), key=lambda kv: kv[1])
        state = dict(items[-MAX_STATE_KEYS:])
    tmp = state_file(site_name) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=0)
    os.replace(tmp, state_file(site_name))
    return state


def counts_file(site_name):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", site_name)
    return os.path.join(STATE_DIR, "%s.counts.json" % safe)


def load_counts(site_name):
    """Мэдээ бүрийн сүүлд харсан сэтгэгдлийн тоо (нүүр хуудсан дээрх тоолуураас)."""
    p = counts_file(site_name)
    if not os.path.exists(p):
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_counts(site_name, counts):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = counts_file(site_name) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(counts, f, ensure_ascii=False, indent=0)
    os.replace(tmp, counts_file(site_name))


def sha(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def clean(text):
    if not text:
        return ""
    return re.sub(r"[ \t ]+", " ", text).strip()


def decode_body(r):
    """
    Хариуны кодчилолыг зөв тайлна. Өмнө нь зөвхөн таамаглалд (apparent_encoding) найддаг
    байсан тул богино кирилл хариуг буруу тайлж хог үсэг гаргах эрсдэлтэй байв.
    Дараалал: сервер зарласан charset -> <meta charset> -> UTF-8 -> таамаглал.
    """
    raw = r.content or b""
    enc = None
    m = re.search(r"charset=[\"']?([\w.:-]+)", r.headers.get("content-type", ""), re.I)
    if m:
        enc = m.group(1)
    else:
        m = re.search(rb"<meta[^>]+charset=[\"']?([\w.:-]+)", raw[:6000], re.I)
        if m:
            enc = m.group(1).decode("ascii", "ignore")
    if enc:
        try:
            return raw.decode(enc, errors="replace")
        except LookupError:
            pass
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    return raw.decode(r.apparent_encoding or "utf-8", errors="replace")


def fetch(url, settings, session, quiet=False, xhr=False, referer=None, tries=None, timeout=None):
    """
    Хуудсыг татаж авах (3 удаа оролдоно). quiet=True бол алдааг чимээгүй өнгөрөөнө.
    xhr=True бол хөтчийн AJAX хүсэлт мэт илгээнэ (зарим сайт сэтгэгдлээ зөвхөн тэгэхэд өгдөг).
    """
    headers = {"User-Agent": settings.get("user_agent", DEFAULT_UA),
               "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
                         "application/json;q=0.9,*/*;q=0.8",
               "Accept-Language": "mn,en;q=0.8,ru;q=0.6"}
    if xhr:
        headers["X-Requested-With"] = "XMLHttpRequest"
        headers["Accept"] = "text/html,application/json,*/*;q=0.8"
    if referer:
        headers["Referer"] = referer
    # Таамаглалын хүсэлт (quiet) ихэвчлэн 404 байдаг тул дахин оролдох нь дэмий цаг.
    tries = tries or (1 if quiet else 3)
    timeout = timeout or (settings.get("probe_timeout", 8) if quiet else settings.get("timeout", 25))
    last = None
    for attempt in range(tries):
        try:
            r = session.get(url, headers=headers, timeout=timeout,
                            verify=settings.get("verify_ssl", True))
            if r.status_code == 200:
                return decode_body(r)
            last = "HTTP %s" % r.status_code
        except Exception as e:
            last = str(e)
        if attempt < tries - 1:
            time.sleep(1.5 * (attempt + 1))
    if not quiet:
        log("  ! татаж чадсангүй %s (%s)" % (url, last))
    return None


# ---------------------------------------------------------------- задлан шинжлэх

def pick(node, selector):
    """
    selector-т тохирох ЭХНИЙ ХООСОН БИШ элементийн текстийг буцаана.
    (Зарим сайт <p><p>текст</p></p> гэж давхарлан бичдэг тул эхний тохирол хоосон гардаг.)
    """
    if not selector:
        return ""
    try:
        els = node.select(selector)
    except Exception:
        return ""
    for el in els[:6]:
        t = clean(el.get_text(" ", strip=True))
        if t:
            return t
    return ""


def pick_attr(node, selector, attr):
    if not selector or not attr:
        return ""
    try:
        el = node.select_one(selector)
    except Exception:
        return ""
    if el is None:
        return ""
    return clean(str(el.get(attr, "")))


def build_phone_targets(numbers):
    """
    Заасан дугаар бүрийг зай/зураас/цэгтэй ямар ч хэлбэрээр нь таьдаг regex үүсгэнэ.
    "99112233" -> 99112233, 9911-2233, 99 11 22 33, +976 99112233 бүгдийг таьна.
    """
    pats = []
    for n in numbers:
        digits = re.sub(r"\D", "", n or "")
        # улсын код 976-г хасаад цөм дугаарыг авна
        if digits.startswith("976") and len(digits) > 8:
            digits = digits[3:]
        if len(digits) < 5:
            continue                                  # хэт богино -> алгасна (аюулгүйн үүднээс)
        body = r"[\s.\-]?".join(re.escape(d) for d in digits)
        pats.append(r"(?:\+?976[\s\-.]?)?" + body)
    if not pats:
        return None
    return re.compile(r"(?<!\d)(?:" + "|".join(pats) + r")(?!\d)")


def set_emoji_filter(cfg):
    """sites.json-оос эможийн тохиргоог уншиж модульд суулгана."""
    global _EMOJI_LIST, _EMOJI_MODE, _PHONE_ON, _PHONE_MODE, _PHONE_TARGET_RE
    st = cfg.get("settings", {}) or {}
    ef = st.get("emoji_filter") or {}
    _EMOJI_LIST = [e for e in (ef.get("list") or []) if e]
    _EMOJI_MODE = (ef.get("mode") or "strip").lower()
    pf = st.get("phone_filter") or {}
    _PHONE_ON = bool(pf.get("enabled", False))
    _PHONE_MODE = (pf.get("mode") or "strip").lower()
    _PHONE_TARGET_RE = build_phone_targets(pf.get("list") or [])


def apply_emoji_filter(text):
    """
    Эможи болон утасны дугаарын шүүлтүүрийг хоёуланг нь хэрэглэнэ.
    Буцаах: цэвэрлэсэн текст, эсвэл None (энэ сэтгэгдлийг илгээхгүй).
    """
    if not text:
        return text

    # --- Эможи ---
    if _EMOJI_LIST and any(e in text for e in _EMOJI_LIST):
        if _EMOJI_MODE == "skip":
            return None                              # эможитой -> огт илгээхгүй
        for e in _EMOJI_LIST:
            text = text.replace(e, " ")
        text = text.replace(VARIATION_SELECTOR, " ")

    # --- Утасны дугаар ---
    if _PHONE_ON:
        rx = _PHONE_TARGET_RE or PHONE_RE            # жагсаалт байвал зөвхөн тэр дугаарууд
        if rx.search(text):
            if _PHONE_MODE == "skip":
                return None                          # дугаартай -> огт илгээхгүй
            text = rx.sub(" ", text)                 # strip: зөвхөн дугаарыг арилгана

    text = clean(text)
    return text or None                              # хоосон үлдвэл илгээхгүй


def _finish_rows(rows, page_url, title):
    """Эможи/утасны шүүлтүүр хэрэглээд хуудасны мэдээллийг нэмнэ."""
    out = []
    for r in rows:
        r = dict(r)
        t = apply_emoji_filter(r["text"])
        if not t:
            continue                                  # skip горим эсвэл шүүлтүүрээс өөр юу ч үлдсэнгүй
        r["text"] = t
        r["page"], r["title"] = page_url, title
        out.append(r)
    return out


def _evidence_ok(items):
    """Сэтгэгдлийн шинж (огноо/IP/нэр/цаг) блокуудын ихэнхэд байгаа эсэх."""
    ev = 0
    for e in items:
        t = _txt(e)
        if (e.find("time") is not None or DATE_TEXT.search(t[:400]) or IP_RE.search(t[:200])
                or any(AUTHOR_HINT.search(" ".join(x.get("class") or []))
                       for x in e.find_all(True, limit=40))):
            ev += 1
    return ev >= 0.6 * len(items)


def _extract_html(soup, c, page_url, title):
    """Тохиргооны selector-оор HTML-ээс сэтгэгдэл ялгана. Буцаах: (мөрүүд, олдсон блокийн тоо)"""
    item_sel = c.get("item")
    try:
        items = soup.select(item_sel)
    except Exception as e:
        log("  ! selector алдаатай: %s (%s)" % (item_sel, e))
        return [], 0
    items = [it for it in items if _id_prefix_ok(item_sel, it)]
    out = []
    for it in items:
        # Сэтгэгдэл бичих форм / дүрмийн анхааруулга бол сэтгэгдэл биш
        if _tokens(it) & FORM_TOKENS or _has_form(it):
            continue
        text = comment_text(it, c)
        if not text:
            continue
        if BOILERPLATE_RE.search(text[:300]) or COUNT_START_RE.match(text):
            continue
        # Зарим сайт сэтгэгдлийн эхэнд IP хаяг бичдэг - түүнийг нийтлэхгүй
        text = clean(re.sub(r"^\s*(?:%s)\s*" % IP_RE.pattern, "", text))
        if not text:
            continue
        legacy = text                                   # ID-ний хэш өмнөхтэйгээ ижил байх ёстой
        text = re.sub(r"\s+", " ", text).strip()        # HTML доторх илүү мөр шилжилтийг арилгана

        cid = ""
        if c.get("id_selector") and c.get("id_attr"):
            cid = pick_attr(it, c["id_selector"], c["id_attr"])
        if not cid and c.get("id_attr"):
            cid = clean(str(it.get(c["id_attr"], "")))
        if not cid:
            cid = clean(str(it.get("id", "")))
        if not cid:
            cid = "h" + sha(legacy)                     # ID байхгүй бол текстийн хэшээр

        date = pick(it, c.get("date"))
        if not date and c.get("date_regex", True):
            # Огнооны selector олдоогүй бол блокийн текстээс регексээр олно.
            # IP хаягийг эхлээд хасна, эс бөгөөс "92.82.92" гэх мэт хог утга гарна.
            whole = IP_RE.sub(" ", _txt(it))
            m = DATE_TEXT.search(whole[:200])
            if m:
                date = clean(m.group(0))

        out.append({
            "id": cid,
            "text": text,
            "author": clean(IP_RE.sub("", pick(it, c.get("author")))),
            "date": date,
            "page": page_url,
            "title": title,
        })
    return out, len(items)


def extract_comments(html_text, site, page_url, title_override=None, fragment=False):
    """
    Нэг хуудаснаас (эсвэл сэтгэгдлийн фрагментээс) сэтгэгдлүүдийг ялгаж авна.
    Дараалал:
      1) sites.json-д заасан (эсвэл энэ удаа таньсан) selector
      2) <script> доторх JS/JSON өгөгдөл (ikon.mn, Next.js, JSON-LD ...)
      3) автомат танилт - тохиргоогүй сайт, эсвэл сайт бүтцээ өөрчилсөн үед (өөрөө засагдана)
    """
    body = (html_text or "").lstrip()
    # Хариу нь JSON бол шууд түүнээс уншина
    if body[:1] in ("{", "["):
        title = title_override or page_url
        rows = extract_json_comments(html_text)
        if rows and not site.get("_quiet"):
            log("   JSON хариунаас %d сэтгэгдэл уншлаа" % len(rows))
        return title, _finish_rows(rows, page_url, title)

    soup = BeautifulSoup(html_text, "lxml")
    title = title_override or pick(soup, site.get("title_selector") or "h1") or page_url
    c = site.get("comment") or {}
    configured = bool(c.get("item")) and not site.get("_auto")

    matched = 0
    if c.get("item"):
        out, matched = _extract_html(soup, c, page_url, title)
        if out:
            return title, _finish_rows(out, page_url, title)

    # <script> доторх өгөгдөл (var comments = [...], JSON-LD, __NEXT_DATA__ ...)
    if site.get("read_js", True):
        rows = extract_js_comments(html_text, soup=soup)
        if rows:
            if not site.get("_quiet"):
                log("   JS/JSON өгөгдлөөс %d сэтгэгдэл уншлаа" % len(rows))
            return title, _finish_rows(rows, page_url, title)

    # Автомат танилт. Тохиргоотой сайт дээр зөвхөн selector нь ЮУ Ч олоогүй үед
    # (сайт бүтцээ өөрчилсөн байж болзошгүй) болгоомжтойгоор оролдоно.
    if not site.get("auto_detect", True) or (configured and matched):
        return title, []
    full_doc = "<html" in body[:3000].lower()
    det = detect_selectors(html_text, min_items=int(site.get("min_items", 2)), soup=soup,
                           relaxed=not configured and not (fragment and full_doc))
    if not det:
        return title, []
    c2 = {k: det[k] for k in ("item", "text", "author", "date", "id_selector", "id_attr")}
    if configured:
        try:
            items = [it for it in soup.select(c2["item"]) if _id_prefix_ok(c2["item"], it)]
        except Exception:
            items = []
        if not items or not _evidence_ok(items):
            return title, []
        if not site.get("_quiet"):
            log("   ! тохиргооны selector ажилласангүй, шинээр таньлаа: %s" % c2["item"])
    else:
        site["comment"] = c2                          # энэ ажиллагааны турш цээжилнэ
        site["_auto"] = True
        if not site.get("_quiet"):
            log("   авто-танилт: %s / %s (%d сэтгэгдэл)" % (det["item"], det["text"], det["count"]))
    out, _ = _extract_html(soup, c2, page_url, title)
    return title, _finish_rows(out, page_url, title)


def extract_wordpress(site, settings, session):
    """WordPress сайтуудад зориулсан REST API горим (хамгийн найдвартай)."""
    base = site["base_url"].rstrip("/")
    url = "%s/wp-json/wp/v2/comments?per_page=%d&orderby=date&order=desc" % (
        base, int(site.get("per_page", 20)))
    raw = fetch(url, settings, session)
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        log("  ! wp-json нь JSON биш байна - mode-оо 'html' болгоно уу")
        return []
    out = []
    for c in data:
        body = c.get("content", {}).get("rendered", "")
        text = clean(BeautifulSoup(body, "lxml").get_text(" ", strip=True))
        if not text:
            continue
        text = apply_emoji_filter(text)
        if not text:
            continue
        out.append({
            "id": str(c.get("id")),
            "text": text,
            "author": clean(c.get("author_name", "")),
            "date": clean(c.get("date", "")),
            "page": c.get("link") or base,
            "title": "",
        })
    return out


COUNT_TEXT_RE = re.compile(r"^\s*\(?\s*(\d{1,6})\s*\)?\s*(?:сэтгэгдэл\w*|comments?|коммент\w*|хариулт\w*)?\s*$",
                           re.I)


def _link_count(a, href_raw):
    """Мэдээний жагсаалт дахь "12 сэтгэгдэл" тоолуурыг уншина (байхгүй бол None)."""
    t = clean(a.get_text(" ", strip=True))
    m = COUNT_TEXT_RE.match(t)
    if not m:
        return None
    frag = href_raw.split("#", 1)[1] if "#" in href_raw else ""
    blob = " ".join([frag] + (a.get("class") or [])
                    + [" ".join(d.get("class") or []) for d in a.find_all(True)])
    par = a.parent
    if (has_hint(blob) or re.search(r"сэтгэгдэл|comment|коммент", t, re.I)
            or (par is not None and has_hint(" ".join(par.get("class") or [])))):
        return int(m.group(1))
    return None


def discover_links(site, settings, session, counts=None):
    """
    Жагсаалтын хуудаснаас мэдээний линкүүдийг цуглуулна (бүгдийг нь, хязгаарыг дуудагч тогтооно).
    counts (dict) өгвөл мэдээ бүрийн хажууд байгаа сэтгэгдлийн тоолуурыг ч уншина.
    """
    from urllib.parse import urljoin
    d = site.get("discover") or {}
    urls = []
    for list_url in d.get("from", []):
        raw = fetch(list_url, settings, session)
        if not raw:
            continue
        soup = BeautifulSoup(raw, "lxml")
        sel = d.get("link_selector") or "a[href]"
        pat = re.compile(d["link_pattern"]) if d.get("link_pattern") else None
        for a in soup.select(sel):
            href_raw = (a.get("href") or "").strip()
            if not href_raw:
                continue
            # "p/199969" гэх мэт харьцангуй хаягийг ч зөв задлана, "#comments" хэсгийг хасна
            href = urljoin(list_url, href_raw).split("#")[0]
            if not href.startswith("http"):
                continue
            if pat and not pat.match(href):
                continue
            if counts is not None:
                n = _link_count(a, href_raw)
                if n is not None:
                    counts[href] = max(n, counts.get(href, 0))
            if href not in urls:
                urls.append(href)
        time.sleep(settings.get("request_delay_seconds", 1.0))
    return urls


# ---------------------------------------------------------------- АВТОМАТ ТАНИЛТ
# Зорилго: зөвхөн линк өгөхөд сэтгэгдлийн блокуудыг өөрөө олж, selector-ийг гаргана.

HINT_RE = re.compile(r"comment|setgegdel|coment|koment|reply|discus|otziv|review|feedback"
                     r"|сэтгэгдэл|коммент|хариулт", re.I)
# Товчилсон нэрс: .cmt, .cmnt-list, .commtext (Hacker News), commentList (camelCase) гэх мэт
_HINT_SPLIT = re.compile(r"[^0-9A-Za-zЀ-ӿ]+|(?<=[a-z])(?=[A-Z])")
_HINT_ABBR = re.compile(r"(?:cmn?ts?|comms?|com|comm(?:text|box|list|item|body|wrap|area|block|tree)"
                        r"|kom+ent\w*|otzyv\w*)\d*$")


def has_hint(blob):
    """Класс/id/түлхүүрийн нэр 'сэтгэгдэл' гэсэн утгатай эсэх."""
    if not blob:
        return False
    if HINT_RE.search(blob):
        return True
    return any(_HINT_ABBR.match(t.lower()) for t in _HINT_SPLIT.split(blob) if t)
AUTHOR_HINT = re.compile(r"author|user|nick|name|member|profile|owner|нэр|хэрэглэгч", re.I)
DATE_HINT = re.compile(r"date|time|created|posted|ago|огноо|цаг", re.I)
DATE_TEXT = re.compile(r"\d{4}[./-]\d{1,2}[./-]\d{1,2}"          # 2024/05/25
                       r"|\d{1,2}[./-]\d{1,2}[./-]\d{4}"          # 25.05.2024
                       r"|\d{1,2}\s+(?:сарын|-р сарын)\s+\d{1,2}"
                       r"|\d+\s*(?:цагийн|минутын|өдрийн|хоногийн)\s*өмнө"
                       r"|өчигдөр|өнөөдөр|уржигдар"
                       r"|\d+\s*(?:hours?|minutes?|mins?|days?|weeks?|months?|years?)\s*ago"
                       r"|\d+\s*(?:секунд|минут|час|дн|день|недел|месяц|год|лет)\w*\s*назад"
                       r"|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b"
                       r"|\d{1,2}:\d{2}\s*(?:AM|PM)\b"
                       r"|\d{1,2}:\d{2}(?::\d{2})?\s*$", re.I)
# IP хаягийг огноо гэж андуурахаас сэргийлнэ (зарим сайт нэрийн оронд IP харуулдаг)
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"
                   r"|\b(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}\b")
ID_ATTRS = ["data-id", "data-comment-id", "data-comment", "data-cid", "data-key", "id"]
ID_VALUE = re.compile(r"^[A-Za-z_-]{0,15}?\d{2,}$")
FORM_TAGS = ["textarea", "input", "form", "select"]
# Сэтгэгдэл БИШ мөртлөө сэтгэгдлийн хэсэгт байрладаг блокууд
FORM_TOKENS = {"respond", "form", "mediaform", "editor", "composer", "submit", "csubmit"}
NOISE_TOKENS = {"avatar", "vote", "votes", "like", "unlike", "share", "icon", "count",
                "climiter", "guideline", "guidelines", "warning", "warn", "warring",
                "pagination", "tab", "tabbar", "reply", "cheader", "ccount"}
# Сэтгэгдлийн хэсгийн анхааруулга/дүрэм — эдгээрийг агуулсан блок бол сэтгэгдэл биш,
# харин сэтгэгдэл бичих талбарын тайлбар юм.
BOILERPLATE_RE = re.compile(
    r"\u0430\u0434\u043c\u0438\u043d\s+\u0443\u0441\u0442\u0433\u0430\u0445"          # админ устгах
    r"|\u0451\u0441\s+\u0441\u0443\u0440\u0442\u0430\u0445\u0443\u0443\u043d"          # ёс суртахуун
    r"|\u0425\u0425\u0417\u0425"                                                              # ХХЗХ
    r"|\u0441\u044d\u0442\u0433\u044d\u0433\u0434\u044d\u043b \u0431\u0438\u0447\u0438\u0445\u0434\u044d\u044d"  # сэтгэгдэл бичихдээ
    r"|\u0437\u04af\u0439 \u0437\u043e\u0445\u0438\u0441\u0433\u04af\u0439"              # зүй зохисгүй
    r"|\u0431\u0430\u0440\u0438\u043c\u0442\u0430\u043b\u043d\u0430 \u0443\u0443",      # баримтална уу
    re.I)
# "Сэтгэгдэл (5)" гэж ЭХЭЛСЭН блок = тоологч бүхий хайрцаг
COUNT_START_RE = re.compile(r"^\s*\u0441\u044d\u0442\u0433\u044d\u0433\u0434\u044d\u043b\w*\s*\(", re.I)
# "9 сэтгэгдэл" / "Сэтгэгдэл (3)" гэх мэт тоологчийн гарчиг
COUNT_HDR_RE = re.compile(r"^\(?\s*\d+\s*\)?\s*(?:\u0441\u044d\u0442\u0433\u044d\u0433\u0434\u044d\u043b\w*|comments?)\s*:?$"
                          r"|^(?:\u0441\u044d\u0442\u0433\u044d\u0433\u0434\u044d\u043b\w*|comments?)\s*:?\s*\(?\s*\d+\s*\)?$", re.I)


def css_escape(cls):
    return re.sub(r"([^A-Za-z0-9_-])", r"\\\1", cls)


def _sel_from_classes(classes, prefer_hint=True):
    """Классуудаас CSS selector үүсгэнэ. Боломжтой бол зөвхөн 'comment'-тэй холбоотойг нь авна."""
    classes = [c for c in classes if c and c.strip()]
    if not classes:
        return None
    if prefer_hint:
        hinted = [c for c in classes if has_hint(c)]
        if hinted:
            return "." + ".".join(css_escape(c) for c in hinted[:2])
    return "." + ".".join(css_escape(c) for c in classes[:3])


def _txt(el):
    return clean(el.get_text(" ", strip=True))


def _ancestor_hinted(el, levels=4):
    p = el.parent
    for _ in range(levels):
        if p is None or getattr(p, "get", None) is None:
            return False
        blob = " ".join(p.get("class") or []) + " " + (p.get("id") or "")
        if has_hint(blob):
            return True
        p = p.parent
    return False


def _contains(outer, inner):
    p = inner.parent
    while p is not None:
        if p is outer:
            return True
        p = p.parent
    return False


def _depth(el, root):
    d, p = 0, el.parent
    while p is not None and p is not root:
        d += 1
        p = p.parent
    return d


def _id_attr_names(el):
    """ID байж болох атрибутууд: id, data-id, data-comment-id, data-comment-id-value ..."""
    names = [a for a in ID_ATTRS if el.get(a)]
    for a in el.attrs:
        if a not in names and a.startswith("data-") and re.search(r"id|key|comment", a):
            names.append(a)
    return names


def _detect_id(items):
    """Сэтгэгдэл бүрийн давтагдашгүй ID хаанаас авахыг олно -> (selector, attr)."""
    # 1) item дээрөө байна уу
    for attr in _id_attr_names(items[0]):
        vals = [clean(str(i.get(attr) or "")) for i in items]
        if all(ID_VALUE.match(v or "") for v in vals) and len(set(vals)) == len(vals):
            return "", attr
    # 2) дотоод элемент дээр байна уу
    for el in items[0].find_all(True):
        for attr in _id_attr_names(el):
            val = clean(str(el.get(attr) or ""))
            if not ID_VALUE.match(val or ""):
                continue
            sels = []
            m = re.match(r"^([A-Za-z_-]+)\d+$", val)
            if attr == "id" and m:                       # id="comment-123" -> [id^="comment-"]
                sels.append('[id^="%s"]' % m.group(1))
            s0 = _sel_from_classes(el.get("class") or [], prefer_hint=False)
            if s0:
                sels.append(s0)
            for sel in sels:
                got = []
                for it in items:
                    try:
                        e2 = it.select_one(sel)
                    except Exception:
                        e2 = None
                    got.append(clean(str(e2.get(attr))) if e2 is not None and e2.get(attr) else "")
                if (all(ID_VALUE.match(g or "") for g in got)
                        and len(set(got)) >= max(2, int(len(items) * 0.9))):
                    return sel, attr
    return "", ""


def _child_groups(items, own=None):
    """Сэтгэгдэл бүрийн дотоод элементүүдийг класс-аар нь бүлэглэнэ (хариултынхыг оруулахгүй)."""
    groups = {}
    for idx, it in enumerate(items):
        els = own[id(it)] if own is not None else it.find_all(True)
        for el in els:
            classes = tuple(c for c in (el.get("class") or []) if c.strip())
            if not classes:
                continue
            g = groups.setdefault(classes, {"items": set(), "texts": [], "depths": [], "el": el})
            if idx not in g["items"]:
                g["items"].add(idx)
                g["texts"].append(_txt(el))
                g["depths"].append(_depth(el, it))
    return groups


def _median(nums):
    nums = sorted(nums)
    if not nums:
        return 0
    n = len(nums)
    return nums[n // 2] if n % 2 else (nums[n // 2 - 1] + nums[n // 2]) / 2.0


def _tokens(el):
    """Класс + id-г үг болгон задална (дэд мөрөөр шалгавал 'thread-even' дотроос 'ad-' олдоно)."""
    blob = " ".join(el.get("class") or []) + " " + (el.get("id") or "")
    return {t for t in re.split(r"[^0-9A-Za-z\u0400-\u04ff_]+", blob.lower()) if t}


def _has_form(el):
    if el.find(["form", "textarea", "select"]) is not None:
        return True
    for inp in el.find_all("input"):
        if (inp.get("type") or "text").lower() != "hidden":
            return True
    return False


_BLOCK_TAGS = {"div", "li", "article", "section", "p", "ul", "ol", "table", "tbody", "tr", "td",
               "dl", "dd", "dt", "blockquote", "main", "aside"}
_ROOT_TAGS = {"div", "li", "article", "section", "ul", "ol", "table", "tbody", "dl", "main", "aside"}
_SKIP_CHILD_TAGS = {"script", "style", "form", "textarea", "input", "button", "br", "hr", "img",
                    "svg", "a", "span", "i", "b", "strong", "em", "label", "select", "noscript",
                    "h1", "h2", "h3", "h4", "h5", "h6", "iframe", "picture", "video"}


def _hint_el(el):
    blob = " ".join(el.get("class") or []) + " " + (el.get("id") or "")
    if has_hint(blob):
        return True
    for attr in el.attrs:
        if attr.startswith("data-") and has_hint(attr):
            return True
    return False


def _find_root(soup):
    """
    Сэтгэгдлийн хэсгийн үндсэн хайрцгийг олно (хуудсын өөр хэсгийн класс орохоос сэргийлнэ).
    Мэдээний жагсаалт дахь "12 сэтгэгдэл" тоолуур, дүрс (fa-comments) зэргийг тооцохгүй -
    эс бөгөөс "их сэтгэгдэлтэй мэдээ" жагсаалт жинхэнэ сэтгэгдлийн хэсгийг дарж орхино.
    """
    best, best_score, best_depth = None, 0, -1
    for el in soup.find_all(True):
        if el.name not in _BLOCK_TAGS or not _hint_el(el):
            continue
        if _tokens(el) & (FORM_TOKENS | NOISE_TOKENS):
            continue
        score = 0
        for d in el.find_all(True):
            if d.name in _BLOCK_TAGS and _hint_el(d) and not (_tokens(d) & NOISE_TOKENS):
                score += 1
        depth = len(list(el.parents))
        if score > best_score or (score == best_score and depth > best_depth):
            best, best_score, best_depth = el, score, depth
    return best if (best is not None and best_score >= 2) else soup


def _cohesion(els):
    """
    Жинхэнэ сэтгэгдлүүд нэг эцэг доор эгнэдэг (эсвэл хариулт болж дотор нь ордог).
    Санамсаргүй давхцсан класс (жишээ нь нэг сэтгэгдэл дотор 2 удаа орсон .comment-author)
    энэ шалгуурыг давахгүй.
    """
    if not els:
        return 0.0
    counts = {}
    for e in els:
        par = e.parent
        # Эцгийн ТӨРӨЛ + КЛАСС-аар нь бүлэглэнэ. Зарим сайт сэтгэгдэл бүрийг
        # тусдаа ижил хайрцагт боодог тул эцэг нь өөр ч бүтэц нь ижил байдаг.
        if par is None:
            k = ("", ())
        else:
            k = (getattr(par, "name", ""), tuple(par.get("class") or []))
        counts[k] = counts.get(k, 0) + 1
    top = max(counts.values())
    nested = sum(1 for e in els if any(o is not e and _contains(o, e) for o in els))
    return (top + nested) / float(len(els))


def _eval_cand(sel, els, min_items, own_hint=True, bonus=0):
    """Нэг нэр дэвшигч (selector)-ийг сэтгэгдлийн блок мөн эсэхээр шалгана."""
    els = [e for e in els if not (_tokens(e) & FORM_TOKENS) and not _has_form(e)]
    if len(els) < min_items:
        return None
    texts = [_txt(e) for e in els]
    med = _median([len(t) for t in texts])
    # Ганцхан блок олдсон үед (сэтгэгдэл цөөтэй мэдээ) урт текст шаардана
    if med < (40 if len(els) < 2 else 20):
        return None
    if any(COUNT_HDR_RE.match(t) for t in texts):             # "9 сэтгэгдэл" гэсэн гарчиг
        return None
    # Анхааруулга/дүрмийн текст агуулсан бол энэ нь сэтгэгдэл бичих ХЭСЭГ, сэтгэгдэл биш
    if sum(1 for t in texts if BOILERPLATE_RE.search(t)) >= max(1, len(texts) * 0.5):
        return None
    if sum(1 for t in texts if COUNT_START_RE.match(t)) >= max(1, len(texts) * 0.5):
        return None
    if _cohesion(els) < 0.6:                                  # эгнээ үүсгэдэггүй = сэтгэгдэл биш
        return None
    # Голдуу линкээс бүрдсэн блок = "их сэтгэгдэлтэй мэдээ" гэх мэт жагсаалт, сэтгэгдэл биш
    ratios = [sum(len(_txt(a)) for a in e.find_all("a")) / float(max(1, len(t)))
              for e, t in zip(els, texts)]
    if _median(ratios) > 0.6:
        return None
    score = (200 if own_hint else 100) + min(len(els), 60) + bonus
    if 20 <= med <= 1500:
        score += 40
    return {"sel": sel, "els": els, "med": med, "score": score,
            "count": len(els), "own_hint": own_hint}


def _class_candidates(root, min_items):
    """'comment' утгатай класс бүрээр нэр дэвшигч үүсгэнэ."""
    # (Бүтэн класс-багцаар бүлэглэвэл WordPress-ийн even/odd/depth-N ээлжлэлээс болж хуваагдана.)
    tokens = set()
    for el in root.find_all(True):
        for c in (el.get("class") or []):
            c = c.strip()
            if c:
                tokens.add(c)
    cands = []
    for tok in sorted(tokens):                  # эрэмбэлсэн: үр дүн ажиллагаа бүрт ижил байна
        # Сэтгэгдлийн блок нь ӨӨРӨӨ 'comment/сэтгэгдэл' гэсэн утгатай нэртэй байх ёстой.
        # (Эс бөгөөс .clearfix, .row, .media гэх мэт ерөнхий класс сонгогдож хог гарна.)
        if not has_hint(tok):
            continue
        # "comment-warning", "comment_guideline" гэх мэтийг үгээр нь задалж шүүнэ
        parts = {x for x in re.split(r"[^0-9A-Za-zЀ-ӿ]+", tok.lower()) if x}
        if parts & (NOISE_TOKENS | FORM_TOKENS):
            continue
        sel = "." + css_escape(tok)
        try:
            els = root.select(sel)
        except Exception:
            continue
        c = _eval_cand(sel, els, min_items, True, 5 * tok.count("-") + 5 * tok.count("_"))
        if c:
            cands.append(c)
    return cands


# Бүх сэтгэгдлийг багтаасан ЖАГСААЛТЫН хайрцгийн нэрэнд ордог үгс
LISTISH_TOKENS = {"items", "list", "lists", "container", "wrapper", "wrap", "area", "section",
                  "holder", "box", "block", "comments", "threads", "all", "listing", "content"}


ID_PREFIX_RE = re.compile(r"^((?:li-|div-)?(?:comment|cmt|cmnt|reply|setgegdel|kommentar)[-_]?)\d+$",
                          re.I)


def _id_candidates(root, min_items):
    """id="comment-123" хэлбэрийн давтагдах блокууд (класс нь юу ч байсан)."""
    groups = {}
    for el in root.find_all(id=True):
        m = ID_PREFIX_RE.match(el.get("id") or "")
        if m:
            groups.setdefault(m.group(1), []).append(el)
    out = []
    for prefix, els in groups.items():
        c = _eval_cand('[id^="%s"]' % prefix, els, min_items, True)
        if c:
            out.append(c)
    return out


def _listish(el):
    """Жагсаалтын хайрцаг шиг нэртэй эсэх (.comment__items, #comments, .comment-list ...)"""
    blob = (" ".join(el.get("class") or []) + " " + (el.get("id") or "")).lower()
    return bool(set(re.split(r"[^0-9a-z\u0400-\u04ff]+", blob)) & LISTISH_TOKENS)


def _id_prefix_ok(sel, el):
    """[id^="comment-"] selector нь "comment-form" гэх мэтийг ч барьдаг тул тоотойг нь л үлдээнэ."""
    m = re.search(r'\[id\^="([^"]+)"\]\s*$', sel or "")
    if not m:
        return True
    return re.match(re.escape(m.group(1)) + r"\d+$", el.get("id") or "") is not None


def _simple_sel(el):
    """Элементийг сонгох энгийн selector: #id (тоо агуулаагүй) эсвэл tag.class"""
    eid = el.get("id") or ""
    if eid and not re.search(r"\d{3,}", eid) and re.fullmatch(r"[A-Za-z][\w-]*", eid):
        return "#" + eid
    classes = [c for c in (el.get("class") or []) if c.strip()]
    hinted = [c for c in classes if has_hint(c)]
    use = hinted[:1] or classes[:2]
    if use:
        return el.name + "." + ".".join(css_escape(c) for c in use)
    return None


def _relaxed_eval(soup, root, rsel, par, sig, els, min_items):
    els = [e for e in els if not _has_form(e) and not (_tokens(e) & FORM_TOKENS)]
    if len(els) < min_items:
        return None
    texts = [_txt(e) for e in els]
    med = _median([len(t) for t in texts])
    if med < 25 or med > 4000:
        return None
    if len(set(texts)) < 0.8 * len(texts):
        return None
    if any(COUNT_HDR_RE.match(t) for t in texts):
        return None
    if sum(1 for t in texts if BOILERPLATE_RE.search(t)) >= max(1, len(texts) * 0.5):
        return None
    linky = heads = ev = 0
    for e, t in zip(els, texts):
        if sum(len(_txt(a)) for a in e.find_all("a")) > 0.5 * max(1, len(t)):
            linky += 1                                    # голдуу линк = мэдээний жагсаалт
        if e.find(["h1", "h2", "h3", "h4"]) is not None:
            heads += 1                                    # гарчигтай = мэдээний карт
        if (e.find("time") is not None or DATE_TEXT.search(t[:400]) or IP_RE.search(t[:200])
                or any(AUTHOR_HINT.search(" ".join(x.get("class") or []))
                       for x in e.find_all(True, limit=40))):
            ev += 1                                       # огноо/нэр/IP = сэтгэгдлийн шинж
    n = float(len(els))
    if linky > 0.3 * n or heads > 0.3 * n or ev < 0.6 * n:
        return None
    tag, classes = sig
    if classes:
        hinted = [c for c in classes if has_hint(c)]
        use = (hinted or list(classes))[:2]
        sel = rsel + " " + tag + "." + ".".join(css_escape(c) for c in use)
    elif par is root:
        sel = rsel + " > " + tag
    else:
        psel = _simple_sel(par)
        if not psel:
            return None
        sel = rsel + " " + psel + " > " + tag
    try:
        got = [g for g in soup.select(sel) if not _has_form(g)]
    except Exception:
        return None
    if not (len(els) <= len(got) <= 1.5 * len(els) + 2):
        return None
    return {"sel": sel, "els": got, "med": med, "score": 100 + min(len(got), 60),
            "count": len(got), "own_hint": False, "relaxed": True}


def _relaxed_candidates(soup, min_items):
    """
    Сэтгэгдэл бүр 'comment' гэсэн нэргүй (Tailwind гэх мэт) боловч #comments гэх мэт
    хайрцаг дотор эгнэн байрласан бол таньна. Худал таналтаас сэргийлж огноо/нэр/IP зэрэг
    сэтгэгдлийн шинж, линк/гарчиг цөөн байхыг шаардана.
    """
    roots = []
    for el in soup.find_all(list(_ROOT_TAGS)):
        if not _hint_el(el) or (_tokens(el) & (FORM_TOKENS | NOISE_TOKENS)):
            continue
        if len(_txt(el)) < 40:
            continue
        roots.append(el)
    out, seen = [], set()
    for r in roots[:30]:
        rsel = _simple_sel(r)
        if not rsel:
            continue
        for par in [r] + r.find_all(True, limit=800):
            kids = par.find_all(True, recursive=False)
            if len(kids) < min_items:
                continue
            groups = {}
            for k in kids:
                if k.name in _SKIP_CHILD_TAGS:
                    continue
                sig = (k.name, tuple(sorted(c for c in (k.get("class") or []) if c.strip())))
                groups.setdefault(sig, []).append(k)
            for sig, els in groups.items():
                if len(els) < min_items or (id(par), sig) in seen:
                    continue
                seen.add((id(par), sig))
                c = _relaxed_eval(soup, r, rsel, par, sig, els, min_items)
                if c:
                    out.append(c)
    return out


def _own_elements(it, item_ids):
    """Сэтгэгдлийн ӨӨРИЙН элементүүд (дотор нь орсон хариулт-сэтгэгдлүүдийнхийг оруулахгүй)."""
    out = []

    def walk(node, depth):
        if depth > 60:
            return
        for ch in node.find_all(True, recursive=False):
            if id(ch) in item_ids:
                continue
            out.append(ch)
            walk(ch, depth + 1)

    walk(it, 0)
    return out


def _residual_text(it, c):
    """
    Тусгай текстийн элемент байхгүй үед: блокоос нэр, огноо, товч, хариултуудыг хасаад
    үлдсэн текстийг сэтгэгдэл гэж авна.
    """
    import copy
    node = copy.copy(it)
    for sel in (c.get("item"), c.get("author"), c.get("date")):
        if sel:
            try:
                for e in node.select(sel):              # доторх хариулт, нэр, огноо
                    e.decompose()
            except Exception:
                pass
    for e in node.find_all(["time", "button", "form", "textarea", "input", "select", "script",
                            "style", "svg", "noscript", "img", "iframe"]):
        e.decompose()
    drop_toks = NOISE_TOKENS | FORM_TOKENS | {"author", "date", "time", "meta", "actions", "action",
                                              "tools", "toolbar", "btn", "button", "rating",
                                              "username", "nickname", "avatar", "footer", "header"}
    for e in list(node.find_all(True)):
        if getattr(e, "decomposed", False) or e.parent is None:
            continue
        if _tokens(e) & drop_toks:
            e.decompose()
            continue
        # "posted by Нэр at 4:20 PM on December 16" маягийн огноотой богино мөр
        et = _txt(e)
        if et and len(et) < 120 and DATE_TEXT.search(et) and len(DATE_TEXT.sub("", et).strip()) < 45:
            e.decompose()
    t = re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()
    t = IP_RE.sub(" ", t[:60]) + t[60:]                 # эхэнд байгаа IP хаяг
    return clean(re.sub(r"\(\s*\)", " ", t))


def detect_selectors(html_text, min_items=2, soup=None, relaxed=True):
    """
    HTML-ээс сэтгэгдлийн блокуудыг автоматаар олно.
    Буцаах: {"item","text","author","date","id_selector","id_attr","count","samples"} эсвэл None
    """
    if soup is None:
        soup = BeautifulSoup(html_text, "lxml")
    root = _find_root(soup)

    # --- 1. Нэр дэвшигчид: 'comment' классууд + id="comment-123" блокууд
    cands = _class_candidates(root, min_items) + _id_candidates(root, min_items)
    if not cands and root is not soup:
        # Үндсэн хайрцгийг буруу сонгосон байж болзошгүй -> бүх хуудсаар дахин хайна
        cands = _class_candidates(soup, min_items) + _id_candidates(soup, min_items)
    if not cands and relaxed:
        cands = _relaxed_candidates(soup, min_items)
    if not cands:
        return None

    # --- 1b. ЖАГСААЛТЫН ХАЙРЦГИЙГ хасна.
    # Нэг элемент нь өөр нэр дэвшигчийн 2+ элементийг агуулж байгаад, өөрийн тоо нь
    # эрс цөөн бол тэр нь бүх сэтгэгдлийг багтаасан хайрцаг мөн (сэтгэгдэл биш).
    # (Хариултууд эцэг сэтгэгдэл дотор ордог тохиолдлыг тоогоор нь ялгана.)
    drop = set()
    for i, x in enumerate(cands):
        for y in cands:
            if y is x or y["count"] < 2:
                continue
            if x["count"] * 2 > y["count"]:
                continue
            if any(sum(1 for e in y["els"] if _contains(xe, e)) >= 2 for xe in x["els"][:5]):
                drop.add(i)
                break
    if len(drop) < len(cands):
        cands = [c for i, c in enumerate(cands) if i not in drop]

    # Ганц блоктой үед жагсаалтын хайрцаг (бүх сэтгэгдлийг агуулагч) түрүүлж сонгогдохгүй
    for c in cands:
        if c["count"] == 1 and _listish(c["els"][0]):
            c["score"] -= 100

    # --- 2. Хамгийн гадна талын блокыг сонгоно (сэтгэгдэл бүрийг бүхэлд нь агуулсан)
    cands.sort(key=lambda c: (-c["score"], -c["count"], c["sel"]))
    best = cands[0]
    for _ in range(4):
        changed = False
        for c in cands[:12]:
            if c is best or c["count"] < min_items:
                continue
            if not _contains(c["els"][0], best["els"][0]):
                continue
            # 'comment' гэсэн нэртэй блокоос ерөнхий зохиомжийн класс руу (.clearfix гэх мэт)
            # хэзээ ч шилжихгүй
            if best["own_hint"] and not c["own_hint"]:
                continue
            # Гадна талынх нь хэт цөөн бол тэр нь ЖАГСААЛТЫН хайрцаг, сэтгэгдэл биш.
            # (Хариултууд эцэг сэтгэгдэл дотор ордог тул тоо нь ойролцоо байх ёстой.)
            if c["count"] * 2 < best["count"]:
                continue
            # Ганц сэтгэгдэлтэй хуудсан дээр бүх жагсаалтын хайрцаг ч мөн "1 ширхэг" байдаг.
            # Түүнийг сонговол дараа нь олон сэтгэгдлээс зөвхөн эхнийх нь л уншигдана.
            if best["count"] == 1 and _listish(c["els"][0]):
                continue
            best, changed = c, True
        if not changed:
            break

    items = best["els"]
    item_ids = {id(x) for x in items}
    own = {id(it): _own_elements(it, item_ids) for it in items}

    # --- 3. Сэтгэгдлийн текст хаана байгааг олох (нэр, огноо, товчийг оруулахгүйгээр)
    text_sel = ""
    kids = _child_groups(items, own)
    need = 1 if len(items) == 1 else max(2, int(len(items) * 0.7))
    usable = [(classes, g) for classes, g in kids.items() if len(g["items"]) >= need]
    # Блокуудын ӨӨРИЙН текстийн нийт урт (хариултуудыг оруулахгүй)
    own_total = 0
    for it in items:
        own_total += len(_txt(it)) - sum(len(_txt(x)) for x in items
                                         if x is not it and _contains(it, x) and x.parent is not None
                                         and not any(y is not x and y is not it and _contains(y, x)
                                                     and _contains(it, y) for y in items))
    own_total = max(own_total, 1)
    stats = []
    for classes, g in usable:
        # Классын нэрийг ҮГЭЭР нь задлан шүүнэ: "comment-reply-btn" -> {comment, reply, btn}
        toks = set()
        for c0 in classes:
            toks |= {x for x in re.split(r"[^0-9A-Za-zЀ-ӿ]+", c0.lower()) if x}
        if toks & (NOISE_TOKENS | FORM_TOKENS):
            continue
        # Бүх сэтгэгдэл дээр ЯГ ИЖИЛ текст гарч байвал энэ нь товчны шошго (сэтгэгдэл биш)
        nonempty = [t for t in g["texts"] if t]
        if len(nonempty) >= 3 and len(set(nonempty)) <= 1:
            continue
        avg_len = sum(len(t) for t in g["texts"]) / float(len(g["texts"]))
        if avg_len < 12:
            continue
        dated = sum(1 for t in g["texts"] if DATE_TEXT.search(t))
        if dated >= len(g["texts"]) * 0.5 and avg_len <= 40:      # энэ бол огноо
            continue
        # Дотроо өөр сэтгэгдэл (хариулт) агуулдаг бол текстийн элемент биш
        if any(_contains(g["el"], x) for x in items):
            continue
        # Блокийн текстийн багахан хэсэг л бол (жишээ нь "posted by ... at 4:20 PM") текст биш
        if sum(len(t) for t in g["texts"]) < 0.3 * own_total:
            continue
        avg_depth = sum(g["depths"]) / float(len(g["depths"]))
        stats.append((classes, g, avg_len, avg_depth))

    # Зарим сайт сэтгэгдлээ классгүй <p> дотор бичдэг
    for tag_sel in ("p",):
        vals = []
        for it in items:
            ps = [e for e in own[id(it)] if e.name == tag_sel and _txt(e)]
            vals.append(_txt(ps[0]) if ps else "")
        got = [v for v in vals if v]
        if len(got) >= need and (len(set(got)) > 1 or len(items) == 1):
            avg = sum(len(v) for v in got) / float(len(got))
            if avg >= 12:
                stats.append((("__tag__" + tag_sel,), None, avg, 2.0))

    # Классгүй <div> дотор бичдэг сайтууд (24tsag.mn гэх мэт): байрлалаар нь сонгоно,
    # жишээ нь ":scope > div:nth-of-type(2)" = блокийн 2 дахь шууд <div>
    pos = {}
    for it in items:
        cnt = {}
        for ch in it.find_all(True, recursive=False):
            if id(ch) in item_ids:
                continue
            cnt[ch.name] = cnt.get(ch.name, 0) + 1
            if ch.name in ("div", "p", "span") and not [c0 for c0 in (ch.get("class") or []) if c0.strip()]:
                if any(_contains(ch, x) for x in items):
                    continue
                pos.setdefault((ch.name, cnt[ch.name]), []).append(_txt(ch))
    for (tg, k), vals in pos.items():
        got = [v for v in vals if v]
        if len(got) < need or (len(items) > 1 and len(set(got)) <= 1):
            continue
        avg = sum(len(v) for v in got) / float(len(got))
        dated = sum(1 for v in got if DATE_TEXT.search(v) or IP_RE.search(v))
        if avg >= 12 and dated < 0.5 * len(got):
            stats.append((("__tag__:scope > %s:nth-of-type(%d)" % (tg, k),), None, avg, 1.0))

    if stats:
        max_len = max(x[2] for x in stats)
        keep = [x for x in stats if x[2] >= 0.55 * max_len]
        keep.sort(key=lambda x: (-x[3], -x[2]))                   # хамгийн гүнд байгаа цэвэр текст
        if keep:
            key = keep[0][0]
            if len(key) == 1 and key[0].startswith("__tag__"):
                cand_sel = key[0][len("__tag__"):]
            else:
                cand_sel = _sel_from_classes(list(key))
            if cand_sel:
                ok = sum(1 for it in items if pick(it, cand_sel))
                if ok >= need:
                    text_sel = cand_sel

    # --- 3b. Текстийн эхэнд нэр/огноо орсон бол доторх <p>-г авч цэвэрлэнэ
    if text_sel:
        for refine in (text_sel + " > p", text_sel + " p"):
            checked = cleaner = 0
            for it in items[:8]:
                base, ref = pick(it, text_sel), pick(it, refine)
                if not base or not ref:
                    continue
                checked += 1
                if ref in base and 0 < len(base) - len(ref) <= 60:
                    cleaner += 1
            if checked >= 2 and cleaner >= checked * 0.7:
                text_sel = refine
                break

    # --- 4. Нэр, огноо
    author_sel, date_sel = "", ""

    # <time> элемент байвал огноо нь бараг үргэлж тэнд байдаг
    if sum(1 for it in items if it.find("time") is not None) >= need:
        date_sel = "time"

    for classes, g in kids.items():
        if len(g["items"]) < (1 if len(items) == 1 else max(2, int(len(items) * 0.6))):
            continue
        blob = " ".join(classes)
        sel = _sel_from_classes(list(classes), prefer_hint=False)
        if not sel or sel == text_sel:
            continue
        texts = [t for t in g["texts"] if t]
        if not texts:
            continue
        longest = max(len(t) for t in texts)
        dated = sum(1 for t in texts if DATE_TEXT.search(t))
        ipish = sum(1 for t in texts if IP_RE.search(t))
        # Огноог хасахад бараг юу ч үлдэхгүй байж гэмээнэ ЦЭВЭР огноо гэж үзнэ.
        # (Ингэснээр "Нэр 2026/08/19" гэсэн блокыг огноо гэж андуурахгүй.)
        pure = sum(1 for t in texts if len(DATE_TEXT.sub("", t).strip(" .,|-")) <= 3)
        if (not date_sel and longest <= 40 and ipish < len(texts) * 0.5
                and pure >= len(texts) * 0.7
                and (DATE_HINT.search(blob) or dated >= len(texts) * 0.7)):
            date_sel = sel
            continue
        if (not author_sel and AUTHOR_HINT.search(blob) and longest < 80
                and ipish < len(texts) * 0.5 and dated < len(texts) * 0.5):
            author_sel = sel

    # Тусгай текстийн элемент олдоогүй: блокоос нэр/огноо/товчийг хасаад үлдсэнийг авна
    if not text_sel:
        text_sel = "@residual"

    id_sel, id_attr = _detect_id(items)

    det = {
        "item": best["sel"],
        "text": text_sel,
        "author": author_sel,
        "date": date_sel,
        "id_selector": id_sel,
        "id_attr": id_attr,
        "count": len(items),
    }
    samples = []
    for it in items[:3]:
        t = comment_text(it, det)
        if t:
            samples.append(t[:160])
    det["samples"] = samples
    return det


def comment_text(it, c):
    """Тохиргооны дагуу нэг сэтгэгдлийн текстийг авна."""
    sel = c.get("text") or ""
    if sel == "@residual":
        return _residual_text(it, c)
    if sel:
        return pick(it, sel)
    return clean(it.get_text(" ", strip=True))


# --- JavaScript / JSON доторх сэтгэгдэл ---------------------------------------
# ikon.mn (var comments = [...]), isee.mn (JSON хаяг), Next.js/Nuxt (__NEXT_DATA__),
# schema.org JSON-LD ("comment": [...]), Disqus (disqus-threadData) гэх мэт.
#
# Өмнө нь JS-ийг regex-ээр задалдаг байсан тул объект дотор 2+ давхар {} орж ирэхэд
# (ikon.mn 2026 оны сүүлээр configs:{"troll_detect":{"geo":{...}}} нэмсэн) бүх сэтгэгдэл
# алга болж байв. Одоо жинхэнэ задлагч ашиглана - ямар ч гүн давхаргыг даана.

_IDENT_RE = re.compile(r"[A-Za-z_$À-￿][\w$À-￿]*")
_NUM_RE = re.compile(r"[-+]?(?:0[xX][0-9a-fA-F]+|(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)")
_JS_ESC = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}
_JS_CONST = {"true": True, "false": False, "null": None, "undefined": None,
             "NaN": None, "Infinity": None}
_STR_STOP = {'"': re.compile(r'["\\\r\n]'), "'": re.compile(r"['\\\r\n]"),
             "`": re.compile(r"[`\\$]")}
_HEX = "0123456789abcdefABCDEF"


class _JSLit(object):
    """
    JavaScript-ийн объект/массив литералыг Python бүтэц болгон задална.
    Хашилтгүй түлхүүр, '...' мөр, илүү таслал, гүн давхар объект, // тайлбар
    бүгдийг даана. Ойлгохгүй хэсгийг (функц, new Date() гэх мэт) алгасаад None гэж үзнэ.
    """

    def __init__(self, s, pos=0, limit=3000000):
        self.s, self.i = s, pos
        self.n = min(len(s), pos + limit)

    def fail(self, why="parse"):
        raise ValueError(why)

    def ws(self):
        s, n = self.s, self.n
        while self.i < n:
            c = s[self.i]
            if c in " \t\r\n ﻿  ":
                self.i += 1
            elif c == "/" and s.startswith("//", self.i):
                j = s.find("\n", self.i)
                self.i = n if j < 0 else j + 1
            elif c == "/" and s.startswith("/*", self.i):
                j = s.find("*/", self.i + 2)
                self.i = n if j < 0 else j + 2
            else:
                return

    def peek(self):
        self.ws()
        return self.s[self.i] if self.i < self.n else ""

    def value(self, depth=0):
        if depth > 60:
            self.fail("deep")
        c = self.peek()
        if not c:
            self.fail("eof")
        start = self.i
        if c == "{":
            v = self.obj(depth)
        elif c == "[":
            v = self.arr(depth)
        elif c in "\"'`":
            v = self.string()
        elif c.isdigit() or c in "-+.":
            v = self.number()
        else:
            m = _IDENT_RE.match(self.s, self.i)
            if m and m.group(0) in _JS_CONST:
                self.i = m.end()
                v = _JS_CONST[m.group(0)]
            else:
                v = self.skip_expr()
        if self.i == start:
            self.fail("stuck")
        while isinstance(v, str) and self.peek() == "+":      # "a" + "b"
            self.i += 1
            w = self.value(depth + 1)
            v += w if isinstance(w, str) else ("" if w is None else str(w))
        return v

    def obj(self, depth):
        self.i += 1
        out = {}
        while True:
            c = self.peek()
            if not c:
                self.fail("eof")
            if c == "}":
                self.i += 1
                return out
            if c == ",":
                self.i += 1
                continue
            key = None
            if c in "\"'`":
                key = self.string()
            elif c == "[":                                    # [тооцоолсон]: түлхүүр
                self.skip_group()
            elif self.s.startswith("...", self.i):            # ...spread
                self.i += 3
                self.value(depth + 1)
                continue
            else:
                m = _IDENT_RE.match(self.s, self.i) or _NUM_RE.match(self.s, self.i)
                if not m:
                    self.fail("key")
                key = m.group(0)
                self.i = m.end()
            c = self.peek()
            if c == ":":
                self.i += 1
                v = self.value(depth + 1)
                if key is not None:
                    out[key] = v
            elif c == "(":                                    # method() { ... }
                self.skip_group()
                if self.peek() == "{":
                    self.skip_group()
            elif c in ",}":
                if key is not None:
                    out[key] = None                           # {a, b} товчилсон бичиглэл
            else:
                self.fail("obj")
            c = self.peek()
            if c and c not in ",}":
                self.skip_expr()                              # a || b гэх мэт үргэлжлэл

    def arr(self, depth):
        self.i += 1
        out = []
        while True:
            c = self.peek()
            if not c:
                self.fail("eof")
            if c == "]":
                self.i += 1
                return out
            if c == ",":
                self.i += 1
                continue
            out.append(self.value(depth + 1))
            c = self.peek()
            if c and c not in ",]":
                self.skip_expr()

    def number(self):
        m = _NUM_RE.match(self.s, self.i)
        if not m:
            return self.skip_expr()
        self.i = m.end()
        t = m.group(0)
        try:
            if "x" in t or "X" in t:
                return int(t, 16)
            if re.fullmatch(r"[-+]?\d+", t):
                return int(t)
            return float(t)
        except ValueError:
            return None

    def string(self):
        s, n = self.s, self.n
        q = s[self.i]
        self.i += 1
        stop = _STR_STOP[q]
        buf = []
        while self.i < n:
            m = stop.search(s, self.i, n)
            if not m:
                break
            buf.append(s[self.i:m.start()])
            self.i = m.start()
            c = s[self.i]
            if c == q:
                self.i += 1
                out = "".join(buf)
                try:                                           # 😀 хосыг эможи болгоно
                    return out.encode("utf-16", "surrogatepass").decode("utf-16")
                except UnicodeError:
                    return out
            if c == "\\":
                nx = s[self.i + 1:self.i + 2]
                if nx == "u" and s[self.i + 2:self.i + 3] == "{":
                    j = s.find("}", self.i + 3)
                    try:
                        buf.append(chr(int(s[self.i + 3:j], 16)))
                        self.i = j + 1
                        continue
                    except ValueError:
                        pass
                elif nx == "u":
                    h = s[self.i + 2:self.i + 6]
                    if len(h) == 4 and all(ch in _HEX for ch in h):
                        buf.append(chr(int(h, 16)))
                        self.i += 6
                        continue
                elif nx == "x":
                    h = s[self.i + 2:self.i + 4]
                    if len(h) == 2 and all(ch in _HEX for ch in h):
                        buf.append(chr(int(h, 16)))
                        self.i += 4
                        continue
                elif nx in ("\r", "\n"):                       # мөр үргэлжлүүлэх
                    self.i += 2
                    if nx == "\r" and s[self.i:self.i + 1] == "\n":
                        self.i += 1
                    continue
                buf.append(_JS_ESC.get(nx, nx))
                self.i += 2
                continue
            if q == "`":
                if c == "$" and s.startswith("${", self.i):
                    self.i += 1
                    self.skip_group()
                    continue
                buf.append(c)
                self.i += 1
                continue
            self.fail("newline")                               # хаагаагүй мөр
        self.fail("eof")

    def skip_group(self):
        """Хаалттай хэсгийг ( [...] (...) {...} ) бүхэлд нь алгасна."""
        s, n = self.s, self.n
        depth = 0
        while self.i < n:
            c = s[self.i]
            if c in "\"'`":
                self.string()
                continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
                if depth <= 0:
                    self.i += 1
                    return
            self.i += 1
        self.fail("eof")

    def skip_expr(self):
        """Ойлгохгүй илэрхийллийг (функц, new X() ...) таслал/хаалт хүртэл алгасна."""
        s, n = self.s, self.n
        while self.i < n:
            c = s[self.i]
            if c in "\"'`":
                self.string()
                continue
            if c in "([{":
                self.skip_group()
                continue
            if c in ")]},;":
                return None
            self.i += 1
        return None


_JS_ASSIGN_RE = re.compile(
    r"([A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*|\s*\[\s*[\"'][^\"'\]]{1,60}[\"']\s*\])*)"
    r"\s*(?:=|:)\s*(?=[\[{])")
_JSON_PARSE_RE = re.compile(r"JSON\.parse\(\s*(?=[\"'`])")


def _js_blobs(js, max_tries=300):
    """Inline JS доторх объект/массив утгуудыг нэртэй нь олно -> [(нэр, утга), ...]"""
    out = []
    done_until, tries = 0, 0
    for m in _JS_ASSIGN_RE.finditer(js):
        if m.start() < done_until:
            continue                                          # өмнө задалсан объектын дотор
        tries += 1
        if tries > max_tries:
            break
        p = _JSLit(js, m.end())
        try:
            v = p.value()
        except (ValueError, RecursionError, IndexError):
            continue
        done_until = p.i
        if isinstance(v, (list, dict)) and v:
            out.append((m.group(1), v))
    if "JSON.parse" in js:
        for m in _JSON_PARSE_RE.finditer(js):
            p = _JSLit(js, m.end())
            try:
                out.append(("JSON.parse", json.loads(p.string())))
            except Exception:
                continue
    return out


def _loads_loose(text):
    """JSON-г уншина; хатуу JSON биш бол JS литерал гэж үзэж задална."""
    t = (text or "").strip()
    t = re.sub(r"^\s*(?:<!--|//\s*<!\[CDATA\[|<!\[CDATA\[)", "", t)
    t = re.sub(r"(?:-->|//\s*\]\]>|\]\]>)\s*$", "", t).strip()
    if not t:
        return None
    try:
        return json.loads(t)
    except Exception:
        pass
    try:
        return _JSLit(t).value()
    except Exception:
        return None


def script_blobs(soup):
    """HTML доторх <script>-уудаас өгөгдлийн бүтцүүдийг цуглуулна -> [(нэр, утга), ...]"""
    out = []
    for sc in soup.find_all("script"):
        if sc.get("src"):
            continue
        typ = (sc.get("type") or "").lower().strip()
        body = sc.string if sc.string is not None else sc.get_text()
        if not body or not body.strip():
            continue
        if "json" in typ:                    # application/json, application/ld+json, text/json
            data = _loads_loose(body)
            if isinstance(data, (list, dict)):
                out.append((sc.get("id") or typ, data))
        elif typ in ("", "text/javascript", "application/javascript", "module",
                     "text/babel", "application/x-javascript"):
            out.extend(_js_blobs(body))
    return out


# Сэтгэгдлийн текст байх талбарууд. Эхний 6 нь хуучин дараалал (ID-гүй мөрийн хэш тогтвортой байна).
TEXT_KEYS = ["comment", "text", "body", "message", "content", "setgegdel",
             "comment_text", "commenttext", "comment_body", "commentbody", "comment_content",
             "commentcontent", "raw_message", "rawmessage", "msg"]
# Эдгээр талбартай бол өөр шинжгүйгээр ч сэтгэгдэл гэж үзэж болно
STRONG_TEXT_KEYS = {"comment", "setgegdel", "comment_text", "commenttext", "comment_body",
                    "commentbody", "comment_content", "commentcontent", "raw_message", "rawmessage"}
# Мэдээний жагсаалтын шинж (эдгээр олон бол сэтгэгдэл биш, мэдээ)
ARTICLE_KEYS = {"title", "headline", "slug", "thumbnail", "thumb", "image", "images", "cover",
                "excerpt", "summary", "category", "categories", "tags", "featured_image",
                "featuredimage", "image_url", "imageurl", "permalink", "views", "viewcount"}
NAME_KEYS = ["name", "author", "author_name", "authorname", "username", "user_name", "user",
             "nick", "nickname", "full_name", "fullname", "displayname", "display_name", "login"]
DATE_KEYS = ["date", "created", "created_at", "createdat", "time", "datetime", "posted",
             "timestamp", "date_created", "datecreated", "datepublished", "published_at",
             "publishedat", "created_date", "createddate", "date_added", "pubdate"]
ID_KEYS = ["id", "comment_id", "commentid", "cid", "_id", "uuid", "comment_uuid", "commentuuid"]
CHILD_KEYS = ["children", "replies", "child", "childs", "answers", "sub_comments",
              "subcomments", "reply", "comments", "responses"]


def _low(d):
    return {str(k).lower(): v for k, v in d.items()}


def _dict_text(low):
    for k in TEXT_KEYS:
        v = low.get(k)
        if isinstance(v, dict):                      # WP REST: {"rendered": "..."}
            v = v.get("rendered") or v.get("raw") or v.get("text") or v.get("html") or ""
        if isinstance(v, str) and v.strip():
            return v
    return ""


def _dict_scalar(low, keys):
    for k in keys:
        v = low.get(k)
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (str, int, float)) and str(v).strip():
            return str(v)
    return ""


def _dict_author(low):
    for k in NAME_KEYS:
        v = low.get(k)
        if isinstance(v, dict):
            lv = _low(v)
            v = (lv.get("name") or lv.get("username") or lv.get("displayname")
                 or lv.get("display_name") or lv.get("nickname") or lv.get("login") or "")
        if isinstance(v, str) and v.strip():
            return v
    return ""


def _plain(raw):
    """HTML/escape-тэй текстийг цэвэр нэг мөр текст болгоно."""
    t = html.unescape(raw or "")
    if "<" in t and ">" in t:
        t = BeautifulSoup(t, "lxml").get_text(" ", strip=True)
    return clean(re.sub(r"\s+", " ", t))


def _looks_comment_list(lst, hinted):
    """Энэ жагсаалт сэтгэгдлийн жагсаалт мөн үү (мэдээний жагсаалт биш)?"""
    dicts = [d for d in lst if isinstance(d, dict)]
    if not dicts or len(dicts) < 0.8 * len(lst):
        return False
    sample = dicts[:40]
    n = float(len(sample))
    has_text = strong = article = schema = 0
    for d in sample:
        low = _low(d)
        if str(low.get("@type", "")).lower() == "comment":
            schema += 1
        if _dict_text(low):
            has_text += 1
        if any(isinstance(low.get(k), (str, dict)) and low.get(k) for k in STRONG_TEXT_KEYS):
            strong += 1
        if len(ARTICLE_KEYS & set(low)) >= 2:
            article += 1
    if has_text < max(1, 0.6 * n):
        return False
    if article >= 0.5 * n and strong < 0.5 * n and schema < 0.5 * n:
        return False
    return bool(hinted or strong >= 0.6 * n or schema >= 0.6 * n)


def _find_comment_lists(node, hinted=False, depth=0, out=None):
    """JSON/JS бүтэц дотроос сэтгэгдлийн жагсаалтуудыг хайна."""
    if out is None:
        out = []
    if depth > 14 or len(out) > 20:
        return out
    if isinstance(node, list):
        if node and _looks_comment_list(node, hinted):
            out.append(node)
            return out                               # хариултуудыг мөр задлахдаа авна
        for x in node[:400]:
            if isinstance(x, (list, dict)):
                _find_comment_lists(x, hinted, depth + 1, out)
    elif isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, (list, dict)):
                _find_comment_lists(v, hinted or has_hint(str(k)), depth + 1, out)
    return out


def _rows_from_list(lst, out, seen, depth=0):
    for d in lst:
        if not isinstance(d, dict):
            continue
        low = _low(d)
        text = _plain(_dict_text(low))
        if len(text) >= 2:
            rid = _dict_scalar(low, ID_KEYS)
            key = rid or ("t" + text)
            if key not in seen:
                seen.add(key)
                out.append({"id": rid,
                            "text": text,
                            "author": clean(_plain(_dict_author(low))),
                            "date": clean(_dict_scalar(low, DATE_KEYS))})
        if depth < 5:                                # хариултууд (children/replies)
            for k in CHILD_KEYS:
                kids = low.get(k)
                if isinstance(kids, dict):           # {"data": [...]} хэлбэр
                    kids = next((v for v in kids.values() if isinstance(v, list)), None)
                if isinstance(kids, list) and kids:
                    _rows_from_list(kids, out, seen, depth + 1)
    return out


def rows_from_data(data, hinted=False):
    """Бүтэц доторх хамгийн том сэтгэгдлийн жагсаалтыг мөр болгоно."""
    best = []
    for lst in _find_comment_lists(data, hinted):
        rows = _rows_from_list(lst, [], set())
        if len(rows) > len(best):
            best = rows
    # ID давхардаж байвал (жишээ нь бүгд мэдээний ID-тай) найдваргүй -> текстийн хэш
    ids = [r["id"] for r in best if r["id"]]
    unreliable = len(ids) != len(set(ids))
    for r in best:
        if unreliable or not r["id"]:
            r["id"] = "h" + sha(r["text"])
    return best


def extract_js_comments(html_text, soup=None):
    """
    Хуудсан доторх <script>-ээс сэтгэгдэл уншина:
        var comments = [ { id: 1, name: "...", comment: "...", configs: {...} }, ... ];
        <script type="application/ld+json"> {"comment": [...]} </script>
        <script id="__NEXT_DATA__" type="application/json"> {...} </script>
    """
    if soup is None:
        soup = BeautifulSoup(html_text, "lxml")
    best = []
    for name, data in script_blobs(soup):
        rows = rows_from_data(data, hinted=has_hint(name))
        if len(rows) > len(best):
            best = rows
    return best


def extract_json_comments(body, hinted=True):
    """JSON хариунаас сэтгэгдлүүдийг ялгаж авна (мөн хүүхэд хариултуудыг нь)."""
    data = _loads_loose(body)
    if not isinstance(data, (list, dict)):
        return []
    return rows_from_data(data, hinted=hinted)


# --- Сэтгэгдлээ тусдаа хаягаас (AJAX) ачаалдаг сайтууд ------------------------

# Мэдээний дугаараас таамаглах түгээмэл хаягууд (сайт бүр өөрийн гэсэн хэлбэртэй)
ENDPOINT_TMPLS = [
    "{origin}/comments/{id}",             # shuurhai.mn
    "{origin}/comments?id={id}",          # isee.mn
    "{origin}/comment/{id}",
    "{origin}/c/{id}",
    "{origin}/a/{id}/comments/list?size=200",   # polit.mn, 24tsag.mn
    "{origin}/comments/list?id={id}",
    "{origin}/api/comments?id={id}",
    "{origin}/api/comments/{id}",
    "{origin}/comments/list/{id}",
]
# Хаягт нь харагддаггүй мэдээний дотоод дугаар (хуудсан дотроос)
PAGE_ID_RES = [
    re.compile(r'name=["\'](?:article_id|news_id|post_id|newsid|postid|nid|content_id)["\']'
               r'[^>]*value=["\'](\d{3,})'),
    re.compile(r'data-(?:news|post|article|content|item|entry|n)[-_]?id=["\'](\d{3,})'),
    re.compile(r'["\']?\b(?:newsId|news_id|postId|post_id|articleId|article_id|newsid|nid|contentId)'
               r'["\']?\s*[:=]\s*["\']?(\d{3,})'),
]


def page_ids(page_url, html_text=None):
    """Мэдээний дугаарууд: эхлээд хаягнаас, дараа нь хуудсан дотроос."""
    from urllib.parse import urlsplit
    sp = urlsplit(page_url)
    ids = []
    nums = re.findall(r"\d{3,}", sp.path) or re.findall(r"(?:^|&)\w*=(\d{3,})", sp.query)
    if nums:
        ids.append(nums[-1])
    if html_text:
        for rx in PAGE_ID_RES:
            for m in rx.finditer(html_text[:500000]):
                if m.group(1) not in ids:
                    ids.append(m.group(1))
                if len(ids) >= 3:
                    return ids
    return ids


def guess_comment_endpoints(page_url, only_tmpl=None, html_text=None):
    """Мэдээний дугаараар сэтгэгдлийн боломжит хаягуудыг үүсгэнэ -> [(загвар, хаяг), ...]"""
    m = re.match(r"(https?://[^/?#]+)", page_url)
    if not m:
        return []
    origin = m.group(1)
    ids = page_ids(page_url, html_text)
    tmpls = [only_tmpl] if only_tmpl else ENDPOINT_TMPLS
    out = []
    for nid in ids[:2]:
        for t in tmpls:
            u = t.format(origin=origin, id=nid)
            if all(u != x[1] for x in out):
                out.append((t, u))
    return out


def expand_comments_url(tmpl, page_url, html_text=None):
    """sites.json-ийн comments_url загварыг бодит хаяг болгоно ({origin} {id} {url})."""
    from urllib.parse import quote
    m = re.match(r"(https?://[^/?#]+)", page_url)
    origin = m.group(1) if m else ""
    nid = ""
    if "{id}" in tmpl:
        ids = page_ids(page_url, html_text)
        if not ids:
            return None
        nid = ids[0]
    return (tmpl.replace("{origin}", origin).replace("{id}", nid)
            .replace("{url}", quote(page_url, safe="")))


FRAG_ATTR_RE = re.compile(
    r'(?:src|href|data-src|data-href|data-load|data-endpoint|data-api|data-source|data-remote'
    r'|data-ajax[a-z-]*|data-[a-z-]*url[a-z-]*|data-[a-z-]*value|hx-get|ic-src)'
    r'\s*=\s*["\']([^"\']{3,300})["\']', re.I)
# Скрипт доторх хаяг: $('#comments').load('/comments/31299'), fetch("/api/comments?id=" + id)
SCRIPT_URL_RE = re.compile(
    r"""["'`]((?:https?://[^"'`\s<>]{3,160}?|/[^"'`\s<>]{0,160}?)(?:comment|setgegdel)"""
    r"""[^"'`\s<>]{0,160})["'`]""", re.I)
# Сэтгэгдэл НИЙТЛЭХ / санал өгөх гэх мэт хаягууд (уншихад хэрэггүй)
POSTISH_RE = re.compile(r"create|insert|save|submit|comment[-_]?post|/post\b|/add\b|delete|remove"
                        r"|edit|update|like|vote|report|feed|rss|guideline|rule|policy|journal"
                        r"|faq|help|login|register|captcha", re.I)


def find_fragment_urls(html_text, page_url, limit=4):
    """Сэтгэгдэл ачаалж буй туслах хаягуудыг (AJAX endpoint) таамаглана."""
    from urllib.parse import urljoin
    out = []
    page_base = page_url.split("#")[0].rstrip("/")

    def add(v):
        v = html.unescape(v.strip())
        if not v or "#" in v or v.lower().startswith(("javascript:", "mailto:", "data:", "tel:")):
            return
        if re.search(r"\.(jpg|jpeg|png|gif|webp|svg|css|js|mjs|woff2?|ico|mp4|mp3)($|\?)", v, re.I):
            return
        if re.search(r"\$\{|\{\{|\}\}|<%|\+", v) or POSTISH_RE.search(v):
            return
        full = urljoin(page_url, v)
        if not full.startswith("http") or full.rstrip("/") == page_base:
            return
        if full not in out:
            out.append(full)

    for v in FRAG_ATTR_RE.findall(html_text):
        if re.search(r"comment|setgegdel|сэтгэгдэл", v, re.I) or re.match(r"^/?c/\d+", v):
            add(v)
    ids = None
    for m in SCRIPT_URL_RE.finditer(html_text):
        v = m.group(1)
        if v.endswith(("=", "/")):
            # '/comments?id=' + newsId гэх мэт залгаас -> мэдээний дугаарыг залгана
            if ids is None:
                ids = page_ids(page_url, html_text)
            if ids:
                add(v + ids[0])
        else:
            add(v)
    out.sort(key=lambda u: (0 if re.search(r"\d", u) else 1, len(u)))
    return out[:limit]


def disqus_url(html_text, page_url):
    """Disqus ашигладаг сайтын сэтгэгдлийн хаяг (Disqus-ийн embed хуудас нь JSON агуулдаг)."""
    if "disqus" not in (html_text or "").lower():
        return None
    from urllib.parse import urlencode
    m = (re.search(r"//([a-z0-9-]+)\.disqus\.com/(?:embed|count)\.js", html_text, re.I)
         or re.search(r"disqus_shortname\s*=\s*['\"]([\w-]+)['\"]", html_text)
         or re.search(r"data-disqus-shortname=[\"']([\w-]+)[\"']", html_text))
    if not m or m.group(1).lower() in ("www", "disqus", "c", "a", "go", "help"):
        return None
    ident = re.search(r"(?:page\.identifier|disqus_identifier)\s*=\s*['\"]([^'\"]{1,200})['\"]",
                      html_text)
    purl = re.search(r"(?:page\.url|disqus_url)\s*=\s*['\"](https?://[^'\"]{1,300})['\"]", html_text)
    q = {"base": "default", "f": m.group(1).lower(), "t_u": purl.group(1) if purl else page_url,
         "s_o": "default"}
    if ident:
        q["t_i"] = ident.group(1)
    return "https://disqus.com/embed/comments/?" + urlencode(q)


def _title_of(h):
    m = re.search(r"<title[^>]*>(.*?)</title>", (h or "")[:40000], re.S | re.I)
    return clean(re.sub(r"\s+", " ", m.group(1))) if m else ""


def same_page(fr, raw):
    """Сервер ямар ч хаягт мэдээний хуудсыг өөрийг нь буцаадаг (catch-all) эсэх."""
    if "<html" not in (fr or "")[:3000].lower():
        return False
    t1 = _title_of(fr)
    return bool(t1) and t1 == _title_of(raw)


# --- RSS сэтгэгдлийн суваг (WordPress /comments/feed/) ------------------------

def feed_rows(xml_text):
    """RSS/Atom сувгаас сэтгэгдлүүдийг уншина."""
    try:
        soup = BeautifulSoup(xml_text, "xml")
    except Exception:
        soup = BeautifulSoup(xml_text, "lxml")
    out = []
    for it in soup.find_all(["item", "entry"]):
        def g(*names):
            for n in names:
                e = it.find(n)
                if e is not None:
                    v = e.get("href") if (n == "link" and e.get("href")) else e.get_text()
                    if v and v.strip():
                        return v.strip()
            return ""
        text = _plain(g("encoded", "content:encoded", "content", "description", "summary"))
        if len(text) < 2:
            continue
        cid = g("guid", "id", "link")
        out.append({"id": cid or "h" + sha(text), "text": text,
                    "author": clean(g("creator", "dc:creator", "name")),
                    "date": clean(g("pubDate", "published", "updated", "date")),
                    "page": g("link"), "title": ""})
    return out


def extract_feed(site, settings, session):
    """mode: "feed" - сайтын сэтгэгдлийн RSS сувгаас уншина (хамгийн хөнгөн арга)."""
    raw = fetch(site["feed_url"], settings, session)
    if not raw:
        return []
    out = []
    for r in feed_rows(raw):
        t = apply_emoji_filter(r["text"])
        if t:
            r["text"] = t
            out.append(r)
    return out


def find_comment_feed(origin, settings, session):
    """WordPress-ийн сэтгэгдлийн RSS суваг байгаа эсэх -> (хаяг, мөрүүд)"""
    for path in ("/comments/feed/", "/?feed=comments-rss2"):
        raw = fetch(origin + path, settings, session, quiet=True)
        if raw and re.search(r"<(?:rss|feed)\b", raw[:2000]):
            rows = feed_rows(raw)
            if rows:
                return origin + path, rows
    return None, []


# --- Мэдээний линк олох ---------------------------------------------------------

_TRACK_KEYS = re.compile(r"^(?:utm_\w+|fbclid|gclid|yclid|ref|from|source|share|amp|output|lang"
                         r"|replytocom)$", re.I)


def _keep_query(query):
    """Мэдээний ID агуулсан query-г үлдээнэ (?newsid=123), бусдыг (utm_...) хаяна."""
    from urllib.parse import parse_qsl, urlencode
    pairs = [(k, v) for k, v in parse_qsl(query) if not _TRACK_KEYS.match(k)]
    if not any(re.search(r"\d", v) for _, v in pairs):
        return ""
    return urlencode(pairs)


def guess_discover(url):
    """Жишээ мэдээний хаягаас нүүр хуудас + линкийн regex-ийг таамаглана."""
    from urllib.parse import urlsplit, parse_qsl
    m = re.match(r"(https?://[^/?#]+)", url)
    origin = m.group(1) if m else url
    sp = urlsplit(url)
    segs = [s for s in sp.path.split("/") if s]
    qpat = ""
    if sp.query:
        qp = []
        for k, v in parse_qsl(sp.query):
            if _TRACK_KEYS.match(k):
                continue
            qp.append(re.escape(k) + "=" + (r"\d+" if v.isdigit() else r"[^&#]+"))
        if qp:
            qpat = r"\?" + "&".join(qp)
    tail = qpat if qpat else "/?"
    if not segs:
        p = ("^" + re.escape(origin) + "/?" + qpat + "$") if qpat else \
            ("^" + re.escape(origin) + "/[^/?#]+/?$")
        return origin, p, p
    parts = []
    for i, s in enumerate(segs):
        last = (i == len(segs) - 1)
        if re.fullmatch(r"\d+", s):
            parts.append(r"\d+")
        elif last and qpat:
            parts.append(re.escape(s))                    # index.php?newsid=123
        elif last:
            if re.fullmatch(r"[a-z0-9]+", s):
                parts.append(r"[a-z0-9]{%d,%d}" % (max(1, len(s) - 2), len(s) + 4))
            else:
                parts.append(r"[A-Za-z0-9\-_%.Ѐ-ӿ]+")
        else:
            parts.append(re.escape(s))
    strict = "^" + re.escape(origin) + "/" + "/".join(parts) + tail + "$"
    loose_parts = parts if qpat else parts[:-1] + [r"[^/?#]+"]
    loose = "^" + re.escape(origin) + "/" + "/".join(loose_parts) + tail + "$"
    return origin, strict, loose


def _url_shape(u):
    """Линкийн 'хэлбэр' - мэдээ болон цэсний линкийг ялгахад ашиглана."""
    from urllib.parse import urlsplit, parse_qsl
    sp = urlsplit(u)
    segs = [x for x in sp.path.strip("/").split("/") if x]
    last = segs[-1] if segs else ""
    qk = tuple(sorted(k for k, _ in parse_qsl(sp.query)))
    return (len(segs), bool(re.search(r"\d", last)), min(len(last) // 8, 3), qk)


def discover_article_urls(origin, settings, session, limit=40):
    """
    Сайтын нүүр хуудаснаас мэдээний линкүүдийг олно.
    Хамгийн олон давтагдсан 'хэлбэр'-тэй линкүүдийг мэдээ гэж үзэн түрүүлж жагсаана
    (цэс, ангиллын линкүүд цөөн байдаг тул хойшоо орно).
    """
    from urllib.parse import urljoin, urlsplit
    raw = fetch(origin, settings, session)
    if not raw:
        return []
    soup = BeautifulSoup(raw, "lxml")
    host = urlsplit(origin).netloc.replace("www.", "")
    seen, cands = set(), []
    for a in soup.select("a[href]"):
        h = (a.get("href") or "").strip()
        if not h or h.startswith("#") or h.lower().startswith(("javascript:", "mailto:", "tel:")):
            continue
        sp = urlsplit(urljoin(origin, h))
        if sp.scheme not in ("http", "https"):
            continue
        if sp.netloc.replace("www.", "") != host:
            continue
        if re.search(r"\.(jpg|jpeg|png|gif|webp|svg|css|js|pdf|xml|rss|zip)$", sp.path, re.I):
            continue
        q = _keep_query(sp.query)                        # index.php?newsid=123 хэлбэрийг ч авна
        if len(sp.path.strip("/")) < 2 and not q:
            continue
        full = "%s://%s%s%s" % (sp.scheme, sp.netloc, sp.path, ("?" + q) if q else "")
        if full in seen:
            continue
        seen.add(full)
        cands.append(full)

    shapes = {}
    for u in cands:
        shapes[_url_shape(u)] = shapes.get(_url_shape(u), 0) + 1
    order = {u: i for i, u in enumerate(cands)}
    cands.sort(key=lambda u: (-shapes[_url_shape(u)], order[u]))
    return cands[:limit]


def pattern_from_links(origin, sample_url, links, min_group=2, max_prefix=3):
    r"""
    Сурсан мэдээ маань цөөхөн хэсэгт (жишээ нь зөвхөн /opinion/) байвал
    нүүр хуудсан дээрх хамгийн олон давтагдсан хэсгүүдийг нэгтгэж загвар үүсгэнэ.
    Жишээ: ^https://ikon\.mn/(n|opinion)/[a-z0-9]{2,8}/?$
    """
    from urllib.parse import urlsplit
    sp0 = urlsplit(sample_url)
    if sp0.query:
        return None
    segs = [x for x in sp0.path.strip("/").split("/") if x]
    if len(segs) < 2:
        return None
    last = segs[-1]
    if re.fullmatch(r"\d+", last):
        lastpat = r"\d+"
    elif re.fullmatch(r"[a-z0-9]+", last):
        lastpat = r"[a-z0-9]{%d,%d}" % (max(1, len(last) - 2), len(last) + 4)
    else:
        lastpat = r"[A-Za-z0-9\-_%.\u0400-\u04ff]+"

    groups = {}
    for l in links:
        p = [x for x in urlsplit(l).path.strip("/").split("/") if x]
        if len(p) != len(segs):
            continue
        if not re.fullmatch(lastpat, p[-1]):
            continue
        groups.setdefault("/".join(p[:-1]), []).append(l)

    good = [(k, v) for k, v in groups.items() if len(v) >= min_group]
    if not good:
        return None
    good.sort(key=lambda kv: -len(kv[1]))
    prefixes = [k for k, _ in good[:max_prefix]]
    alt = "|".join(re.escape(p) for p in prefixes)
    if len(prefixes) > 1:
        alt = "(?:%s)" % alt
    return "^" + re.escape(origin) + "/" + alt + "/" + lastpat + "/?$"


# --- Шинэ сайт таних -----------------------------------------------------------

def _caching_session_factory():
    """Хайлтын үед нэг хуудсыг давтан татахгүйн тулд хуваалцсан кэштэй session."""
    import threading
    cache, lock = {}, threading.Lock()

    class _CS(requests.Session):
        def get(self, url, **kw):
            key = (url, (kw.get("headers") or {}).get("X-Requested-With", ""))
            with lock:
                if key in cache:
                    return cache[key]
            r = requests.Session.get(self, url, **kw)
            _ = r.content
            with lock:
                cache[key] = r
            return r
    return _CS


def find_site_config(url, settings, session=None, name=None):
    """
    Линкээс сайтын тохиргоог автоматаар гаргана (sites.json-д БИЧИХГҮЙ).
    Буцаах: (block эсвэл None, info)   info = {url, n, src, samples}
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    session = session or requests.Session()
    if not re.match(r"https?://", url):
        url = "https://" + url.lstrip("/")
    host = re.sub(r"^https?://(www\.)?", "", url).split("/")[0].split("?")[0]
    name = name or host
    origin = re.match(r"(https?://[^/?#]+)", url).group(1)
    info = {"url": None, "n": 0, "src": "", "samples": []}
    base_filter = {"min_length": 2, "include_keywords": [], "exclude_keywords": []}

    # 1) WordPress REST API (хамгийн найдвартай, сайтын бүх шинэ сэтгэгдэл нэг дор)
    wp = fetch(origin + "/wp-json/wp/v2/comments?per_page=5", settings, session, quiet=True,
               timeout=settings.get("timeout", 25))
    if wp and wp.lstrip().startswith("["):
        rows = extract_json_comments(wp)
        if rows:
            info.update(url=origin, n=len(rows), src="wordpress",
                        samples=[r["text"][:130] for r in rows[:3]])
            return ({"name": name, "enabled": True, "mode": "wordpress", "base_url": origin,
                     "per_page": 20, "newest_first": True, "filter": base_filter}, info)

    # 2) Сэтгэгдлийн RSS суваг (WordPress REST хаалттай ч энэ нь ихэвчлэн нээлттэй)
    feed_url, frows = find_comment_feed(origin, settings, session)
    feed_block = None
    if feed_url:
        feed_block = {"name": name, "enabled": True, "mode": "feed", "feed_url": feed_url,
                      "newest_first": True, "filter": base_filter}
        if len(frows) >= 2:
            info.update(url=feed_url, n=len(frows), src="feed",
                        samples=[r["text"][:130] for r in frows[:3]])
            return feed_block, info

    # 3) Мэдээнүүдийг зэрэг шалгаж сэтгэгдэлтэйг нь олно
    all_links = discover_article_urls(origin, settings, session, limit=200)
    cands = []
    if len(url.rstrip("/")) > len(origin):
        cands.append(url)
    # Хамгийн түгээмэл 3 хэлбэрийн линкийг ээлжлүүлнэ (жишээ нь /user/123 олон байлаа ч
    # бүх оролдлогоо түүнд зарцуулахгүй, /2155/post-title хэлбэрийг ч шалгана)
    groups, order = {}, []
    for u in all_links:
        k = _url_shape(u)
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(u)
    mixed = []
    top = order[:3]
    for i in range(max([len(groups[k]) for k in top] or [0])):
        for k in top:
            if i < len(groups[k]):
                mixed.append(groups[k][i])
    for k in order[3:]:
        mixed += groups[k]
    cands += [a for a in mixed if a not in cands]
    cands = cands[:int(settings.get("add_max_tries", 24))]
    log("   %d мэдээ шалгаж байна (сэтгэгдэлтэйг нь хайна)..." % len(cands))

    CS = _caching_session_factory()
    shared_fails = {}
    budget = time.time() + float(settings.get("add_budget", 300))

    def work(cand, min_items):
        if time.time() > budget:
            return cand, [], "", None
        probe = {"name": name, "mode": "auto", "title_selector": "h1", "min_items": min_items,
                 "_quiet": True, "_tmpl_fails": shared_fails}
        sess = CS()
        try:
            _, rows, src = harvest(cand, probe, settings, sess)
        except Exception:
            return cand, [], "", None
        finally:
            sess.close()
        if len(rows) >= 3 and len({r["text"] for r in rows}) <= 1:
            rows = []                                   # бүх текст ижил = товчны шошго
        return cand, rows, src, probe

    best = None
    for min_items in (2, 1):
        with ThreadPoolExecutor(max_workers=int(settings.get("add_workers", 4))) as ex:
            futs = [ex.submit(work, c, min_items) for c in cands]
            for f in as_completed(futs):
                cand, rows, src, probe = f.result()
                if len(rows) >= min_items and (best is None or len(rows) > best[0]):
                    best = (len(rows), cand, rows, src, probe)
                if best and best[0] >= 2:
                    for g in futs:
                        g.cancel()
                    break
        if best:
            break
        if min_items == 2:
            log("   2+ сэтгэгдэлтэй мэдээ олдсонгүй, ганц сэтгэгдэлтэйг ч зөвшөөрч дахин шалгаж байна")

    if not best:
        if feed_block:                                  # RSS-д ганц сэтгэгдэл байсан
            info.update(url=feed_url, n=len(frows), src="feed",
                        samples=[r["text"][:130] for r in frows[:3]])
            return feed_block, info
        return None, info

    n, found_url, rows, src, probe = best
    info.update(url=found_url, n=n, src=src, samples=[r["text"][:130] for r in rows[:3]])

    # Мэдээний линкийн загвар нүүр хуудсан дээр хэр олон линктэй таарч байгааг шалгана
    _, pattern, loose = guess_discover(found_url)
    hits = sum(1 for l in all_links if re.match(pattern, l))
    if hits < 3:
        loose_hits = sum(1 for l in all_links if re.match(loose, l))
        if loose_hits > hits:
            pattern, hits = loose, loose_hits
    if hits < 10 and all_links:
        # Сурсан мэдээ маань цөөхөн хэсэгт байжээ. Нүүр хуудсан дээрх бусад
        # ижил хэлбэрийн хэсгүүдийг нэгтгэж илүү өргөн загвар үүсгэе.
        p2 = pattern_from_links(origin, found_url, all_links)
        if p2:
            h2 = sum(1 for l in all_links if re.match(p2, l))
            if h2 > hits:
                pattern, hits = p2, h2
    info["pattern"], info["pattern_hits"] = pattern, hits

    block = {
        "name": name,
        "enabled": True,
        "mode": "auto",
        "newest_first": True,
        "title_selector": "h1",
        "discover": {"from": [origin + "/"], "link_selector": "a[href]",
                     "link_pattern": pattern, "max_pages": 20},
        "pages": [found_url],
        "filter": base_filter,
    }
    det = (probe or {}).get("comment") or {}
    if det.get("item"):
        block["comment"] = {k: det.get(k, "") for k in
                            ("item", "text", "author", "date", "id_selector", "id_attr")}
    if (probe or {}).get("_tmpl"):
        block["comments_url"] = probe["_tmpl"]          # сэтгэгдлийн хаягийн загвар
    return block, info


def cmd_add(url, cfg, settings, name=None):
    """--add: линк өгөхөд сайтыг автоматаар таниад sites.json руу нэмнэ."""
    if not re.match(r"https?://", url):
        url = "https://" + url.lstrip("/")
    host = re.sub(r"^https?://(www\.)?", "", url).split("/")[0].split("?")[0]
    name = name or host
    if any(s.get("name") == name for s in cfg.get("sites", [])):
        log("'%s' аль хэдийн sites.json дотор байна. Нэрийг --name-ээр өөрчилнө үү." % name)
        return
    log("Шалгаж байна: %s" % url)
    block, info = find_site_config(url, settings, name=name)
    if not block:
        log("Энэ сайтаас сэтгэгдэл олж чадсангүй.")
        log("Шалтгаан: (а) шалгасан мэдээнүүдэд сэтгэгдэл байхгүй, эсвэл")
        log("          (б) сэтгэгдэл нь Facebook-ээр эсвэл нэвтэрсэн хэрэглэгчид л харагддаг.")
        log("-> Сэтгэгдэлтэй ТОДОРХОЙ мэдээний линкийг шууд өгч үзнэ үү.")
        return

    mode = block["mode"]
    log("Сэтгэгдэл олдлоо: %d ширхэг  (%s)" % (info["n"], info["url"]))
    if mode == "wordpress":
        log("   арга : WordPress API - сайтын бүх шинэ сэтгэгдэл нэг дор (selector хэрэггүй)")
    elif mode == "feed":
        log("   арга : сэтгэгдлийн RSS суваг - %s" % block["feed_url"])
    else:
        det = block.get("comment") or {}
        if det.get("item"):
            log("   блок  : %s" % det["item"])
            log("   текст : %s" % (det.get("text") or "(блок бүхэлдээ)"))
            log("   ID    : %s [%s]" % (det.get("id_selector") or "(блок дээр)",
                                        det.get("id_attr") or "текстийн хэш"))
        else:
            log("   бүтэц : хуудсан доторх JS/JSON өгөгдлөөс уншина (selector хэрэггүй)")
        if info["src"].startswith("http"):
            log("   эх сурвалж: %s" % info["src"])
        if block.get("comments_url"):
            log("   сэтгэгдлийн хаяг: %s" % block["comments_url"])
        log("   мэдээний линкийн загвар: %s  (нүүрэн дээр %d таарлаа)"
            % (info.get("pattern"), info.get("pattern_hits", 0)))
    for t in info["samples"][:3]:
        log("   жишээ: %s" % t)

    cfg.setdefault("sites", []).append(block)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    log("OK: '%s' sites.json-д нэмэгдлээ." % name)
    log("    Шалгах:  python forwarder.py --site %s --once --dry-run" % name)


def harvest(url, site, settings, session):
    """
    Нэг хуудаснаас сэтгэгдэл цуглуулна:
      1) HTML болон <script> доторх өгөгдлөөс,
      2) олдохгүй бол сэтгэгдлээ тусдаа хаягаас (AJAX, Disqus) ачаалдаг эсэхийг шалгана.
    Буцаах: (title, comments, source)
    """
    raw = fetch(url, settings, session)
    if not raw:
        return "", [], "error"
    title, cs = extract_comments(raw, site, url)
    if cs:
        return title, cs, "page"
    if not site.get("follow_ajax", True):
        return title, [], "empty"

    cands, have = [], set()

    def add(t, u):
        if u and u not in have:
            have.add(u)
            cands.append((t, u))

    if site.get("comments_url"):                     # sites.json-д заасан сэтгэгдлийн хаяг
        add(None, expand_comments_url(site["comments_url"], url, raw))
    tmpl = site.get("_tmpl")
    if tmpl:                                         # өмнө нь ажилласан загварыг эхэлж оролдоно
        for t, u in guess_comment_endpoints(url, only_tmpl=tmpl, html_text=raw):
            add(t, u)
    # Цээжилсэн загвар энэ хаягт тохирохгүй байж болно (жишээ нь дугааргүй хаяг),
    # тиймээс хуудсан доторх холбоос/скриптээс ҮРГЭЛЖ давхар хайна.
    for u in find_fragment_urls(raw, url):
        add(None, u)
    add(None, disqus_url(raw, url))
    if not tmpl and site.get("probe_endpoints", True) and site.get("_probe_fail", 0) < 3:
        for t, u in guess_comment_endpoints(url, html_text=raw):
            add(t, u)

    fails = site.setdefault("_tmpl_fails", {})
    for t, frag in cands:
        if t and fails.get(t, 0) >= 2:
            continue                                 # энэ загвар өмнө нь 2 удаа бүтэлгүйтсэн
        fr = fetch(frag, settings, session, quiet=True, xhr=True, referer=url)
        if not fr or same_page(fr, raw):
            if t:
                fails[t] = fails.get(t, 0) + 1
            continue
        _, cs2 = extract_comments(fr, site, url, title_override=title, fragment=True)
        if cs2:
            if t:
                site["_tmpl"] = t                    # энэ сайтын хаягийн загварыг цээжиллээ
            return title, cs2, frag

    site["_probe_fail"] = site.get("_probe_fail", 0) + 1
    return title, [], "empty"


# ---------------------------------------------------------------- шүүлтүүр

def passes_filter(cm, site):
    f = site.get("filter") or {}
    text = cm["text"]
    if len(text) < int(f.get("min_length", 1)):
        return False
    low = text.lower()
    inc = [k.lower() for k in f.get("include_keywords", []) if k.strip()]
    exc = [k.lower() for k in f.get("exclude_keywords", []) if k.strip()]
    if inc and not any(k in low for k in inc):
        return False
    if exc and any(k in low for k in exc):
        return False
    return True


# ---------------------------------------------------------------- Telegram

def tg_creds(cfg):
    """
    Ботын токен, сувгийн ID-г дараах дарааллаар олно:
      1) орчны хувьсагч TG_BOT_TOKEN / TG_CHAT_ID  (GitHub Actions гэх мэт үүлэн орчинд)
      2) secrets.json файл                          (энэ компьютер дээр, git-д ордоггүй)
      3) sites.json доторх telegram хэсэг            (хуучин хэлбэр)
    """
    tg = cfg.get("telegram", {})
    token = os.environ.get("TG_BOT_TOKEN", "").strip()
    chat = os.environ.get("TG_CHAT_ID", "").strip()
    if not token or not chat:
        sp = os.path.join(BASE_DIR, "secrets.json")
        if os.path.exists(sp):
            try:
                with open(sp, encoding="utf-8") as f:
                    sec = json.load(f)
                token = token or str(sec.get("bot_token", "")).strip()
                chat = chat or str(sec.get("chat_id", "")).strip()
            except Exception as e:
                log("! secrets.json уншиж чадсангүй: %s" % e)
    token = token or str(tg.get("bot_token", "")).strip()
    chat = chat or str(tg.get("chat_id", "")).strip()
    return token, chat


class _PinnedAdapter(HTTPAdapter):
    """IP-гээр шууд холбогдоод SNI/сертификатыг api.telegram.org нэрээр шалгана."""

    def init_poolmanager(self, *a, **kw):
        kw["server_hostname"] = TG_HOST
        kw["assert_hostname"] = TG_HOST
        return super().init_poolmanager(*a, **kw)


def tg_call(cfg, method, payload):
    """
    Telegram Bot API дуудлага.
    Зарим сүлжээнд api.telegram.org-ийн DNS буруу/хаагдсан IP буцаадаг тул
    эхлээд ердийн нэрээр, дараа нь мэдэгдэж буй IP-үүдээр ээлжлэн оролдоно.
    """
    global _TG_ENDPOINT
    settings = cfg.get("settings", {})
    token, _chat = tg_creds(cfg)
    proxy = settings.get("proxy") or None
    proxies = {"http": proxy, "https": proxy} if proxy else None
    timeout = int(settings.get("tg_timeout", 8))
    max_attempts = int(settings.get("tg_attempts", 15))

    endpoints = []
    if _TG_ENDPOINT is not None:
        endpoints.append(_TG_ENDPOINT)          # өмнө нь ажилласан хаягийг эхэлж оролдоно
    if None not in endpoints:
        endpoints.append(None)                  # ердийн DNS
    endpoints.extend(ip for ip in TG_FALLBACK_IPS if ip not in endpoints)

    last_err, tried = None, 0
    while tried < max_attempts:
        for ep in endpoints:
            if tried >= max_attempts:
                break
            tried += 1
            s = requests.Session()
            if ep:
                s.mount("https://", _PinnedAdapter())
                url = "https://%s/bot%s/%s" % (ep, token, method)
                headers = {"Host": TG_HOST}
            else:
                url = "https://%s/bot%s/%s" % (TG_HOST, token, method)
                headers = {}
            try:
                r = s.post(url, data=payload, headers=headers,
                           timeout=timeout, proxies=proxies)
                _TG_ENDPOINT = ep               # ажилласан хаягийг цээжилнэ
                return r.json()
            except Exception as e:
                last_err = e
            finally:
                s.close()
        time.sleep(1)
    log("  ! Telegram-д %d удаа оролдсон ч холбогдож чадсангүй: %s" % (tried, last_err))
    return None


def tg_send(cfg, text, session=None):
    tg = cfg.get("telegram", {})
    token, chat_id = tg_creds(cfg)
    if not token or not chat_id:
        log("! Ботын токен/сувгийн ID олдсонгүй.")
        log("  -> secrets.json файлд эсвэл TG_BOT_TOKEN / TG_CHAT_ID орчны хувьсагчид бичнэ үү.")
        return False
    payload = {
        "chat_id": chat_id,
        "text": text[:TG_LIMIT],
        "parse_mode": "HTML",
        "disable_web_page_preview": bool(tg.get("disable_web_page_preview", True)),
    }
    for attempt in range(3):
        j = tg_call(cfg, "sendMessage", payload)
        if j is None:
            time.sleep(3 * (attempt + 1))
            continue
        if j.get("ok"):
            return True
        if j.get("error_code") == 429:                        # хэт олон илгээлт
            wait = j.get("parameters", {}).get("retry_after", 5)
            log("  ... Telegram хүлээхийг хүслээ (%ss)" % wait)
            time.sleep(wait + 1)
            continue
        log("  ! Telegram алдаа: %s" % j.get("description"))
        return False
    return False


def format_message(cm, site, cfg):
    e = html.escape
    st = cfg.get("settings", {})
    parts = []
    if st.get("show_site", True):
        parts.append("\U0001F4AC <b>%s</b>" % e(site.get("name", "")))
    # Мэдээний гарчиг/линкийг үзүүлэх эсэх (үндсэн: ҮГҮЙ — зөвхөн сэтгэгдлийн текст)
    if st.get("show_link", False):
        title = cm.get("title") or site.get("name", "")
        if cm.get("page") and title:
            parts.append('\U0001F4F0 <a href="%s">%s</a>'
                         % (e(cm["page"], quote=True), e(title[:180])))
        elif cm.get("page"):
            parts.append(e(cm["page"]))
    if parts:
        parts.append("")
    body = cm["text"]
    if len(body) > 2500:
        body = body[:2500] + "..."
    parts.append(e(body))
    meta = []
    if st.get("include_author", False) and cm.get("author"):
        meta.append("\U0001F464 %s" % e(cm["author"]))
    # Огноог үзүүлэх эсэх (үндсэн: ҮГҮЙ)
    if st.get("show_date", False) and cm.get("date"):
        meta.append("\U0001F551 %s" % e(cm["date"]))
    if meta:
        parts.append("")
        parts.append(" · ".join(meta))
    return "\n".join(parts)


# ---------------------------------------------------------------- үндсэн урсгал

def run_site(site, cfg, session, args):
    name = site.get("name", "site")
    settings = cfg.get("settings", {})
    state = load_state(name)
    sent = 0

    log("-> %s" % name)

    counts, ok_pages, found = {}, set(), []
    if site.get("mode") == "wordpress":
        comments = extract_wordpress(site, settings, session)
        pages_scanned = 1
    elif site.get("mode") == "feed":
        comments = extract_feed(site, settings, session)
        pages_scanned = 1
    else:
        d = site.get("discover") or {}
        max_pages = int(d.get("max_pages", 15))
        counts = {}
        found = discover_links(site, settings, session, counts)
        pages = list(site.get("pages", []))
        if counts and site.get("use_counts", True):
            # Нүүр хуудсан дээр сэтгэгдлийн тоо харагддаг сайт: тоо нь ӨӨРЧЛӨГДСӨН мэдээг л
            # нээнэ. Ингэснээр хуучин мэдээн дээрх шинэ сэтгэгдлийг ч алдахгүй, хүсэлт цөөн.
            stored = load_counts(name)
            changed, unknown = [], []
            for u in found[:int(d.get("max_scan", 80))]:
                if u in counts:
                    if counts[u] > 0 and stored.get(u) != counts[u]:
                        changed.append(u)
                else:
                    unknown.append(u)
            pages += changed + unknown[:max_pages]
            skipped = len(found[:int(d.get("max_scan", 80))]) - len(changed) - len(unknown)
        else:
            pages += found[:max_pages]
            skipped = 0
        seen_pages, uniq = set(), []
        for p in pages:
            if p not in seen_pages:
                seen_pages.add(p)
                uniq.append(p)
        pages = uniq
        comments, pages_scanned = [], 0
        ok_pages = set()
        told = False
        for url in pages:
            pages_scanned += 1
            _, cs, src = harvest(url, site, settings, session)
            if src != "error":
                ok_pages.add(url)
            if cs and src.startswith("http") and not told:
                log("   сэтгэгдлийг тусдаа хаягаас уншиж байна: %s" % src)
                told = True
            comments.extend(cs)
            time.sleep(settings.get("request_delay_seconds", 1.0))
        if skipped:
            log("   (%d мэдээний сэтгэгдлийн тоо өөрчлөгдөөгүй тул алгаслаа)" % skipped)

    # шинэ сэтгэгдлүүдийг ялгах.
    # ID-аас гадна (хуудас + текст)-ийн хэшээр давхар шалгана: сайт бүтцээ өөрчилж
    # ID-ний хэлбэр солигдсон ч ижил сэтгэгдэл дахин илгээгдэхгүй.
    prefix = site.get("key_prefix", name)
    fresh, batch = [], set()
    for cm in comments:
        key = "%s|%s" % (prefix, cm["id"])
        tkey = None
        if not str(cm["id"]).startswith("h"):
            tkey = "%s|t:%s" % (prefix, sha("%s|%s" % (cm.get("page", ""), cm["text"])))
        if key in state or key in batch or (tkey and (tkey in state or tkey in batch)):
            continue
        batch.add(key)
        if tkey:
            batch.add(tkey)
        fresh.append(((key, tkey), cm))

    log("   %d хуудас, %d сэтгэгдэл, шинэ: %d" % (pages_scanned, len(comments), len(fresh)))

    # Ихэнх сайт шинээс хуучин руу жагсаадаг -> хуучнаас нь эхлэн постлохын тулд эргүүлнэ
    if site.get("newest_first", True):
        fresh.reverse()

    def mark(keys):
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for k in keys:
            if k:
                state[k] = stamp

    def store_counts():
        """Бүрэн боловсруулсан мэдээнүүдийн сэтгэгдлийн тоог хадгална."""
        if site.get("mode") in ("wordpress", "feed") or not counts:
            return
        # Илгээгдээгүй (хязгаарт хүрсэн) сэтгэгдэлтэй мэдээний тоог хадгалахгүй -
        # дараагийн удаа дахин нээж үлдсэнийг нь илгээнэ.
        pending = {cm.get("page") for keys, cm in fresh
                   if not all(k in state for k in keys if k)}
        stored = load_counts(name)
        for u in ok_pages:
            if u in counts and u not in pending:
                stored[u] = counts[u]
        keep = set(found)
        save_counts(name, {u: n for u, n in stored.items() if u in keep})

    if args.seed:
        for keys, _ in fresh:
            mark(keys)
        save_state(name, state)
        store_counts()
        log("   OK: %d сэтгэгдлийг 'уншсан' гэж тэмдэглэлээ (илгээгээгүй)" % len(fresh))
        return 0

    cap = args.limit if args.limit is not None else int(settings.get("max_send_per_run", 20))

    for keys, cm in fresh:
        if sent >= cap:
            log("   ... хязгаарт хүрлээ (%d). Үлдсэнийг дараагийн удаа илгээнэ." % cap)
            break
        if not passes_filter(cm, site):
            if not args.dry_run:
                mark(keys)
            continue
        msg = format_message(cm, site, cfg)
        if args.dry_run:
            print("\n--- ИЛГЭЭХ БАЙСАН МЭДЭЭЛЭЛ ---\n%s\n" % msg)
            ok = True
        else:
            ok = tg_send(cfg, msg, session)
        if ok:
            sent += 1
            if not args.dry_run:                # --dry-run үед юу ч тэмдэглэхгүй
                mark(keys)
                state = save_state(name, state)  # давхар илгээхээс сэргийлж тухай бүрд хадгална
                time.sleep(settings.get("send_delay_seconds", 3))
        else:
            log("   ! илгээж чадсангүй, дараагийн удаа дахин оролдоно")
            break

    if not args.dry_run:
        save_state(name, state)
        store_counts()
    return sent


# ---------------------------------------------------------------- шинэ сайт судлах

def inspect(url, settings):
    """Шинэ сайт нэмэхэд туслах: сэтгэгдэл байж болзошгүй блокуудыг олж, selector санал болгоно."""
    session = requests.Session()
    raw = fetch(url, settings, session)
    if not raw:
        return
    print("\n=== АВТОМАТ ТАНИЛТ: %s ===" % url)
    det = detect_selectors(raw)
    if det:
        print("Сэтгэгдэл олдлоо: %d ширхэг\n" % det["count"])
        print(json.dumps({"comment": {"item": det["item"], "text": det["text"],
                                      "author": det["author"], "date": det["date"],
                                      "id_selector": det["id_selector"],
                                      "id_attr": det["id_attr"]}},
                         ensure_ascii=False, indent=2))
        for s in det["samples"]:
            print("   жишээ: %s" % s)
        print("\n(Үүнийг гараар хуулах шаардлагагүй - 'python forwarder.py --add %s' гэвэл өөрөө бичнэ.)" % url)
    else:
        print("Автоматаар олж чадсангүй. Доорх жагсаалтаас гараар сонгоно уу.")

    soup = BeautifulSoup(raw, "lxml")
    hint = re.compile(r"comment|setgegdel|reply|discus|otziv|review|сэтгэгдэл", re.I)

    groups = {}
    for el in soup.find_all(True):
        classes = el.get("class") or []
        cls = " ".join(classes)
        idv = el.get("id") or ""
        if not hint.search(cls + " " + idv):
            continue
        if not classes:
            continue
        sel = "." + ".".join(classes[:2])
        g = groups.setdefault(sel, {"count": 0, "samples": []})
        g["count"] += 1
        t = clean(el.get_text(" ", strip=True))
        if 15 < len(t) < 400 and len(g["samples"]) < 2:
            g["samples"].append(t[:200])

    print("\n=== %s ===" % url)
    if not groups:
        print("Сэтгэгдэл шууд HTML дотроос олдсонгүй.")
        print("-> JS-ээр ачаалдаг байх магадлалтай (Disqus, Facebook comments гэх мэт).")
        print("-> Хөтчийн F12 -> Network хэсгээс сэтгэгдэл татаж буй хүсэлтийг олж, тэр URL-ийг pages-д бичнэ үү.")
    else:
        print("Магадлалтай selector-ууд (давтагдсан тоо нь сэтгэгдлийн тоотой ойролцоо байх ёстой):\n")
        for sel, g in sorted(groups.items(), key=lambda kv: -kv[1]["count"])[:15]:
            print("  %-45s  x%d" % (sel, g["count"]))
            for s in g["samples"]:
                print("       - %s" % s)
        print("\nЭдгээрээс сэтгэгдэл бүрийг бүхэлд нь агуулсныг comment.item болгож,")
        print("зөвхөн текстийг агуулсан дотоод нэгийг comment.text болгож sites.json-д бичнэ үү.")

    # WordPress эсэхийг шалгах
    m = re.match(r"(https?://[^/]+)", url)
    if m:
        wp = fetch(m.group(1) + "/wp-json/wp/v2/comments?per_page=1", settings, session, quiet=True)
        if wp and wp.strip().startswith("["):
            print("\nOK: Энэ сайт WordPress REST API-тай! Хамгийн хялбар тохиргоо:")
            print('   {"name": "...", "mode": "wordpress", "base_url": "%s"}' % m.group(1))


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def cmd_list(cfg):
    """Тохируулсан сайтуудыг жагсаана."""
    sites = cfg.get("sites", [])
    if not sites:
        log("Сайт алга. Нэмэх:  python forwarder.py --add https://сайт.mn/")
        return
    print("")
    print("  %-3s %-16s %-10s %-9s %s" % ("", "САЙТ", "ГОРИМ", "УНШСАН", "ХАЯГ"))
    print("  " + "-" * 74)
    for st in sites:
        name = st.get("name", "?")
        on = st.get("enabled", True)
        seen = len(load_state(name))
        d = st.get("discover") or {}
        src = (d.get("from") or [st.get("base_url", "")])
        src = src[0] if src else ""
        print("  %-3s %-16s %-10s %-9d %s"
              % ("ON " if on else "off", name, st.get("mode", "auto"), seen, src))
    print("")
    print("  Зөвхөн нэгийг үлдээх:   python forwarder.py --only <нэр>")
    print("  Нэгийг унтраах:         python forwarder.py --disable <нэр>")
    print("  Буцааж асаах:           python forwarder.py --enable <нэр>")
    print("")


def cmd_toggle(cfg, name, mode):
    """
    mode: "only"    -> зөвхөн энэ сайтыг үлдээж бусдыг унтраана
          "enable"  -> энэ сайтыг асаана
          "disable" -> энэ сайтыг унтраана
    """
    sites = cfg.get("sites", [])
    names = [st.get("name", "") for st in sites]
    if name not in names:
        log("'%s' нэртэй сайт олдсонгүй." % name)
        log("Байгаа сайтууд: %s" % ", ".join(names))
        return
    for st in sites:
        if mode == "only":
            st["enabled"] = (st.get("name") == name)
        elif st.get("name") == name:
            st["enabled"] = (mode == "enable")
    save_config(cfg)
    on = [st.get("name") for st in sites if st.get("enabled", True)]
    log("Одоо асаалттай: %s" % (", ".join(on) if on else "(нэг ч байхгүй)"))
    log("Унтраалттай:   %s" % (", ".join(n for n in names if n not in on) or "(байхгүй)"))


# Эдгээр файл git pull-ээр өөрчлөгдвөл (шинэ код ирвэл) үүлэн дээрх давталт дуусч,
# дараагийн ажиллагаа нь шинэ кодоор эхэлнэ (.github/chain.py гинж).
CODE_FILES = ("forwarder.py", "requirements.txt",
              os.path.join(".github", "workflows", "comment2tg.yml"),
              os.path.join(".github", "chain.py"))


def code_fingerprint():
    h = hashlib.sha1()
    for rel in CODE_FILES:
        try:
            with open(os.path.join(BASE_DIR, rel), "rb") as f:
                h.update(f.read())
        except Exception:
            h.update(b"-")
    return h.hexdigest()


def git_sync():
    """
    Үүлэн дээр ажиллаж байхад 'уншсан' тэмдэглэгээг репод буцааж хадгална.
    Ингэснээр ажиллагаа тасарсан ч сэтгэгдэл давхар илгээгдэхгүй.
    """
    def g(*args):
        return subprocess.run(["git"] + list(args), cwd=BASE_DIR,
                              capture_output=True, text=True, encoding="utf-8")
    try:
        # Эхлээд ҮРГЭЛЖ татаж авна: ингэснээр sites.json дээрх шинэ тохиргоо
        # (сайт сольсон гэх мэт) ажиллаж байгаа давталтад шууд хүрнэ.
        g("pull", "--rebase", "--autostash")
        g("add", "state")
        if g("diff", "--cached", "--quiet").returncode == 0:
            return                                   # илгээх шинэ тэмдэглэгээ алга
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        g("commit", "-m", "state: %s" % stamp)
        g("pull", "--rebase", "--autostash")
        r = g("push")
        if r.returncode != 0:
            log("   ! state-ийг хадгалж чадсангүй: %s" % (r.stderr or "").strip()[:160])
    except Exception as e:
        log("   ! git алдаа: %s" % e)


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description="Сайтын сэтгэгдлийг Telegram руу дамжуулагч")
    ap.add_argument("--once", action="store_true", help="нэг удаа шалгаад дуусах (үндсэн горим)")
    ap.add_argument("--loop", action="store_true", help="тасралтгүй давтаж ажиллах")
    ap.add_argument("--seed", action="store_true", help="одоо байгаа бүгдийг 'уншсан' болгох, юу ч илгээхгүй")
    ap.add_argument("--dry-run", action="store_true", help="илгээхгүй, зөвхөн дэлгэц дээр харуулах")
    ap.add_argument("--limit", type=int, default=None, help="энэ удаа хамгийн ихдээ N сэтгэгдэл илгээх")
    ap.add_argument("--site", default=None, help="зөвхөн энэ нэртэй сайтыг ажиллуулах")
    ap.add_argument("--add", metavar="URL", default=None,
                    help="ШИНЭ САЙТ НЭМЭХ: сэтгэгдэлтэй мэдээний линк өгөхөд автоматаар таниад sites.json-д бичнэ")
    ap.add_argument("--name", default=None, help="--add хийхэд өгөх сайтын нэр (үндсэн: домэйн)")
    ap.add_argument("--inspect", metavar="URL", default=None, help="шинэ сайтын selector-ийг гараар судлах")
    ap.add_argument("--test-telegram", action="store_true", help="Telegram холболт шалгах")
    ap.add_argument("--max-runtime", type=int, default=0, metavar="МИНУТ",
                    help="давталтыг энэ хугацааны дараа цэвэрхэн зогсоох (үүлэн орчинд)")
    ap.add_argument("--git-sync", action="store_true",
                    help="мөчлөг бүрийн дараа state-ээ git репод хадгалах (үүлэн орчинд)")
    ap.add_argument("--list", action="store_true", help="тохируулсан сайтуудыг жагсаах")
    ap.add_argument("--only", metavar="НЭР", default=None,
                    help="ЗӨВХӨН энэ сайтыг үлдээж бусдыг унтраах")
    ap.add_argument("--enable", metavar="НЭР", default=None, help="сайтыг асаах")
    ap.add_argument("--disable", metavar="НЭР", default=None, help="сайтыг унтраах")
    ap.add_argument("--config", default=None, help="өөр тохиргооны файл ашиглах (default: sites.json)")
    args = ap.parse_args()

    try:
        cfg = load_config(args.config)
    except ValueError as e:
        # Үүлэн дээр sites.json эвдэрсэн бол (гараар засахад таслал мартах гэх мэт) унахгүй:
        # засвар push хийгдэхийг хүлээгээд өөрөө үргэлжилнэ.
        if not (args.loop and args.git_sync):
            raise
        log("! sites.json-д алдаа байна, засвар ирэхийг хүлээнэ: %s" % e)
        cfg = {}
    settings = cfg.get("settings", {})
    set_emoji_filter(cfg)
    session = requests.Session()

    if args.list:
        cmd_list(cfg)
        return

    for mode, val in (("only", args.only), ("enable", args.enable), ("disable", args.disable)):
        if val:
            cmd_toggle(cfg, val, mode)
            return

    if args.add:
        cmd_add(args.add, cfg, settings, args.name)
        return

    if args.inspect:
        inspect(args.inspect, settings)
        return

    if args.test_telegram:
        ok = tg_send(cfg, "<b>comment2tg</b> холбогдлоо.\nСувагт бот зөв ажиллаж байна.", session)
        log("Telegram тест: %s" % ("АМЖИЛТТАЙ" if ok else "БҮТЭЛГҮЙ"))
        return

    def select_sites(c):
        if args.site:
            # Нэрээр нь шууд заасан бол унтраалттай байсан ч ажиллуулна (турших боломжтой байх ёстой)
            return [x for x in c.get("sites", []) if x.get("name") == args.site]
        return [x for x in c.get("sites", []) if x.get("enabled", True)]

    def cfg_fingerprint():
        try:
            with open(args.config or CONFIG_PATH, "rb") as f:
                return hashlib.sha1(f.read()).hexdigest()
        except Exception:
            return ""

    sites = select_sites(cfg)
    if not sites:
        if args.site or not args.loop:
            log("Ажиллуулах сайт алга (sites.json дотор enabled=true эсэхийг шалгана уу)")
            return
        # Давталтын горимд гарахгүй: сайт асаахад (sites.json) өөрөө эхэлнэ
        log("Асаалттай сайт алга. Сайт асаахад давталт өөрөө эхэлнэ.")

    interval = int(settings.get("interval_seconds", 300))

    started = time.time()
    deadline = started + args.max_runtime * 60 if args.max_runtime else None
    cfg_sig = cfg_fingerprint()
    code_sig = code_fingerprint()

    while True:
        # Тохиргоо өөрчлөгдсөн эсэхийг мөчлөг бүрд шалгана.
        # (Үүлэн дээр git pull хийхэд шинэ sites.json татагдаж ирдэг.)
        new_sig = cfg_fingerprint()
        if new_sig and new_sig != cfg_sig:
            try:
                cfg = load_config(args.config)
                settings = cfg.get("settings", {})
                set_emoji_filter(cfg)
                interval = int(settings.get("interval_seconds", 300))
                sites = select_sites(cfg)
                cfg_sig = new_sig
                names = ", ".join(x.get("name", "?") for x in sites) or "(нэг ч байхгүй)"
                log("Тохиргоо шинэчлэгдлээ -> асаалттай: %s" % names)
            except Exception as e:
                log("! шинэ тохиргоог уншиж чадсангүй, хуучнаар үргэлжлүүлнэ: %s" % e)
                cfg_sig = new_sig
            if not sites:
                log("Асаалттай сайт алга. Дараагийн шалгалтыг хүлээнэ.")

        total = 0
        for s in sites:
            try:
                total += run_site(s, cfg, session, args)
            except Exception as e:
                log("! %s дээр алдаа: %s" % (s.get("name"), e))
        log("Нийт илгээсэн: %d" % total)

        if args.git_sync and not args.dry_run:
            git_sync()
            if args.loop and code_fingerprint() != code_sig:
                log("Шинэ код ирлээ -> энэ ажиллагааг дуусгалаа, дараагийнх нь шинэ кодоор эхэлнэ.")
                break

        if not args.loop:
            break

        # Дараагийн мөчлөг хугацаанд багтахгүй бол одоо дуусгана
        if deadline and time.time() + interval >= deadline:
            log("Хугацаа дуусав (%d минут). Ажиллагааг цэвэрхэн зогсоолоо." % args.max_runtime)
            break

        log("... %d секунд хүлээж байна\n" % interval)
        time.sleep(interval)


if __name__ == "__main__":
    main()
