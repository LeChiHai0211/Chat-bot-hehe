"""Import outlet list from Excel into the Knowledge API using openpyxl."""

from __future__ import annotations

import argparse
from collections import defaultdict
import math
import os
from pathlib import Path
import sys

from openpyxl import load_workbook
import requests

DEFAULT_FILE_PATH = "OutletList_DTFood_Cleaned-v2.xlsx"
DEFAULT_SHEET_NAME = "Tat_Ca_Diem_Ban"
DEFAULT_API_URL = "http://localhost:8000/v1/knowledge"
DEFAULT_CHUNK_SIZE = 25
DEFAULT_TIMEOUT = 180


def load_dotenv_file(env_path: Path = Path(".env")) -> None:
    """Load simple KEY=VALUE pairs from .env without overriding existing env vars."""
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def build_headers(api_key: str) -> dict[str, str]:
    if not api_key:
        raise SystemExit(
            "Thiếu APP_API_KEY. Hãy đặt trong biến môi trường / file .env hoặc truyền --api-key."
        )
    return {
        "X-API-Key": api_key,
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json; charset=utf-8",
    }


def clean_val(val: object) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and math.isnan(val):
        return ""
    s = str(val).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return "" if s.lower() == "nan" else s


def read_outlet_rows(file_path: Path, sheet_name: str) -> list[dict[str, str]]:
    wb = load_workbook(filename=file_path, data_only=True, read_only=True)
    try:
        if sheet_name not in wb.sheetnames:
            raise SystemExit(f"Không tìm thấy sheet '{sheet_name}' trong {file_path}.")
        ws = wb[sheet_name]
        rows_iter = ws.iter_rows(values_only=True)
        header_row = next(rows_iter, None)
        if not header_row:
            return []
        headers = [clean_val(h) for h in header_row]
        result: list[dict[str, str]] = []
        for raw_row in rows_iter:
            record = {
                headers[i]: clean_val(raw_row[i]) if i < len(raw_row) else ""
                for i in range(len(headers))
                if headers[i]
            }
            if any(record.values()):
                result.append(record)
        return result
    finally:
        wb.close()


def build_outlet_chunks(
    rows: list[dict[str, str]],
    *,
    source: str,
    chunk_size: int,
) -> list[dict]:
    auto_rows = [r for r in rows if r.get("Huong_Xu_Ly", "").strip() == "Tu_Dong_Tra_Loi"]
    print(f"Tổng số dòng gốc: {len(rows)} | Số điểm Tu_Dong_Tra_Loi được giữ lại: {len(auto_rows)}")

    grouped: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for r in auto_rows:
        tinh = r.get("Tinh_Thanh") or "Chưa rõ Tỉnh/Thành"
        quan = r.get("Quan_Huyen") or "Khu vực chung"
        grouped[(tinh, quan)].append(r)

    chunks: list[dict] = []
    for (tinh, quan) in sorted(grouped.keys()):
        group_rows = grouped[(tinh, quan)]
        num_parts = math.ceil(len(group_rows) / chunk_size)

        for part_idx in range(num_parts):
            sub_rows = group_rows[part_idx * chunk_size : (part_idx + 1) * chunk_size]
            part_label = f" (Phần {part_idx + 1}/{num_parts})" if num_parts > 1 else ""
            title = f"Danh sách điểm bán Siêu Thị DT tại {quan}, {tinh}{part_label}"

            lines = [
                f"Khu vực: {quan}, {tinh}",
                f"Số lượng điểm bán trong danh sách này: {len(sub_rows)} cửa hàng",
                "Danh sách chi tiết:",
            ]
            for row in sub_rows:
                ten = row.get("Ten_Diem_Ban") or "Cửa hàng"
                loai = f" ({row['Loai_Hinh']})" if row.get("Loai_Hinh") else ""
                dia_chi = (
                    row.get("Dia_Chi_Day_Du")
                    or f"{row.get('Phuong_Xa', '')}, {quan}, {tinh}".strip(", ")
                )
                sdt = f" - SĐT: {row['So_Dien_Thoai']}" if row.get("So_Dien_Thoai") else ""
                lines.append(f"- {ten}{loai}: {dia_chi}{sdt}")

            chunks.append(
                {
                    "title": title,
                    "content": "\n".join(lines),
                    "item_type": "document",
                    "category": "outlet",
                    "tags": ["outlet", "diem-ban", tinh.lower(), quan.lower()],
                    "source": source,
                    "is_active": True,
                }
            )
    return chunks


