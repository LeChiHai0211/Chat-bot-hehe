import math
import pandas as pd
import requests

# ================= CẤU HÌNH =================
FILE_PATH = "OutletList_DTFood_Cleaned-v2.xlsx"
SHEET_NAME = "Tat_Ca_Diem_Ban"
API_URL = "http://localhost:8000/v1/knowledge"
HEADERS = {
    "X-API-Key": "dtfood-app-key-2026",
    "Authorization": "Bearer dtfood-app-key-2026",
    "Content-Type": "application/json; charset=utf-8",
}

CHUNK_SIZE = 25   # Số điểm bán tối đa trong 1 chunk (~300-450 từ)
DRY_RUN = False    # Đặt True để kiểm tra trước; đổi thành False để nạp thật
# ============================================


def clean_val(val) -> str:
    if pd.isna(val):
        return ""
    s = str(val).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return "" if s.lower() == "nan" else s


def build_outlet_chunks(df: pd.DataFrame) -> list[dict]:
    auto_df = df[df["Huong_Xu_Ly"].astype(str).str.strip() == "Tu_Dong_Tra_Loi"].copy()
    print(f"Tổng số dòng gốc: {len(df)} | Số điểm Tu_Dong_Tra_Loi được giữ lại: {len(auto_df)}")

    for col in ["Tinh_Thanh", "Quan_Huyen", "Phuong_Xa", "Ten_Diem_Ban", "Loai_Hinh", "Dia_Chi_Day_Du", "So_Dien_Thoai"]:
        auto_df[col] = auto_df[col].apply(clean_val)

    auto_df["Tinh_Thanh_Group"] = auto_df["Tinh_Thanh"].replace("", "Chưa rõ Tỉnh/Thành")
    auto_df["Quan_Huyen_Group"] = auto_df["Quan_Huyen"].replace("", "Khu vực chung")

    chunks = []
    grouped = auto_df.groupby(["Tinh_Thanh_Group", "Quan_Huyen_Group"], sort=True)

    for (tinh, quan), group_df in grouped:
        total_rows = len(group_df)
        num_parts = math.ceil(total_rows / CHUNK_SIZE)

        for part_idx in range(num_parts):
            sub_df = group_df.iloc[part_idx * CHUNK_SIZE : (part_idx + 1) * CHUNK_SIZE]
            part_label = f" (Phần {part_idx + 1}/{num_parts})" if num_parts > 1 else ""
            title = f"Danh sách điểm bán Siêu Thị DT tại {quan}, {tinh}{part_label}"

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

            chunks.append({
                "title": title,
                "content": "\n".join(lines),
                "item_type": "document",
                "category": "outlet",
                "tags": ["outlet", "diem-ban", tinh.lower(), quan.lower()],
                "source": FILE_PATH,
                "is_active": True,
            })

    return chunks


def main():
    df = pd.read_excel(FILE_PATH, sheet_name=SHEET_NAME, dtype={"So_Dien_Thoai": str})
    chunks = build_outlet_chunks(df)
    print(f"Tổng số vector/chunk sau khi gom nhóm: {len(chunks)}")

    if DRY_RUN:
        print("\n--- XEM TRƯỚC CHUNK ĐẦU TIÊN ---")
        print("Title:", chunks[0]["title"])
        print(chunks[0]["content"])
        print("\n[CHẾ ĐỘ DRY_RUN]: Chưa gửi dữ liệu lên API. Đổi DRY_RUN = False để nạp thật.")
        return

    success, failed = 0, 0
    for idx, payload in enumerate(chunks, start=1):
        resp = requests.post(API_URL, headers=HEADERS, json=payload, timeout=30)
        if resp.status_code in (200, 201):
            success += 1
        else:
            failed += 1
            print(f"[Lỗi chunk {idx}] {payload['title']} -> {resp.status_code}: {resp.text}")

        if idx % 50 == 0 or idx == len(chunks):
            print(f"Tiến độ: {idx}/{len(chunks)} (Thành công: {success}, Lỗi: {failed})")


if __name__ == "__main__":
    main()

