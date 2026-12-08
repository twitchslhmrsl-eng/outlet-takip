import copy
import json
import os
import random
import re
import time
import requests
from urllib.parse import quote_plus, urljoin
from bs4 import BeautifulSoup
from seleniumbase import SB

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
DATA_FILE = "seen.json"
MAX_NOTIFY_PER_SITE = 25
MIN_DROP = 0.25  # En az %25 indirim
MAX_DROP = 0.75  # %75 üzeri düşüşler taksit/okuma hatasıdır, bildirilmez

PRICE_RE = re.compile(
    r"(?:₺\s*(\d{1,3}(?:\.\d{3})+|\d{3,})(?:,(\d{1,2}))?"
    r"|(?<!,)\b(\d{1,3}(?:\.\d{3})+|\d{3,})(?:,(\d{1,2}))?\s*(?:TL|₺(?!\s*\d)))"
)
DASH_PRICE_RE = re.compile(r"(?:₺\s*)?\b(\d{1,3}(?:\.\d{3})+|\d{3,})\s*,\s*[–-]")

ACCESSORY_WORDS = (
    "kılıf", "kilif", "kapak", "ekran koruyucu", "cam koruyucu", "temperli",
    "kablo", "adaptör", "adaptor", "şarj aleti", "sarj aleti", "stand",
    "askı", "aski", "aparat", "filtre", "fırça", "firca", "yedek", "torba",
    "poşet", "poset", "batarya", "pil", "kayış", "kayis", "kordon", "lens koruyucu",
)

SITE_GROUPS = [
    {
        "name": "Teknosa",
        "domain": "www.teknosa.com",
        "use_cdp": False,
        "fast_fetch": True,
        "tasks": [
            {
                "mode": "outlet",
                "urls": [
                    "https://www.teknosa.com/outlet-cep-telefonu",
                    "https://www.teknosa.com/outlet-laptop-notebook",
                    "https://www.teknosa.com/outlet-gaming-laptop",
                    "https://www.teknosa.com/outlet-bilgisayar-tablet",
                    "https://www.teknosa.com/dyson-outlet",
                ],
                "page_sep": "?page=",
                "link_pattern": "-p-",
                "must_end_with": "",
                "max_pages": 15,
                "start_page_param": 1,
            },
            {
                "mode": "outlet",
                "urls": ["https://www.teknosa.com/outlet-ipl-lazer-epilasyon"],
                "title_keywords": ["braun", "philips", "lumea"],
                "page_sep": "?page=",
                "link_pattern": "-p-",
                "must_end_with": "",
                "max_pages": 5,
                "start_page_param": 1,
            },
            {
                "mode": "price_drop",
                "urls": [
                    "https://www.teknosa.com/cep-telefonu-c-100001",
                    "https://www.teknosa.com/televizyon-c-101001",
                    "https://www.teknosa.com/dyson",
                    "https://www.teknosa.com/logitech-b-2339",
                    "https://www.teknosa.com/braun-ipl-lazer-epilasyon-bc-118002002",
                    "https://www.teknosa.com/philips-ipl-lazer-epilasyon-bc-118002002",
                ],
                "page_sep": "?page=",
                "link_pattern": "-p-",
                "must_end_with": "",
                "max_pages": 3,
                "start_page_param": 1,
            },
        ],
    },
    {
        "name": "Vatan Bilgisayar",
        "domain": "www.vatanbilgisayar.com",
        "use_cdp": True,
        "fast_fetch": False,
        "tasks": [
            {
                "mode": "outlet",
                "urls": ["https://www.vatanbilgisayar.com/outlet"],
                "page_sep": "/?page=",
                "link_pattern": "outlet",
                "must_end_with": ".html",
                "max_pages": 12,
                "start_page_param": 2,
            },
            {
                "mode": "price_drop",
                "urls": [
                    "https://www.vatanbilgisayar.com/cep-telefonu-modelleri/",
                    "https://www.vatanbilgisayar.com/televizyon/",
                    "https://www.vatanbilgisayar.com/dyson/",
                    "https://www.vatanbilgisayar.com/logitech/",
                ],
                "page_sep": "?page=",
                "link_pattern": ".html",
                "must_end_with": ".html",
                "max_pages": 2,
                "start_page_param": 2,
            },
            {
                "mode": "price_drop",
                "urls": ["https://www.vatanbilgisayar.com/ipl-lazer-epilasyon-cihazlari/"],
                "title_keywords": ["braun", "philips", "lumea"],
                "page_sep": "?page=",
                "link_pattern": ".html",
                "must_end_with": ".html",
                "max_pages": 2,
                "start_page_param": 2,
            },
        ],
    },
    {
        "name": "MediaMarkt",
        "domain": "www.mediamarkt.com.tr",
        "use_cdp": False,
        "fast_fetch": False,
        "tasks": [
            {
                "mode": "outlet",
                "urls": ["https://www.mediamarkt.com.tr/tr/category/outlet-753011.html"],
                "page_sep": "?page=",
                "link_pattern": "/tr/product/",
                "must_end_with": ".html",
                "max_pages": 12,
                "start_page_param": 2,
            },
            {
                "mode": "price_drop",
                "urls": [
                    "https://www.mediamarkt.com.tr/tr/category/cep-telefonlari-504171.html",
                    "https://www.mediamarkt.com.tr/tr/category/televizyon-465019.html",
                    "https://www.mediamarkt.com.tr/tr/brand/dyson",
                    "https://www.mediamarkt.com.tr/tr/brand/logitech",
                ],
                "page_sep": "?page=",
                "link_pattern": "/tr/product/",
                "must_end_with": ".html",
                "max_pages": 2,
                "start_page_param": 2,
            },
            {
                "mode": "price_drop",
                "urls": ["https://www.mediamarkt.com.tr/tr/category/ipl-lazer-epilasyon-cihazi-582509.html"],
                "title_keywords": ["braun", "philips", "lumea"],
                "page_sep": "?page=",
                "link_pattern": "/tr/product/",
                "must_end_with": ".html",
                "max_pages": 2,
                "start_page_param": 2,
            },
        ],
    },
]


