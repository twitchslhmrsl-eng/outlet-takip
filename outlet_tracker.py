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
PRICE_RE = re.compile(r"(?:₺\s*)?(\d{1,3}(?:\.\d{3})*(?:,\d{2})?)\s*(?:TL|₺)")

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
        "max_pages": 30,
        "use_cdp": False,
        "fast_fetch": True,
        "start_page_param": 1,
    },
    {
        "name": "Vatan Bilgisayar",
        "urls": ["https://www.vatanbilgisayar.com/outlet"],
        "page_sep": "/?page=",
        "link_pattern": ".html",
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
        "max_pages": 30,
        "use_cdp": False,
        "fast_fetch": False,
        "start_page_param": 2,
    },
]


def send_telegram(message: str):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    requests.post(
        url,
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


def extract_price(anchor, link_pattern: str) -> str:
    node = anchor
    for _ in range(5):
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

    text = node.get_text(" ", strip=True)
    cleaned = re.sub(
        r"(?:ayda|\d+\s*[x×])\s*(?:₺\s*)?\d[\d.,]*\s*(?:TL|₺)",
        "",
        text,
        flags=re.IGNORECASE,
    )
    matches = PRICE_RE.findall(cleaned)
    if matches:
        return f"{matches[-1]} TL"
    return "Belirtilmedi"


def clean_query(title: str) -> str:
    q = re.sub(r"\((?:outlet|teşhir|teshir)[^)]*\)", "", title, flags=re.IGNORECASE)
    q = re.sub(r"\b(?:outlet|teşhir|teshir)\b", "", q, flags=re.IGNORECASE)
    q = re.sub(r"[^a-zA-Z0-9çğıöşüÇĞİÖŞÜ\s/\-+]", " ", q)
    return " ".join(q.split()[:6]).strip()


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
                    price_el = soup.select_one("span.pt_v8, span.pt_v9, ul#CPL li span[class*='pt_']")
                    if price_el:
                        m = PRICE_RE.search(price_el.get_text(" ", strip=True))
                        if m:
                            item["new_price"] = f"{m.group(1)} TL"
                except Exception:
                    continue
                time.sleep(random.uniform(1.0, 1.8))
    except Exception:
        for item in items:
            if "akakce_url" not in item:
                item["akakce_url"] = f"https://www.akakce.com/arama/?q={quote_plus(clean_query(item['title']))}"
                item["new_price"] = ""


def parse_products(html: str, current_url: str, site_name: str, link_pattern: str, seen_in_site: set) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    page_new = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if link_pattern not in href:
            continue
        full_url = urljoin(current_url, href).split("?")[0]
        if full_url in seen_in_site:
            continue
        title = " ".join((a.get("title") or a.get_text(" ", strip=True) or "").split())
        if len(title) < 8:
            continue
        seen_in_site.add(full_url)
        price = extract_price(a, link_pattern)
        page_new.append(
            {"site": site_name, "title": title[:160], "price": price, "url": full_url}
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

                page_new = parse_products(html, url, site["name"], site["link_pattern"], seen_in_site)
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
            send_telegram(
                f"<b>Yeni Outlet Ürünü ({item['site']})</b>\n"
                f"{item['title']}\n"
                f"<b>Outlet Fiyatı:</b> {item['price']}\n"
                f"{akakce_line}"
                f"{item['url']}\n"
                f"<a href=\"{item['akakce_url']}\">Akakçe'de Sıfır Fiyatını Gör</a>"
            )
            time.sleep(0.5)

    save_seen(seen)


if __name__ == "__main__":
    main()
