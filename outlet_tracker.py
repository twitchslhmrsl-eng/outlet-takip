import json
import os
import random
import re
import time
import requests
from urllib.parse import quote_plus, urljoin, urlparse
from bs4 import BeautifulSoup
from seleniumbase import SB

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
DATA_FILE = "seen.json"
MAX_NOTIFY_PER_SITE = 25

# En az 3 haneli veya binlik noktalı gerçek fiyatları yakalar ("00 TL" asla yakalanmaz)
PRICE_RE = re.compile(r"(?<!,)\b(\d{1,3}(?:\.\d{3})+|\d{3,})(?:,(\d{1,2}))?\s*(?:TL|₺)")
MM_DASH_PRICE_RE = re.compile(r"\b(\d{1,3}(?:\.\d{3})+)\s*,-")

SITES = [
    {
        "name": "Teknosa",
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
        "max_pages": 30,
        "use_cdp": False,
        "fast_fetch": True,
        "start_page_param": 1,
    },
    {
        "name": "Vatan Bilgisayar",
        "urls": ["https://www.vatanbilgisayar.com/outlet"],
        "page_sep": "/?page=",
        "link_pattern": "outlet",
        "must_end_with": ".html",
        "max_pages": 30,
        "use_cdp": True,
        "fast_fetch": False,
        "start_page_param": 2,
    },
    {
        "name": "MediaMarkt",
        "urls": ["https://www.mediamarkt.com.tr/tr/category/outlet-753011.html"],
        "page_sep": "?page=",
        "link_pattern": "/tr/product/",
        "must_end_with": ".html",
        "max_pages": 30,
        "use_cdp": False,
        "fast_fetch": False,
        "start_page_param": 2,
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


def load_seen() -> set:
    if not os.path.exists(DATA_FILE):
        return set()
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        return set(json.load(f))


def save_seen(urls: set):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(urls), f, ensure_ascii=False, indent=2)


def is_cloudflare(text: str) -> bool:
    t = (text or "").lower()
    return any(k in t for k in ("bir dakika lütfen", "just a moment", "attention required", "access denied"))


def pass_cloudflare(sb, url: str, first_page: bool) -> str:
    sb.uc_open_with_reconnect(url, 8 if first_page else 3)
    title = sb.get_title()
    attempts = 3 if first_page else 1
    for _ in range(attempts):
        if not is_cloudflare(title):
            break
        try:
            sb.uc_gui_click_captcha()
        except Exception:
            pass
        sb.sleep(6)
        title = sb.get_title()
    return title


def pass_cloudflare_cdp(sb, url: str, first_page: bool) -> tuple[str, str]:
    if first_page:
        sb.activate_cdp_mode(url)
        sb.sleep(6)
    else:
        sb.cdp.open(url)
        sb.sleep(3)

    title = sb.cdp.get_title()
    attempts = 3 if first_page else 1
    for _ in range(attempts):
        if not is_cloudflare(title):
            break
        try:
            sb.cdp.gui_click_captcha()
        except Exception:
            pass
        sb.sleep(6)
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
            x["href"].split("?")[0]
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


def format_match(m) -> str:
    whole = m.group(1)
    frac = m.group(2)
    return f"{whole},{frac} TL" if frac else f"{whole} TL"


def extract_price(card) -> str:
    text = normalize_price_text(card.get_text(" ", strip=True))
    cleaned = re.sub(
        r"(?:ayda|\d+\s*[x×])\s*(?:₺\s*)?\d[\d.,]*\s*(?:TL|₺)",
        "",
        text,
        flags=re.IGNORECASE,
    )
    matches = list(PRICE_RE.finditer(cleaned))
    if matches:
        return format_match(matches[-1])
    dash_matches = MM_DASH_PRICE_RE.findall(cleaned)
    if dash_matches:
        return f"{dash_matches[-1]} TL"
    return "Belirtilmedi"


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
    # Vatan kartlarındaki baştaki puan ("5,0"), sondaki fiyat ("1.983 TL") ve stok kodu gürültüsünü temizle
    t = re.sub(r"^\d+,\d+\s+", "", raw_title)
    t = re.sub(r"\s+\d{1,3}(?:\.\d{3})*(?:,\d{2})?\s*(?:TL|₺)$", "", t)
    return " ".join(t.split())[:160]


def clean_query(title: str) -> str:
    q = re.sub(r"\((?:outlet|teşhir|teshir)[^)]*\)", "", title, flags=re.IGNORECASE)
    q = re.sub(r"\b(?:outlet|teşhir|teshir)\b", "", q, flags=re.IGNORECASE)
    q = re.sub(r"\b\d{1,3}(?:\.\d{3})*(?:,\d{2})?\s*(?:TL|₺)\b", "", q, flags=re.IGNORECASE)
    words = []
    for w in q.split():
        clean_w = w.strip(",.;:()[]{}-")
        if not clean_w:
            continue
        # Puanları ("5,0") ve Vatan'ın 4-6 haneli tekil stok numaralarını ("45907") atla
        if re.match(r"^\d+,\d+$", clean_w) or re.match(r"^\d{4,6}$", clean_w):
            continue
        # "MU8F2TU/A", "A3983H11", "X1504MA-BQ1256W" gibi üretici kodlarını atla; "16GB", "256GB", "5G", "V15S" kalsın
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
                try:
                    title = pass_cloudflare(sb, search_url, first_page=(idx == 0))
                    if is_cloudflare(title):
                        continue
                    soup = BeautifulSoup(sb.get_page_source(), "html.parser")
                    # İlk ürün kartındaki tam fiyat metnini al
                    for sel in ("ul#CPL li span.pt_v8", "ul#CPL li span.pt_v9", "ul#CPL li", "span.pt_v8", "span.pt_v9"):
                        el = soup.select_one(sel)
                        if not el:
                            continue
                        raw_price = normalize_price_text(el.get_text("", strip=True))
                        m = PRICE_RE.search(raw_price)
                        if m:
                            item["new_price"] = format_match(m)
                            break
                except Exception:
                    continue
                time.sleep(random.uniform(1.0, 1.8))
    except Exception:
        for item in items:
            if "akakce_url" not in item:
                item["akakce_url"] = f"https://www.akakce.com/arama/?q={quote_plus(clean_query(item['title']))}"
                item["new_price"] = ""


def parse_products(html: str, current_url: str, site: dict, seen_in_site: set) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    page_new = []
    link_pattern = site["link_pattern"]
    must_end = site.get("must_end_with", "")

    for a in soup.find_all("a", href=True):
        href = a["href"]
        if link_pattern not in href:
            continue
        full_url = urljoin(current_url, href).split("?")[0]
        if must_end and not full_url.endswith(must_end):
            continue
        if full_url in seen_in_site:
            continue

        raw_title = " ".join((a.get("title") or a.get_text(" ", strip=True) or "").split())
        title = clean_title(raw_title)
        if len(title) < 8:
            continue

        seen_in_site.add(full_url)
        card = find_product_card(a, link_pattern)
        price = extract_price(card)
        image_url = extract_image(card, current_url)
        page_new.append(
            {
                "site": site["name"],
                "title": title,
                "price": price,
                "image_url": image_url,
                "url": full_url,
            }
        )
    return page_new


def scrape_site(site: dict) -> tuple[list[dict], str]:
    all_items = []
    seen_in_site = set()
    first_title = ""
    browser_ready = False

    with SB(uc=True, xvfb=True, locale_code="tr") as sb:
        for base_url in site["urls"]:
            empty_streak = 0
            for step in range(site["max_pages"]):
                if step == 0:
                    url = base_url
                else:
                    page_param = site["start_page_param"] + (step - 1)
                    url = f"{base_url}{site['page_sep']}{page_param}"

                try:
                    if site.get("use_cdp"):
                        title, html = pass_cloudflare_cdp(sb, url, first_page=(not browser_ready))
                        if not browser_ready:
                            first_title = title
                        browser_ready = True
                        if is_cloudflare(title):
                            break
                    elif not browser_ready or not site.get("fast_fetch"):
                        title = pass_cloudflare(sb, url, first_page=(not browser_ready))
                        if not browser_ready:
                            first_title = title
                        browser_ready = True
                        if is_cloudflare(title):
                            break
                        html = sb.get_page_source()
                    else:
                        html = fetch_html_in_browser(sb, url)
                        if not html or is_cloudflare(html[:1500]):
                            title = pass_cloudflare(sb, url, first_page=False)
                            if is_cloudflare(title):
                                break
                            html = sb.get_page_source()
                except Exception as e:
                    if not browser_ready:
                        first_title = f"Hata: {str(e)[:60]}"
                    break

                page_new = parse_products(html, url, site, seen_in_site)
                if not page_new:
                    empty_streak += 1
                    if empty_streak >= 2:
                        break
                else:
                    empty_streak = 0
                    all_items.extend(page_new)

                time.sleep(random.uniform(0.4, 0.9) if site.get("fast_fetch") and browser_ready else random.uniform(1.0, 2.0))

    return all_items, first_title


def main():
    seen = load_seen()
    to_notify = []

    for site in SITES:
        domain = urlparse(site["urls"][0]).netloc
        is_site_first_run = not any(domain in u for u in seen)

        try:
            products, page_title = scrape_site(site)
            new_items = []
            for item in products:
                if item["url"] not in seen:
                    seen.add(item["url"])
                    new_items.append(item)

            if is_site_first_run:
                if len(products) > 0:
                    send_telegram(
                        f"<b>{site['name']} aktifleşti!</b> {len(products)} mevcut ürün kaydedildi; "
                        "bundan sonra yeni ürün düştükçe fiyatıyla birlikte bildirim gelecek."
                    )
                else:
                    print(f"[{site['name']}] Henüz açılamadı (Sayfa: {page_title})")
            elif len(new_items) > MAX_NOTIFY_PER_SITE:
                send_telegram(
                    f"<b>{site['name']} kategori listesi güncellendi!</b>\n"
                    f"Toplam {len(products)} ürün tarandı, {len(new_items)} yeni kayıt sessizce hafızaya eklendi. "
                    "Bundan sonra gerçekten yeni düşenler tek tek gelecek."
                )
            else:
                to_notify.extend(new_items)
        except Exception as e:
            print(f"[{site['name']}] Hata: {e}")

    if to_notify:
        enrich_with_akakce(to_notify)
        for item in to_notify:
            akakce_line = (
                f"<b>Sıfır En Ucuz (Akakçe):</b> {item['new_price']}\n"
                if item.get("new_price")
                else ""
            )
            msg = (
                f"<b>Yeni Outlet Ürünü ({item['site']})</b>\n"
                f"{item['title']}\n"
                f"<b>Outlet Fiyatı:</b> {item['price']}\n"
                f"{akakce_line}\n"
                f"{item['url']}\n\n\n\n"
                f"<a href=\"{item['akakce_url']}\">Akakçe'de Sıfır Fiyatını Gör</a>"
            )
            send_telegram(msg, item.get("image_url", ""))
            time.sleep(0.5)

    save_seen(seen)


if __name__ == "__main__":
    main()
