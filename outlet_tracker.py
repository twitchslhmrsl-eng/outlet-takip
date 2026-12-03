import json
import os
import random
import re
import time
import requests
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup
from seleniumbase import SB

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
DATA_FILE = "seen.json"
PRICE_RE = re.compile(r"(?:₺\s*)?(\d{1,3}(?:\.\d{3})*(?:,\d{2})?)\s*(?:TL|₺)")

SITES = [
    {
        "name": "Teknosa",
        "base_url": "https://www.teknosa.com/outlet",
        "page_url": "https://www.teknosa.com/outlet?page={page}",
        "link_pattern": "-p-",
        "max_pages": 60,
        "use_cdp": False,
    },
    {
        "name": "Vatan Bilgisayar",
        "base_url": "https://www.vatanbilgisayar.com/outlet",
        "page_url": "https://www.vatanbilgisayar.com/outlet/?page={page}",
        "link_pattern": ".html",
        "max_pages": 30,
        "use_cdp": True,
    },
    {
        "name": "MediaMarkt",
        "base_url": "https://www.mediamarkt.com.tr/tr/category/outlet-753011.html",
        "page_url": "https://www.mediamarkt.com.tr/tr/category/outlet-753011.html?page={page}",
        "link_pattern": "/tr/product/",
        "max_pages": 30,
        "use_cdp": False,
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


def is_cloudflare(title: str) -> bool:
    t = (title or "").lower()
    return any(k in t for k in ("dakika", "moment", "cloudflare", "attention required", "access denied"))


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

    with SB(uc=True, xvfb=True, locale_code="tr") as sb:
        for page_num in range(1, site["max_pages"] + 1):
            url = site["base_url"] if page_num == 1 else site["page_url"].format(page=page_num)
            try:
                if site.get("use_cdp"):
                    title, html = pass_cloudflare_cdp(sb, url, first_page=(page_num == 1))
                else:
                    title = pass_cloudflare(sb, url, first_page=(page_num == 1))
                    html = sb.get_page_source() if not is_cloudflare(title) else ""

                if page_num == 1:
                    first_title = title
                if is_cloudflare(title):
                    break
            except Exception as e:
                if page_num == 1:
                    first_title = f"Hata: {str(e)[:60]}"
                break

            page_new = parse_products(html, url, site["name"], site["link_pattern"], seen_in_site)
            if not page_new:
                break
            all_items.extend(page_new)
            time.sleep(random.uniform(1.0, 2.2))

    return all_items, first_title


def main():
    seen = load_seen()

    for site in SITES:
        domain = urlparse(site["base_url"]).netloc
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
            else:
                for item in new_items:
                    send_telegram(
                        f"<b>Yeni Outlet Ürünü ({item['site']})</b>\n"
                        f"{item['title']}\n"
                        f"<b>Fiyat:</b> {item['price']}\n"
                        f"{item['url']}"
                    )
                    time.sleep(0.5)
        except Exception as e:
            print(f"[{site['name']}] Hata: {e}")

    save_seen(seen)


if __name__ == "__main__":
    main()