def download_image(image_url: str) -> bytes | None:
    if not image_url:
        return None
    try:
        resp = requests.get(
            image_url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                )
            },
            timeout=10,
        )
        if resp.ok and len(resp.content) > 1000 and "image" in resp.headers.get("Content-Type", "image"):
            return resp.content
    except Exception:
        pass
    return None


def send_telegram(message: str, image_url: str = ""):
    img_bytes = download_image(image_url)
    if img_bytes:
        try:
            resp = requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto",
                data={"chat_id": TELEGRAM_CHAT_ID, "caption": message[:1024], "parse_mode": "HTML"},
                files={"photo": ("product.jpg", img_bytes, "image/jpeg")},
                timeout=20,
            )
            if resp.ok:
                return
        except Exception:
            pass

    if image_url:
        try:
            resp = requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto",
                json={
                    "chat_id": TELEGRAM_CHAT_ID,
                    "photo": image_url,
                    "caption": message[:1024],
                    "parse_mode": "HTML",
                },
                timeout=15,
            )
            if resp.ok:
                return
        except Exception:
            pass

    requests.post(
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
        json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"},
        timeout=15,
    )


def load_state() -> dict:
    if not os.path.exists(DATA_FILE):
        return {"seen_outlet": set(), "prices": {}}
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        return {"seen_outlet": set(data), "prices": {}}
    raw_prices = data.get("prices", {})
    clean_prices = {k: v for k, v in raw_prices.items() if v not in (2025.0, 2026.0, 2027.0)}
    return {
        "seen_outlet": set(data.get("seen_outlet", [])),
        "prices": clean_prices,
    }


def save_state(state: dict):
    out = {
        "seen_outlet": sorted(state["seen_outlet"]),
        "prices": state["prices"],
    }
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)


def is_cloudflare(text: str) -> bool:
    t = (text or "").lower()
    return any(k in t for k in ("bir dakika lütfen", "just a moment", "attention required", "access denied"))


