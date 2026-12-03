import json
import os
import random
import time
import requests
from urllib.parse import urljoin
from patchright.sync_api import sync_playwright

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
DATA_FILE = "seen.json"

SITES = [
    {
        "name": "Teknosa",
        "base_url": "https://www.teknosa.com/outlet",
        "page_url": "https://www.teknosa.com/outlet?page={page}",
        "link_pattern": "-p-",
        "max_pages": 60,
    },
    {
        "name": "Vatan Bilgisayar",
        "base_url": "https://www.vatanbilgisayar.com/outlet",
        "page_url": "https://www.vatanbilgisayar.com/outlet/?page={page}",
        "link_pattern": ".html",
        "max_pages": 30,
    },
    {
        "name": "MediaMarkt",
        "base_url": "https://www.mediamarkt.com.tr/tr/category/outlet-753011.html",
        "page_url": "https://www.mediamarkt.com.tr/tr/category/outlet-753011.html?page={page}",
        "link_pattern": "/tr/product/",
        "max_pages": 30,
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


def scrape_site(page, site: dict) -> tuple[list[dict], str]:
    all_items = []
    seen_in_site = set()
    first_title = ""

    for page_num in range(1, site["max_pages"] + 1):
        url = site["base_url"] if page_num == 1 else site["page_url"].format(page=page_num)
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            # İlk sayfada güvenlik kontrolünün geçmesi için biraz daha uzun bekle
            page.wait_for_timeout(7000 if page_num == 1 else 3000)
            if page_num == 1:
                first_title = (page.title() or "").strip()
        except Exception as e:
            if page_num == 1:
                first_title = f"Hata: {str(e)[:60]}"
            break

        anchors = page.locator(f"a[href*='{site['link_pattern']}']").all()
        page_new = []
        for a in anchors:
            try:
                href = a.get_attribute("href")
                if not href:
                    continue
                full_url = urljoin(url, href).split("?")[0]
                if full_url in seen_in_site:
                    continue
                title = " ".join((a.get_attribute("title") or a.inner_text() or "").split())
                if len(title) < 8:
                    continue
                seen_in_site.add(full_url)
                page_new.append({"site": site["name"], "title": title[:160], "url": full_url})
            except Exception:
                continue

        if not page_new:
            break
        all_items.extend(page_new)
        time.sleep(random.uniform(1.2, 2.5))

    return all_items, first_title


def main():
    seen = load_seen()
    is_first_run = len(seen) == 0
    summary_lines = []

    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chrome",
            headless=False,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        context = browser.new_context(
            locale="tr-TR",
            timezone_id="Europe/Istanbul",
            viewport={"width": 1366, "height": 768},
        )
        page = context.new_page()

        for site in SITES:
            try:
                products, page_title = scrape_site(page, site)
                summary_lines.append(
                    f"• <b>{site['name']}:</b> {len(products)} ürün"
                    + (f" (Sayfa: {page_title[:45]})" if len(products) == 0 else "")
                )
                for item in products:
                    if item["url"] not in seen:
                        seen.add(item["url"])
                        if not is_first_run:
                            send_telegram(
                                f"<b>Yeni Outlet Ürünü ({item['site']})</b>\n"
                                f"{item['title']}\n{item['url']}"
                            )
                            time.sleep(0.5)
            except Exception as e:
                summary_lines.append(f"• <b>{site['name']}:</b> Hata ({str(e)[:60]})")

        browser.close()

    save_seen(seen)
    if is_first_run:
        send_telegram(
            "<b>İlk Tarama Özeti:</b>\n"
            + "\n".join(summary_lines)
            + f"\n\nToplam kayıt: {len(seen)} ürün"
        )


if __name__ == "__main__":
    main()
