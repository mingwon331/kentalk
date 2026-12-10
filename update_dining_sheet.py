import json
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import gspread
import requests
from google.oauth2.service_account import Credentials

SPREADSHEET_ID = "1zQ0rIZ3Kt-V16NfRvWQvdQvabjF36xCHE9mbWuNncGA"
WORKSHEET_NAME = "dining_menu"
KST = ZoneInfo("Asia/Seoul")
PREFETCH_DAYS = 2
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]
DINING_URL = "https://my.kentech.ac.kr/portlet/Ptl014.eps"
HEADERS = {
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "Origin": "https://my.kentech.ac.kr",
    "Referer": "https://my.kentech.ac.kr/p/sMain/",
    "User-Agent": "Mozilla/5.0",
    "X-Requested-With": "XMLHttpRequest",
}


class MenuUnavailable(Exception):
    pass


def clean_text(value):
    return str(value or "").strip()


def retry(label, operation, max_attempts=5):
    for attempt in range(1, max_attempts + 1):
        try:
            result = operation()
            print(f"[{label}] 성공 ({attempt}/{max_attempts})", flush=True)
            return result
        except MenuUnavailable:
            raise
        except Exception as exc:
            print(f"[{label}] 실패 ({attempt}/{max_attempts}): {type(exc).__name__}", flush=True)
            if attempt == max_attempts:
                raise
            time.sleep(2 * attempt)


def get_worksheet():
    creds = Credentials.from_service_account_info(
        json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]), scopes=SCOPES
    )
    client = gspread.authorize(creds)
    return client.open_by_key(SPREADSHEET_ID).worksheet(WORKSHEET_NAME)


def fetch_dining(lecture_date, require_date=False):
    response = requests.post(
        DINING_URL,
        headers=HEADERS,
        cookies={"PTL_JSESSIONID": os.environ["PTL_JSESSIONID"], "_st": os.environ["ST_COOKIE"]},
        data={"lectureDate": lecture_date},
        timeout=20,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or "diningList" not in data:
        raise ValueError("Invalid dining response")
    response_date = clean_text(data.get("lectureDate"))
    if (response_date and response_date != lecture_date) or (require_date and not response_date):
        raise MenuUnavailable("Response date does not match requested date")
    dining_list = data["diningList"]
    if not isinstance(dining_list, list) or not dining_list or not isinstance(dining_list[0], dict):
        raise MenuUnavailable("No dining data")
    dining = dining_list[0]
    row = [
        lecture_date,
        clean_text(data.get("dayOfWeek")),
        clean_text(dining.get("sikdang_nm")),
        clean_text(dining.get("josik_menu_contents")),
        clean_text(dining.get("josik_husik_contents")),
        clean_text(dining.get("jungsik_menu_contents")),
        clean_text(dining.get("jungsik_husik_contents")),
        clean_text(dining.get("seoksik_menu_contents")),
        clean_text(dining.get("seoksik_husik_contents")),
        datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S"),
    ]
    if not any(row[i] for i in (3, 5, 7)):
        raise MenuUnavailable("All three meal menus are empty")
    return row


def upsert_row(worksheet, row, future=False):
    # Re-read the date column on every retry so a completed append is not repeated.
    dates = worksheet.col_values(1)
    found = next((i for i, value in enumerate(dates[1:], start=2) if clean_text(value) == row[0]), None)
    if found is None:
        worksheet.append_row(row, value_input_option="RAW")
        print(f"{row[0]} 데이터 새로 추가 완료", flush=True)
        return
    values = list(row)
    if future:
        old = worksheet.row_values(found)
        # Never erase an already published future meal with an incomplete response.
        for menu, dessert in ((3, 4), (5, 6), (7, 8)):
            if not values[menu] and len(old) > menu and clean_text(old[menu]):
                values[menu] = old[menu]
                values[dessert] = old[dessert] if len(old) > dessert else ""
    worksheet.update(range_name=f"A{found}:J{found}", values=[values], value_input_option="RAW")
    print(f"{row[0]} 데이터 업데이트 완료", flush=True)


def main():
    now = datetime.now(KST)
    print("KST now:", now.strftime("%Y-%m-%d %H:%M:%S"), flush=True)
    worksheet = retry("Sheets 연결", get_worksheet)
    today_error = None
    for offset in range(PREFETCH_DAYS + 1):
        date = (now.date() + timedelta(days=offset)).strftime("%Y%m%d")
        print(f"[학식 조회] {date} (D+{offset})", flush=True)
        try:
            row = retry("포털 요청", lambda: fetch_dining(date, require_date=offset > 0), 5 if offset == 0 else 2)
            retry("시트 쓰기", lambda: upsert_row(worksheet, row, future=offset > 0))
        except Exception as exc:
            print(f"[학식 조회 실패] {date}: {type(exc).__name__}", flush=True)
            if offset == 0:
                today_error = exc
            # Future menus may not be published yet. Keep the sheet unchanged for that date.
    if today_error is not None:
        raise RuntimeError("Today's dining update failed") from today_error


if __name__ == "__main__":
    main()