def pass_cloudflare(sb, url: str, first_page: bool) -> str:
    sb.uc_open_with_reconnect(url, 7 if first_page else 2)
    title = sb.get_title()
    attempts = 3 if first_page else 1
    for _ in range(attempts):
        if not is_cloudflare(title):
            break
        try:
            sb.uc_gui_click_captcha()
        except Exception:
            pass
        sb.sleep(5)
        title = sb.get_title()
    return title


def pass_cloudflare_cdp(sb, url: str, first_page: bool) -> tuple[str, str]:
    if first_page:
        sb.activate_cdp_mode(url)
        sb.sleep(5)
    else:
        sb.cdp.open(url)
        sb.sleep(1.8)

    title = sb.cdp.get_title()
    attempts = 3 if first_page else 1
    for _ in range(attempts):
        if not is_cloudflare(title):
            break
        try:
            sb.cdp.gui_click_captcha()
        except Exception:
            pass
        sb.sleep(5)
        title = sb.cdp.get_title()

    return title, sb.cdp.get_page_source()


def fetch_html_in_browser(sb, url: str) -> str:
    return (
        sb.execute_async_script(
            """
            const done = arguments[arguments.length - 1];
            fetch(arguments[0], { credentials: 'include' })
              .then(r => r.ok ? r.text() : '')
              .then(t => done(t))
              .catch(() => done(''));
            """,
            url,
        )
        or ""
    )


def find_product_card(anchor, link_pattern: str):
    node = anchor
    for _ in range(6):
        parent = node.parent
        if not parent or parent.name in ("body", "html", "[document]"):
            break
        unique_links = {
            x["href"].split("?")[0].split("#")[0]
            for x in parent.find_all("a", href=True)
            if link_pattern in x["href"]
        }
        if len(unique_links) > 1:
            break
        node = parent
    return node


def normalize_price_text(text: str) -> str:
    t = re.sub(r"\s*,\s*", ",", text)
    t = re.sub(r"\s*\.\s*(?=\d{3})", ".", t)
    return t


def to_float(whole: str, frac: str | None) -> float:
    num_str = whole.replace(".", "")
    if frac:
        num_str += f".{frac}"
    return float(num_str)


def format_tl(val: float) -> str:
    s = f"{val:,.2f}"
    whole, frac = s.split(".")
    whole = whole.replace(",", ".")
    return f"{whole} TL" if frac == "00" else f"{whole},{frac} TL"


