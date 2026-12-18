import math
import pandas as pd
import requests

FILE_PATH = "OutletList_DTFood_Cleaned-v2.xlsx"
SHEET_NAME = "Tat_Ca_Diem_Ban"
API_URL = "http://localhost:8000/v1/knowledge"
HEADERS = {
    "X-API-Key": "dtfood-app-key-2026",
    "Authorization": "Bearer dtfood-app-key-2026",
    "Content-Type": "application/json; charset=utf-8",
}
CHUNK_SIZE = 25

def clean_val(val) -> str:
    if pd.isna(val):
        return ""
    s = str(val).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return "" if s.lower() == "nan" else s

def get_existing_titles() -> set[str]:
    titles = set()
    offset = 0
    while True:
        r = requests.get(f"{API_URL}?limit=200&offset={offset}", headers=HEADERS, timeout=180).json()
        items = r.get("items", [])
        if not items:
            break
        for it in items:
            titles.add(it.get("title", ""))
        offset += len(items)
    return titles

def main():
    existing = get_existing_titles()
    print(f"Đã tìm thấy {len(existing)} mục có sẵn trên server. Đang lọc phần còn thiếu...")

    df = pd.read_excel(FILE_PATH, sheet_name=SHEET_NAME, dtype={"So_Dien_Thoai": str})
    auto_df = df[df["Huong_Xu_Ly"].astype(str).str.strip() == "Tu_Dong_Tra_Loi"].copy()
    for col in ["Tinh_Thanh", "Quan_Huyen", "Phuong_Xa", "Ten_Diem_Ban", "Loai_Hinh", "Dia_Chi_Day_Du", "So_Dien_Thoai"]:
        auto_df[col] = auto_df[col].apply(clean_val)

    auto_df["Tinh_Thanh_Group"] = auto_df["Tinh_Thanh"].replace("", "Chưa rõ Tỉnh/Thành")
    auto_df["Quan_Huyen_Group"] = auto_df["Quan_Huyen"].replace("", "Khu vực chung")

    pending = []
    for (tinh, quan), group_df in auto_df.groupby(["Tinh_Thanh_Group", "Quan_Huyen_Group"], sort=True):
        num_parts = math.ceil(len(group_df) / CHUNK_SIZE)
        for part_idx in range(num_parts):
            sub_df = group_df.iloc[part_idx * CHUNK_SIZE : (part_idx + 1) * CHUNK_SIZE]
            part_label = f" (Phần {part_idx + 1}/{num_parts})" if num_parts > 1 else ""
            title = f"Danh sách điểm bán Siêu Thị DT tại {quan}, {tinh}{part_label}"
            if title in existing:
                continue

            lines = [
                f"Khu vực: {quan}, {tinh}",
                f"Số lượng điểm bán trong danh sách này: {len(sub_df)} cửa hàng",
                "Danh sách chi tiết:",
            ]
            for _, row in sub_df.iterrows():
                ten = row["Ten_Diem_Ban"] or "Cửa hàng"
                loai = f" ({row['Loai_Hinh']})" if row["Loai_Hinh"] else ""
                dia_chi = row["Dia_Chi_Day_Du"] or f"{row['Phuong_Xa']}, {quan}, {tinh}".strip(", ")
                sdt = f" - SĐT: {row['So_Dien_Thoai']}" if row["So_Dien_Thoai"] else ""
                lines.append(f"- {ten}{loai}: {dia_chi}{sdt}")

            pending.append({
                "title": title,
                "content": "\n".join(lines),
                "item_type": "document",
                "category": "outlet",
                "tags": ["outlet", "diem-ban", tinh.lower(), quan.lower()],
                "source": FILE_PATH,
                "is_active": True,
            })

    print(f"Số cụm còn thiếu cần nạp bù: {len(pending)}")
    for idx, payload in enumerate(pending, start=1):
        try:
            resp = requests.post(API_URL, headers=HEADERS, json=payload, timeout=180)
        except requests.exceptions.ReadTimeout:
            print(f"[Chờ lâu >180s ở mục {idx}] {payload['title']} - server đang ghi ngầm, tiếp tục...")
        if idx % 25 == 0 or idx == len(pending):
            print(f"Tiến độ nạp bù: {idx}/{len(pending)}")

if __name__ == "__main__":
    main()