def get_existing_titles(api_url: str, headers: dict[str, str], timeout: int) -> set[str]:
    titles: set[str] = set()
    offset = 0
    while True:
        resp = requests.get(
            f"{api_url}?limit=200&offset={offset}",
            headers=headers,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        items = data.get("items", [])
        if not items:
            break
        for it in items:
            t = it.get("title", "")
            if t:
                titles.add(t)
        offset += len(items)
    return titles


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Import danh sách điểm bán DT Food vào Knowledge API.")
    parser.add_argument("--file", default=DEFAULT_FILE_PATH, help="Đường dẫn file Excel.")
    parser.add_argument("--sheet", default=DEFAULT_SHEET_NAME, help="Tên sheet cần đọc.")
    parser.add_argument("--api-url", default=None, help="API URL (mặc định đọc env API_URL).")
    parser.add_argument("--api-key", default=None, help="API key (mặc định đọc env APP_API_KEY).")
    parser.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE, help="Số điểm bán mỗi chunk.")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="HTTP timeout (giây).")
    parser.add_argument("--resume", action="store_true", help="Chỉ nạp các chunk chưa tồn tại trên server.")
    parser.add_argument("--dry-run", action="store_true", help="Chỉ xem trước, không gửi dữ liệu lên API.")
    return parser.parse_args()


def main() -> int:
    load_dotenv_file()
    args = parse_args()

    file_path = Path(args.file)
    api_url = (args.api_url or os.getenv("API_URL") or DEFAULT_API_URL).rstrip("/")
    api_key = args.api_key or os.getenv("APP_API_KEY", "")

    rows = read_outlet_rows(file_path, args.sheet)
    chunks = build_outlet_chunks(rows, source=file_path.name, chunk_size=args.chunk_size)
    print(f"Tổng số vector/chunk sau khi gom nhóm: {len(chunks)}")

    if args.resume:
        headers = build_headers(api_key)
        existing = get_existing_titles(api_url, headers, args.timeout)
        print(f"Đã tìm thấy {len(existing)} mục có sẵn trên server. Đang lọc phần còn thiếu...")
        chunks = [c for c in chunks if c["title"] not in existing]
        print(f"Số cụm còn thiếu cần nạp bù: {len(chunks)}")

    if args.dry_run:
        if chunks:
            print("\n--- XEM TRƯỚC CHUNK ĐẦU TIÊN ---")
            print("Title:", chunks[0]["title"])
            print(chunks[0]["content"])
        print("\n[CHẾ ĐỘ DRY_RUN]: Chưa gửi dữ liệu lên API.")
        return 0

    if not chunks:
        print("Không có chunk mới nào cần nạp.")
        return 0

    headers = build_headers(api_key)
    success = 0
    failed = 0
    timed_out = 0

    for idx, payload in enumerate(chunks, start=1):
        try:
            resp = requests.post(api_url, headers=headers, json=payload, timeout=args.timeout)
            resp.raise_for_status()
            success += 1
        except requests.exceptions.ReadTimeout:
            timed_out += 1
            print(
                f"[ReadTimeout >{args.timeout}s ở mục {idx}] {payload['title']} "
                "(chưa xác nhận thành công; chạy lại với --resume để kiểm tra)"
            )
        except requests.exceptions.RequestException as exc:
            failed += 1
            detail = ""
            if getattr(exc, "response", None) is not None:
                detail = f" -> {exc.response.status_code}: {exc.response.text}"
            print(f"[Lỗi chunk {idx}] {payload['title']}{detail or f' -> {exc}'}")

        if idx % 25 == 0 or idx == len(chunks):
            print(
                f"Tiến độ: {idx}/{len(chunks)} "
                f"(Thành công: {success}, Timeout: {timed_out}, Lỗi: {failed})"
            )

    return 0 if (failed == 0 and timed_out == 0) else 1


if __name__ == "__main__":
    sys.exit(main())