def strip_non_price_noise(text: str) -> str:
    cleaned = re.sub(r"\b\d{1,2}\.\d{1,2}\.\d{4}\b", "", text)
    # Taksit, kasko, sigorta, ek garanti, kupon ve destek tutarlarını tamamen temizle
    cleaned = re.sub(
        r"(?:ayda|\d+\s*[x×]|\d+\s*ay\b|\d+\s*taksit[^\d]{0,25}|peşin\s*fiyatına[^\d]{0,25})\s*(?:₺\s*)?\d[\d.,]*(?:\s*(?:TL|₺))?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"(?:ek\s*garanti|koruma|sigorta|kasko|destek|kupon|indirim)[^\d]{0,20}(?:₺\s*)?\d[\d.,]*(?:\s*(?:TL|₺))?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"(?:₺\s*)?\d[\d.,]*\s*(?:TL|₺)\s*(?:kupon|indirim|hediye|puan|altı|üzeri|taksit|garanti)",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    return cleaned


def extract_price_from_text(text: str) -> tuple[str, float | None]:
    cleaned = strip_non_price_noise(normalize_price_text(text))
    # Üstü çizili eski fiyatlar zaten DOM'dan silindiği için İLK kalan fiyat asıl satış fiyatıdır
    matches = list(PRICE_RE.finditer(cleaned))
    if matches:
        m = matches[0]
        whole = m.group(1) or m.group(3)
        frac = m.group(2) or m.group(4)
        val = to_float(whole, frac)
        return format_tl(val), val

    dash_matches = list(DASH_PRICE_RE.finditer(cleaned))
    if dash_matches:
        m = dash_matches[0]
        val = to_float(m.group(1), None)
        return format_tl(val), val

    return "Belirtilmedi", None


def extract_price(card) -> tuple[str, float | None]:
    # Kart kopyası üzerinden üstü çizili eski fiyatları ve taksit bloklarını temizle
    card_copy = copy.copy(card)
    for tag in card_copy.select("del, s, strike, [class*='old'], [class*='strike'], [class*='installment'], [class*='taksit']"):
        tag.decompose()

    # 1) MediaMarkt ana fiyat tam sayı etiketi
    mm_whole = card_copy.select_one("[data-test='branded-price-whole-value']")
    if mm_whole:
        whole_txt = re.sub(r"[^\d.]", "", mm_whole.get_text("", strip=True))
        if whole_txt:
            mm_dec = card_copy.select_one("[data-test='branded-price-decimal-value']")
            dec_txt = re.sub(r"[^\d]", "", mm_dec.get_text("", strip=True)) if mm_dec else ""
            val = to_float(whole_txt, dec_txt[:2] if dec_txt and dec_txt != "00" else None)
            if val >= 100:
                return format_tl(val), val

    # 2) Sitelerin kendi güncel fiyat kutuları
    for sel in (
        "[data-test='mms-product-price']",
        "span.prc-last",
        "span.product-list__price",
        "div.product-list__cost",
    ):
        el = card_copy.select_one(sel)
        if el:
            p_str, p_num = extract_price_from_text(el.get_text(" ", strip=True))
            if p_num is not None:
                return p_str, p_num

    return extract_price_from_text(card_copy.get_text(" ", strip=True))


def extract_image(card, current_url: str) -> str:
    candidates = []
    for source in card.find_all("source"):
        srcset = source.get("srcset") or source.get("data-srcset") or ""
        if srcset:
            candidates.append(srcset.split(",")[0].strip().split(" ")[0])
    for img in card.find_all("img"):
        for attr in ("data-src", "data-original", "data-lazy", "data-srcset", "srcset", "src"):
            val = img.get(attr) or ""
            if val:
                candidates.append(val.split(",")[0].strip().split(" ")[0])

    for src in candidates:
        if not src or src.startswith("data:"):
            continue
        low = src.lower()
        if any(k in low for k in ("placeholder", "loading", "blank", "icon", "logo", "spacer", "1x1")):
            continue
        return urljoin(current_url, src)
    return ""


def clean_title(raw_title: str) -> str:
    t = re.sub(r"^\d+,\d+\s+", "", raw_title)
    t = re.sub(r"\s+\d{1,3}(?:\.\d{3})*(?:,\d{2})?\s*(?:TL|₺)$", "", t)
    return " ".join(t.split())[:160]


def clean_query(title: str) -> str:
    q = re.sub(r"\((?:outlet\vert{}teşhir\vert{}teshir)[^)]*\)", "", title, flags=re.IGNORECASE)
    q = re.sub(r"\b(?:outlet|teşhir|teshir)\b", "", q, flags=re.IGNORECASE)
    q = re.sub(r"\b\d{1,3}(?:\.\d{3})*(?:,\d{2})?\s*(?:TL|₺)\b", "", q, flags=re.IGNORECASE)
    words = []
    for w in q.split():
        clean_w = w.strip(",.;:()[]{}-")
        if not clean_w:
            continue
        if re.match(r"^\d+,\d+$", clean_w) or re.match(r"^\d{4,6}$", clean_w):
            continue
        if "/" in clean_w and any(c.isdigit() for c in clean_w) and not re.match(r"^\d+/\d+$", clean_w):
            continue
        if len(clean_w) >= 6 and any(c.isalpha() for c in clean_w) and any(c.isdigit() for c in clean_w):
            if not re.match(r"^\d+(?:GB|TB|MB|HZ|MM|CM|W|MAH|INCH)$", clean_w, re.IGNORECASE):
                continue
        words.append(clean_w)
    return " ".join(words[:6]).strip()


def enrich_with_akakce(items: list[dict]):
    if not items:
        return
    try:
        with SB(uc=True, xvfb=True, locale_code="tr") as sb:
            for idx, item in enumerate(items):
                query = clean_query(item["title"])
                search_url = f"https://www.akakce.com/arama/?q={quote_plus(query)}"
                item["akakce_url"] = search_url
                item["new_price"] = ""

                if not query:
                    continue
                is_item_accessory = any(k in item["title"].lower() for k in ACCESSORY_WORDS)
