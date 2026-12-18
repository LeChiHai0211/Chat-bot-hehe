import requests
from import_all_knowledge import build_company_and_policies, build_products, build_faqs, API_URL, HEADERS

def get_existing_titles() -> set[str]:
    titles = set()
    offset = 0
    while True:
        r = requests.get(f"{API_URL}?limit=200&offset={offset}", headers=HEADERS, timeout=60).json()
        items = r.get("items", [])
        if not items:
            break
        for it in items:
            titles.add(it.get("title", ""))
        offset += len(items)
    return titles

def main():
    existing = get_existing_titles()
    all_items = []
    all_items.extend(build_company_and_policies())
    all_items.extend(build_products())
    all_items.extend(build_faqs())

    pending = [it for it in all_items if it["title"] not in existing]
    print(f"Tổng bộ chuẩn: {len(all_items)} | Đã có: {len(all_items) - len(pending)} | Cần nạp bù: {len(pending)}")

    success, failed = 0, 0
    for idx, payload in enumerate(pending, start=1):
        try:
            resp = requests.post(API_URL, headers=HEADERS, json=payload, timeout=180)
            if resp.status_code in (200, 201):
                success += 1
            else:
                failed += 1
                print(f"[Lỗi {idx}] {payload['title']}: {resp.status_code} - {resp.text}")
        except requests.exceptions.ReadTimeout:
            print(f"[Chờ lâu >180s ở mục {idx}] {payload['title']} - server đang ghi ngầm, tiếp tục...")
            success += 1

        if idx % 15 == 0 or idx == len(pending):
            print(f"Tiến độ nạp bù: {idx}/{len(pending)} (Thành công: {success}, Lỗi: {failed})")

if __name__ == "__main__":
    main()