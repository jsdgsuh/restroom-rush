import os
import io
import json
import requests
import random
import string
import mysql.connector
from mysql.connector import Error
from datetime import datetime, timedelta, date
from typing import Optional
from PIL import ImageOps
from flask import Flask, render_template, request, jsonify
from werkzeug.utils import secure_filename
from PIL import Image  # 🔥 썸네일 생성용
from io import BytesIO
import uuid
import shutil
import threading
import time
from PIL import ExifTags
import base64
from openai import OpenAI
from collections import Counter
from typing import Optional
from collections import defaultdict
from flask import Flask, render_template, request, jsonify
import mysql.connector
from mysql.connector import Error, IntegrityError
import random
import string
import os
import json
from datetime import datetime
from typing import Optional, Dict, Any
import math
import requests
import threading
import time
from flask import Flask, render_template, request, jsonify
import requests
from datetime import datetime, timedelta
import math
from pyproj import Transformer
import xml.etree.ElementTree as ET
from urllib.parse import urlparse
import hashlib


app = Flask(__name__)

client = OpenAI(
    api_key=os.getenv("OPENAI_API_KEY", "")
)


# 👉 역지오코딩용 API 키
GOOGLE_GEOCODING_API_KEY = os.getenv("GOOGLE_GEOCODING_API_KEY", "")

# 👉 Google OAuth (Photos용) Web Client ID / Secret
GOOGLE_OAUTH_CLIENT_ID = os.getenv(
    "GOOGLE_OAUTH_CLIENT_ID",
    "",
)
GOOGLE_OAUTH_CLIENT_SECRET = os.getenv(
    "GOOGLE_OAUTH_CLIENT_SECRET",
    "",
)

# 🔥 토큰 저장용 파일
TOKENS_FILE = "google_tokens.json"

# 🔥 (간단 버전) 서버 메모리에 토큰 캐싱 – 지금은 1유저 기준
GOOGLE_TOKENS = {
    "access_token": None,
    "refresh_token": None,
    "expiry": None,  # datetime.utcnow() 기준
    "album_id": None,  # mytravel app 앨범 ID 캐시
}

# ----- 공공데이터포털 날씨/미세먼지 -----
WEATHER_SERVICE_KEY = os.getenv("WEATHER_SERVICE_KEY", "")

KMA_ULTRA_NCST_URL = "http://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getUltraSrtNcst"
KMA_VILAGE_FCST_URL = "http://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getVilageFcst"

# 🔹 시/도 평균용(기존 그대로 둘 거면 이름만 살짝 명확하게)
AIRKOREA_SIDO_DUST_URL = "http://apis.data.go.kr/B552584/ArpltnInforInqireSvc/getCtprvnRltmMesureDnsty"

# 🔹 새로 추가: 좌표 → 근접 측정소 / 측정소별 미세먼지
AIRKOREA_NEARBY_STATION_URL = "http://apis.data.go.kr/B552584/MsrstnInfoInqireSvc/getNearbyMsrstnList"
AIRKOREA_STATION_DUST_URL = "http://apis.data.go.kr/B552584/ArpltnInforInqireSvc/getMsrstnAcctoRltmMesureDnsty"

# ----- 구글 지도 지오코딩 -----
GOOGLE_GEOCODE_API_KEY = os.getenv("GOOGLE_GEOCODE_API_KEY", "")
GOOGLE_GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"

# ----- ODsay 대중교통 길찾기 -----
ODSAY_API_KEY = os.getenv("ODSAY_API_KEY", "")
ODSAY_SEARCH_PATH_URL = "https://api.odsay.com/v1/api/searchPubTransPath"

# ---------------------- DB 연결 & 유틸 ---------------------- #


def get_db_connection():
    try:
        conn = mysql.connector.connect(
            host=os.getenv("SOPHIE_DB_HOST", "db.sophie.gabia.io"),
            user=os.getenv("SOPHIE_DB_USER", "sophie"),
            password=os.getenv("SOPHIE_DB_PASSWORD", ""),
            database=os.getenv("SOPHIE_DB_NAME", "dbsophie"),
            port=int(os.getenv("SOPHIE_DB_PORT", "3306")),
        )
        return conn
    except Error as e:
        print("DB Connection Error:", e)
        return None


def generate_trip_code() -> str:
    """
    여행 코드 생성:
    TR + yyyyMMddHHmmss + 랜덤3자리
    예: TR20251204010230A7F
    """
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    rand = "".join(random.choices(string.ascii_uppercase + string.digits, k=3))
    return f"TR{timestamp}{rand}"


def insert_trip_info(
    trip_code,
    title,
    start_date,
    end_date,
    location_text,
    location_lat=None,
    location_lon=None,
):
    """
    travel_trip 에 여행 한 건 저장
    """
    conn = get_db_connection()
    if conn is None:
        return False, "DB connection failed"

    sql = """
        INSERT INTO travel_trip
        (trip_code, title, start_date, end_date, location_text,
         location_lat, location_lon, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, NOW())
    """

    values = (
        trip_code,
        title,
        start_date,
        end_date,
        location_text,
        location_lat,
        location_lon,
    )

    try:
        cursor = conn.cursor()
        cursor.execute(sql, values)
        conn.commit()
        cursor.close()
        conn.close()
        return True, None
    except Error as e:
        print("DB Insert Error (travel_trip):", e)
        return False, str(e)


def get_trip_id_by_code(trip_code: str) -> Optional[int]:
    """
    trip_code 로 travel_trip.id 조회
    """
    conn = get_db_connection()
    if conn is None:
        return None

    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM travel_trip WHERE trip_code = %s", (trip_code,))
        row = cursor.fetchone()
        cursor.close()
        conn.close()
        if row:
            return row[0]
        return None
    except Error as e:
        print("DB Select Error (get_trip_id_by_code):", e)
        return None


def insert_trip_photo(
    trip_id: int,
    file_name: str,
    is_main: int,
    media_id: Optional[str] = None,
    base_url: Optional[str] = None,
    product_url: Optional[str] = None,
):
    """
    travel_trip_photo 에 사진 한 장 저장
    base_url: 이제는 '로컬 썸네일 URL'을 넣어 사용 (예: /static/trip_photos/...)
    """
    conn = get_db_connection()
    if conn is None:
        return False, "DB connection failed"

    sql = """
        INSERT INTO travel_trip_photo
        (trip_id, file_name, is_main, google_media_id,
         google_base_url, google_product_url, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, NOW())
    """

    values = (trip_id, file_name, is_main, media_id, base_url, product_url)

    try:
        cursor = conn.cursor()
        cursor.execute(sql, values)
        conn.commit()
        cursor.close()
        conn.close()
        return True, None
    except Error as e:
        print("DB Insert Error (travel_trip_photo):", e)
        return False, str(e)


def fetch_trip_list(keyword: Optional[str] = None):
    """
    travel_trip 에 저장된 여행 목록 조회
    keyword 가 있으면 title LIKE 검색
    """
    conn = get_db_connection()
    if conn is None:
        return False, "DB connection failed", []

    try:
        cursor = conn.cursor(dictionary=True)

        sql = """
            SELECT
                t.id,
                t.trip_code,
                t.title,
                t.start_date,
                t.end_date,
                t.location_text,
                t.location_lat,
                t.location_lon,
                (
                  SELECT google_base_url
                  FROM travel_trip_photo p
                  WHERE p.trip_id = t.id AND p.is_main = 1
                  ORDER BY p.id ASC
                  LIMIT 1
                ) AS thumb_url
            FROM travel_trip t
        """
        params = []

        if keyword:
            sql += " WHERE t.title LIKE %s"
            params.append(f"%{keyword}%")

        sql += " ORDER BY t.start_date DESC, t.id DESC"

        cursor.execute(sql, params)
        rows = cursor.fetchall()
        cursor.close()
        conn.close()
        return True, None, rows
    except Error as e:
        print("DB Select Error (fetch_trip_list):", e)
        return False, str(e), []


# 🔹 날짜를 "YYYY.MM.DD" 문자열로 포맷하는 공용 유틸
def format_date_for_view(v):
    """
    MySQL DATE / DATETIME / 문자열을 'YYYY.MM.DD' 로 변환
    """
    if v is None:
        return None

    # date / datetime 객체인 경우
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y.%m.%d")

    # 문자열인 경우 (예: '2025-12-03' 또는 '2025.12.03')
    if isinstance(v, str):
        s = v.strip()
        if len(s) >= 10:
            # 'YYYY-MM-DD' 형태
            try:
                d = datetime.strptime(s[:10], "%Y-%m-%d")
                return d.strftime("%Y.%m.%d")
            except Exception:
                pass
        return s

    # 그 외 타입은 그냥 문자열로
    return str(v)


def normalize_date_for_db(v: Optional[str]) -> Optional[str]:
    """
    날짜 문자열을 MySQL DATE 형식 'YYYY-MM-DD' 로 정규화
    """
    if not v:
        return None

    s = v.strip()

    # 이미 YYYY-MM-DD 형태
    try:
        dt = datetime.strptime(s[:10], "%Y-%m-%d")
        return dt.strftime("%Y-%m-%d")
    except Exception:
        pass

    # YYYY.MM.DD 형태
    try:
        dt = datetime.strptime(s[:10], "%Y.%m.%d")
        return dt.strftime("%Y-%m-%d")
    except Exception:
        pass

    # 알 수 없는 포맷 → None
    return None


# 🔹 썸네일 생성 유틸
def save_thumbnail_bytes(file_bytes: bytes, dest_path: str, size=(400, 400)):
    """
    업로드된 원본 바이트(file_bytes)로부터 썸네일 이미지를 생성해서
    dest_path(서버 파일 경로)에 저장한다.
    """
    try:
        img = Image.open(io.BytesIO(file_bytes))
        img.thumbnail(size)
        img.save(dest_path, format="JPEG")
        print("[thumbnail] saved:", dest_path)
    except Exception as e:
        print("[thumbnail] save error:", e)


# ---------------------- 토큰 파일 저장/로드 ---------------------- #


def load_tokens_from_file():
    global GOOGLE_TOKENS
    try:
        if os.path.exists(TOKENS_FILE):
            with open(TOKENS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            GOOGLE_TOKENS["access_token"] = data.get("access_token")
            GOOGLE_TOKENS["refresh_token"] = data.get("refresh_token")
            expiry_str = data.get("expiry")
            GOOGLE_TOKENS["expiry"] = (
                datetime.fromisoformat(expiry_str) if expiry_str else None
            )
            GOOGLE_TOKENS["album_id"] = data.get("album_id")
            print("[TOKENS] loaded from file:", GOOGLE_TOKENS)
    except Exception as e:
        print("[TOKENS] load error:", e)


def save_tokens_to_file():
    try:
        data = {
            "access_token": GOOGLE_TOKENS.get("access_token"),
            "refresh_token": GOOGLE_TOKENS.get("refresh_token"),
            "expiry": (
                GOOGLE_TOKENS["expiry"].isoformat()
                if GOOGLE_TOKENS.get("expiry")
                else None
            ),
            "album_id": GOOGLE_TOKENS.get("album_id"),
        }
        with open(TOKENS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print("[TOKENS] saved to file")
    except Exception as e:
        print("[TOKENS] save error:", e)


# 🔥 서버 시작할 때 기존 토큰 불러오기
load_tokens_from_file()

# ---------------------- Flask Routes ---------------------- #


@app.route("/")
def home():
    return render_template("mytravel_01.html")


@app.route("/api/reverse_geocode")
def api_reverse_geocode():
    try:
        lat = request.args.get("lat", type=float)
        lon = request.args.get("lon", type=float)

        if lat is None or lon is None:
            return jsonify({"city": None, "error": "missing lat/lon"}), 400

        params = {
            "latlng": f"{lat},{lon}",
            "key": GOOGLE_GEOCODING_API_KEY,
            "language": "ko",
        }
        resp = requests.get(
            "https://maps.googleapis.com/maps/api/geocode/json",
            params=params,
            timeout=5,
        )
        data = resp.json()

        status = data.get("status")
        if status != "OK" or not data.get("results"):
            return jsonify({"city": None, "country": None, "status": status}), 200

        components = data["results"][0].get("address_components", [])

        city = None
        country = None

        # country
        for comp in components:
            types = comp.get("types", [])
            if "country" in types:
                country = comp.get("long_name") or comp.get("short_name")
                break

        # 1순위: locality
        if city is None:
            for comp in components:
                types = comp.get("types", [])
                if "locality" in types:
                    city = comp.get("long_name") or comp.get("short_name")
                    break

        # 2순위: administrative_area_level_1
        if city is None:
            for comp in components:
                types = comp.get("types", [])
                if "administrative_area_level_1" in types:
                    city = comp.get("long_name") or comp.get("short_name")
                    break

        # 3순위: administrative_area_level_2
        if city is None:
            for comp in components:
                types = comp.get("types", [])
                if "administrative_area_level_2" in types:
                    city = comp.get("long_name") or comp.get("short_name")
                    break

        if city:
            if city.endswith("광역시") or city.endswith("특별시"):
                city = city.replace("광역시", "").replace("특별시", "").strip()

        return jsonify({"city": city, "country": country, "status": status})

    except Exception as e:
        print("reverse_geocode error:", e)
        return jsonify({"city": None, "country": None, "error": "server_error"}), 500


# ---------- 여행 한 건 생성 (travel_trip) ---------- #


@app.route("/api/trip/create", methods=["POST"])
def api_trip_create():
    title = request.form.get("trip_title", "")
    start = request.form.get("trip_start", "")
    end = request.form.get("trip_end", "")
    location = request.form.get("trip_location", "")

    lat_raw = request.form.get("location_lat")
    lon_raw = request.form.get("location_lon")

    lat = float(lat_raw) if lat_raw not in (None, "", "null") else None
    lon = float(lon_raw) if lon_raw not in (None, "", "null") else None

    trip_code = generate_trip_code()

    ok, err = insert_trip_info(
        trip_code=trip_code,
        title=title,
        start_date=start,
        end_date=end,
        location_text=location,
        location_lat=lat,
        location_lon=lon,
    )

    if not ok:
        return jsonify({"ok": False, "error": err}), 500

    return jsonify({"ok": True, "trip_code": trip_code})


@app.route("/api/trip/update", methods=["POST"])
def api_trip_update():
    trip_code = (request.form.get("trip_code") or "").strip()
    if not trip_code:
        return jsonify({"ok": False, "message": "trip_code_required"}), 400

    title = request.form.get("trip_title", "") or ""
    start_raw = request.form.get("trip_start", "")
    end_raw = request.form.get("trip_end", "")

    start = normalize_date_for_db(start_raw)
    end = normalize_date_for_db(end_raw)

    location = request.form.get("trip_location", "") or ""

    conn = get_db_connection()
    if conn is None:
        return jsonify({"ok": False, "message": "db_connect_failed"}), 500

    try:
        cur = conn.cursor()

        # 🔹 0) 먼저 존재 여부 확인
        cur.execute("SELECT id FROM travel_trip WHERE trip_code = %s", (trip_code,))
        row = cur.fetchone()
        if not row:
            cur.close()
            conn.close()
            return jsonify({"ok": False, "message": "trip_not_found"}), 404

        # 🔹 1) UPDATE 수행 (값이 안 바뀌어도 OK)
        sql = """
            UPDATE travel_trip
            SET
                title = %s,
                start_date = %s,
                end_date = %s,
                location_text = %s
            WHERE trip_code = %s
        """
        cur.execute(sql, (title, start, end, location, trip_code))
        conn.commit()

        print("[api_trip_update] rowcount =", cur.rowcount)  # 디버깅용

        cur.close()
        conn.close()
        return jsonify({"ok": True})
    except Error as e:
        print("[api_trip_update] DB Update Error:", e)
        try:
            conn.close()
        except Exception:
            pass
        return jsonify({"ok": False, "message": "server_error"}), 500


@app.route("/api/trip/list", methods=["GET"])
def api_trip_list():
    # ?q=키워드 로 검색
    keyword = (request.args.get("q") or "").strip() or None

    ok, err, rows = fetch_trip_list(keyword)
    if not ok:
        return jsonify({"ok": False, "error": err}), 500

    def fmt_date(d):
        # MySQL DATE / DATETIME → "YYYY-MM-DD" 문자열로 정리
        if d is None:
            return None
        if isinstance(d, datetime):
            return d.strftime("%Y-%m-%d")
        try:
            # date 객체일 수도 있음
            return d.isoformat()
        except Exception:
            return str(d)

    items = []
    for r in rows:
        items.append(
            {
                "id": r["id"],
                "trip_code": r["trip_code"],
                "title": r["title"],
                "start_date": fmt_date(r["start_date"]),
                "end_date": fmt_date(r["end_date"]),
                "location": r["location_text"],
                "location_lat": (
                    float(r["location_lat"])
                    if r.get("location_lat") is not None
                    else None
                ),
                "location_lon": (
                    float(r["location_lon"])
                    if r.get("location_lon") is not None
                    else None
                ),
                "thumb_url": r["thumb_url"],
            }
        )

    return jsonify({"ok": True, "items": items})


# ---------- Google OAuth (authCode → access/refresh token) ---------- #


@app.route("/api/google_oauth", methods=["POST"])
def api_google_oauth():
    try:
        data = request.get_json(silent=True) or {}

        auth_code = data.get("auth_code") or data.get("authCode")
        if not auth_code:
            return jsonify({"ok": False, "message": "auth_code missing"}), 400

        token_url = "https://oauth2.googleapis.com/token"
        payload = {
            "code": auth_code,
            "client_id": GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": GOOGLE_OAUTH_CLIENT_SECRET,
            "grant_type": "authorization_code",
        }

        safe_payload = dict(payload)
        safe_payload["client_secret"] = "***"
        print("[/api/google_oauth] payload:", safe_payload)

        resp = requests.post(token_url, data=payload, timeout=10)
        token_data = resp.json()
        print("[/api/google_oauth] token response:", token_data)

        if resp.status_code != 200 or "error" in token_data:
            return (
                jsonify(
                    {
                        "ok": False,
                        "message": token_data.get("error_description")
                        or token_data.get("error")
                        or "token_exchange_failed",
                        "detail": token_data,
                    }
                ),
                400,
            )

        access_token = token_data.get("access_token")
        refresh_token = token_data.get("refresh_token")
        expires_in = token_data.get("expires_in")

        global GOOGLE_TOKENS
        GOOGLE_TOKENS["access_token"] = access_token
        if refresh_token:
            GOOGLE_TOKENS["refresh_token"] = refresh_token
        if expires_in:
            GOOGLE_TOKENS["expiry"] = datetime.utcnow() + timedelta(
                seconds=expires_in - 60
            )

        print("GOOGLE_TOKENS after oauth =", GOOGLE_TOKENS)

        save_tokens_to_file()

        return jsonify(
            {
                "ok": True,
                "access_token": access_token,
                "has_refresh_token": bool(refresh_token),
                "expires_in": expires_in,
            }
        )

    except Exception as e:
        print("google_oauth error:", e)
        return jsonify({"ok": False, "message": "server_error"}), 500


# ---------- 여행 상세 + 사진 목록 ---------- #


@app.route("/api/trip/detail")
def api_trip_detail():
    trip_code = (request.args.get("trip_code") or "").strip()
    if not trip_code:
        return jsonify({"ok": False, "message": "trip_code_required"}), 400

    conn = get_db_connection()
    if conn is None:
        return jsonify({"ok": False, "message": "db_connect_failed"}), 500

    try:
        cur = conn.cursor(dictionary=True)

        # 1) 기본 여행 정보
        cur.execute(
            """
            SELECT
                id,
                trip_code,
                title,
                start_date,
                end_date,
                location_text
            FROM travel_trip
            WHERE trip_code = %s
            """,
            (trip_code,),
        )
        trip = cur.fetchone()
        if not trip:
            cur.close()
            conn.close()
            return jsonify({"ok": False, "message": "trip_not_found"}), 404

        trip_id = trip["id"]

        # 🔹 날짜 문자열(YYYY.MM.DD)로 포맷
        start_str = format_date_for_view(trip.get("start_date"))
        end_str = format_date_for_view(trip.get("end_date"))

        # 🔹 D-Day 계산 (출발일 기준)
        dday_text = ""
        try:
            start_val = trip.get("start_date")
            if isinstance(start_val, datetime):
                start_date_only = start_val.date()
            elif isinstance(start_val, date):
                start_date_only = start_val
            elif isinstance(start_val, str):
                # 문자열인 경우 'YYYY-MM-DD' 기준으로 파싱 시도
                try:
                    start_date_only = datetime.strptime(
                        start_val[:10], "%Y-%m-%d"
                    ).date()
                except Exception:
                    start_date_only = None
            else:
                start_date_only = None

            if start_date_only:
                today = datetime.today().date()
                diff = (start_date_only - today).days
                if diff > 0:
                    dday_text = f"D-{diff}"
                elif diff == 0:
                    dday_text = "D-DAY"
                else:
                    dday_text = f"D+{abs(diff)}"
        except Exception as e:
            print("[/api/trip/detail] dday calc error:", e)

        # 2) 사진 목록 조회 (대표사진 우선)
        cur.execute(
            """
            SELECT
                id,
                file_name,
                is_main,
                google_base_url,
                google_product_url
            FROM travel_trip_photo
            WHERE trip_id = %s
            ORDER BY is_main DESC, file_name ASC, id ASC
            """,
            (trip_id,),
        )
        rows = cur.fetchall()
        cur.close()
        conn.close()

        photos = []
        for row in rows:
            base_url = row.get("google_base_url") or ""  # ← 로컬 썸네일 URL
            product_url = row.get("google_product_url")

            # 🔥 썸네일 URL을 그대로 사용
            thumb_url = base_url

            photos.append(
                {
                    "id": row.get("id"),
                    "thumb_url": thumb_url,
                    "caption": row.get("file_name") or "",
                    "is_main": int(row.get("is_main") or 0),
                    "base_url": base_url,
                    "product_url": product_url,
                }
            )

        return jsonify(
            {
                "ok": True,
                "trip_code": trip["trip_code"],
                "trip_title": trip["title"],
                "trip_start": start_str,  # 예: "2025.12.03"
                "trip_end": end_str,  # 예: "2025.12.03"
                "trip_location": trip["location_text"],
                "dday_text": dday_text,
                "memo": "",
                "photos": photos,
            }
        )

    except Exception as e:
        print("error in /api/trip/detail:", e)
        try:
            conn.close()
        except Exception:
            pass
        return jsonify({"ok": False, "message": "server_error"}), 500


# ---------- Google Photos access_token 갱신 ---------- #


def get_valid_google_access_token():
    global GOOGLE_TOKENS

    access_token = GOOGLE_TOKENS.get("access_token")
    refresh_token = GOOGLE_TOKENS.get("refresh_token")
    expiry = GOOGLE_TOKENS.get("expiry")

    now = datetime.utcnow()

    if access_token and expiry and expiry > now:
        return access_token

    if not refresh_token:
        print("[get_valid_google_access_token] no refresh_token")
        return None

    token_url = "https://oauth2.googleapis.com/token"
    payload = {
        "client_id": GOOGLE_OAUTH_CLIENT_ID,
        "client_secret": GOOGLE_OAUTH_CLIENT_SECRET,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    }

    safe_payload = dict(payload)
    safe_payload["client_secret"] = "***"
    print("[refresh_token] payload:", safe_payload)

    resp = requests.post(token_url, data=payload, timeout=10)
    data = resp.json()
    print("[refresh_token] response:", data)

    if resp.status_code != 200 or "error" in data:
        print("[refresh_token] failed")
        return None

    new_access = data.get("access_token")
    expires_in = data.get("expires_in", 0)

    GOOGLE_TOKENS["access_token"] = new_access
    GOOGLE_TOKENS["expiry"] = datetime.utcnow() + timedelta(seconds=expires_in - 60)

    save_tokens_to_file()

    return new_access


# ---------- Google Photos 앨범 생성/캐시 ---------- #


def ensure_album(access_token: str, title: str) -> Optional[str]:
    global GOOGLE_TOKENS

    cached_id = GOOGLE_TOKENS.get("album_id")
    if cached_id:
        print(f"[ensure_album] use cached album_id={cached_id}")
        return cached_id

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }
    url_create = "https://photoslibrary.googleapis.com/v1/albums"

    payload = {
        "album": {
            "title": title,
        }
    }

    resp = requests.post(url_create, headers=headers, json=payload, timeout=10)
    data = resp.json()
    print("[ensure_album] create album response:", data)

    if "error" in data:
        return None

    album_id = data.get("id")
    if album_id:
        GOOGLE_TOKENS["album_id"] = album_id
        save_tokens_to_file()
        print(f"[ensure_album] new album_id cached = {album_id}")

    return album_id


# ---------- Google Photos 업로드 토큰 ---------- #


def upload_to_google_photos(access_token: str, file_bytes: bytes, filename: str):
    """
    file_bytes: 업로드할 원본 이미지 바이트
    filename:   표시용 파일명
    """
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/octet-stream",
        "X-Goog-Upload-Protocol": "raw",
        "X-Goog-Upload-File-Name": secure_filename(filename or "photo.jpg"),
    }

    url = "https://photoslibrary.googleapis.com/v1/uploads"
    resp = requests.post(url, headers=headers, data=file_bytes, timeout=30)

    if resp.status_code != 200:
        print("[upload_to_google_photos] error:", resp.status_code, resp.text)
        return None

    upload_token = resp.text.strip()
    print("[upload_to_google_photos] uploadToken =", upload_token)
    return upload_token


# ---------- 사진 업로드 + DB 저장 ---------- #


@app.route("/api/photos/upload", methods=["POST"])
def api_photos_upload():
    print("GOOGLE_TOKENS at upload =", GOOGLE_TOKENS)

    try:
        # 0) 먼저 trip_code 필수
        trip_code = (request.form.get("trip_code") or "").strip()
        if not trip_code:
            return jsonify({"ok": False, "message": "trip_code_required"}), 400

        trip_id = get_trip_id_by_code(trip_code)
        if not trip_id:
            return jsonify({"ok": False, "message": "trip_not_found"}), 400

        # 🔹 프론트에서 온 "대표로 찍힌 새 사진 인덱스" (없으면 None)
        main_new_index_raw = request.form.get("main_new_index")
        force_main_index = None
        if main_new_index_raw not in (None, "", "null"):
            try:
                force_main_index = int(main_new_index_raw)
            except ValueError:
                force_main_index = None

        # 🔍 이 여행에 기존 사진이 있는지 확인
        existing_count = 0
        try:
            conn_check = get_db_connection()
            if conn_check:
                cur_chk = conn_check.cursor()
                cur_chk.execute(
                    "SELECT COUNT(*) FROM travel_trip_photo WHERE trip_id = %s",
                    (trip_id,),
                )
                row = cur_chk.fetchone()
                if row:
                    existing_count = row[0]
                cur_chk.close()
                conn_check.close()
        except Exception as e:
            print("[api_photos_upload] existing photo count error:", e)

        # ▶️ 이 여행에 사진이 한 장도 없으면 = 첫 업로드
        is_first_upload_for_trip = existing_count == 0
        print(
            f"[api_photos_upload] existing_count={existing_count}, "
            f"is_first_upload_for_trip={is_first_upload_for_trip}, "
            f"force_main_index={force_main_index}"
        )

        # 1) Google access_token 확보
        access_token = get_valid_google_access_token()
        if not access_token:
            return (
                jsonify(
                    {
                        "ok": False,
                        "message": "no_google_token (login first on mobile)",
                    }
                ),
                401,
            )

        # 2) 업로드된 파일들
        files = request.files.getlist("photos")
        if not files:
            return jsonify({"ok": False, "message": "no_files"}), 400

        # 3) 폼에서 여행 기본 정보 (옵션)
        trip_title = request.form.get("trip_title", "").strip()
        trip_location = request.form.get("trip_location", "").strip()
        trip_start = request.form.get("trip_start", "").strip()
        trip_end = request.form.get("trip_end", "").strip()

        # 4) 썸네일 저장용 디렉토리 (서버 실제 경로)
        thumb_base_dir = os.path.join(app.root_path, "static", "trip_photos", trip_code)
        os.makedirs(thumb_base_dir, exist_ok=True)

        # 5) 앨범 보장
        album_id = ensure_album(access_token, "mytravel app")
        if not album_id:
            return jsonify({"ok": False, "message": "album_error"}), 500

        # 6) uploads → uploadToken 리스트 & 썸네일 메타
        upload_tokens = []
        file_meta_list = []  # (idx, filename, thumb_url)

        for idx, f in enumerate(files):
            file_bytes = f.read()
            if not file_bytes:
                continue

            original_filename = f.filename or f"photo_{idx+1}.jpg"
            safe_name = secure_filename(original_filename)

            # 6-1) 서버 로컬 썸네일 생성 (🔥원본 저장 X, 썸네일로 리사이즈 저장)
            thumb_filename = f"{uuid.uuid4().hex}.jpg"
            thumb_fs_path = os.path.join(thumb_base_dir, thumb_filename)

            # 🔥 썸네일로 리사이즈 저장
            save_thumbnail_from_bytes(
                image_bytes=file_bytes,
                save_path=thumb_fs_path,
                max_size=600,
                quality=70,
            )

            # 웹에서 접근 가능한 URL
            thumb_url = f"/static/trip_photos/{trip_code}/{thumb_filename}"

            file_meta_list.append(
                {
                    "idx": idx,
                    "filename": original_filename,
                    "thumb_url": thumb_url,
                }
            )

            # 6-2) Google Photos 업로드 토큰
            upload_token = upload_to_google_photos(
                access_token, file_bytes, original_filename
            )
            if upload_token:
                upload_tokens.append(upload_token)

        if not upload_tokens:
            return jsonify({"ok": False, "message": "upload_token_failed"}), 500

        # 7) batchCreate 로 Google Photos 에 등록
        batch_body = {
            "albumId": album_id,
            "newMediaItems": [
                {
                    "description": trip_title or "",
                    "simpleMediaItem": {"uploadToken": t},
                }
                for t in upload_tokens
            ],
        }

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }
        resp = requests.post(
            "https://photoslibrary.googleapis.com/v1/mediaItems:batchCreate",
            headers=headers,
            json=batch_body,
            timeout=30,
        )
        data = resp.json()
        print("[batchCreate] response:", data)

        if resp.status_code != 200 or "newMediaItemResults" not in data:
            return (
                jsonify(
                    {
                        "ok": False,
                        "message": "google_batch_create_failed",
                        "detail": data,
                    }
                ),
                500,
            )

        # 🔥 새 사진을 대표사진으로 강제로 지정해야 하는 경우,
        #     기존 대표사진 is_main 전부 0으로 초기화
        if force_main_index is not None:
            try:
                conn_reset = get_db_connection()
                if conn_reset:
                    cur_reset = conn_reset.cursor()
                    cur_reset.execute(
                        "UPDATE travel_trip_photo SET is_main = 0 WHERE trip_id = %s",
                        (trip_id,),
                    )
                    conn_reset.commit()
                    cur_reset.close()
                    conn_reset.close()
            except Exception as e:
                print("[api_photos_upload] reset is_main error:", e)

        # 8) Google Photos 결과를 travel_trip_photo 에 저장
        results = data.get("newMediaItemResults", []) or []
        saved_count = 0

        for idx, item in enumerate(results):
            status = item.get("status", {}) or {}
            # status.code == 0 이면 성공
            if status.get("code") not in (0, None):
                print("[batchCreate] item error:", status)
                continue

            media = item.get("mediaItem", {}) or {}
            media_id = media.get("id")
            product_url = media.get("productUrl") or ""
            file_name = media.get("filename") or ""

            # 방금 우리가 만든 로컬 썸네일 URL 매칭 (업로드 순서 기준)
            local_thumb_url = ""
            if idx < len(file_meta_list):
                local_thumb_url = file_meta_list[idx]["thumb_url"]
                if not file_name:
                    file_name = file_meta_list[idx]["filename"]

            print(
                "[DEBUG] final local_thumb_url for DB insert:",
                local_thumb_url,
            )

            # 🔥 기본은 대표사진 아님
            is_main = 0

            # 🔥 프론트에서 "이 업로드 묶음 중 main_new_index"를 지정한 경우 → 그 인덱스를 대표로
            if force_main_index is not None and idx == force_main_index:
                is_main = 1
            # 🔥 그게 없고, 이 여행 첫 업로드라면 → 첫 번째 사진을 대표로
            elif force_main_index is None and is_first_upload_for_trip and idx == 0:
                is_main = 1

            ok_photo, err_photo = insert_trip_photo(
                trip_id=trip_id,
                file_name=file_name,
                is_main=is_main,
                media_id=media_id,
                base_url=local_thumb_url,  # 🔥 로컬 썸네일 URL 저장
                product_url=product_url,
            )

            if ok_photo:
                saved_count += 1
            else:
                print("[insert_trip_photo] failed:", err_photo)

        return jsonify(
            {
                "ok": True,
                "trip_code": trip_code,
                "saved_photos": saved_count,
                "google_result": data,
            }
        )

    except Exception as e:
        print("api_photos_upload error:", e)
        return jsonify({"ok": False, "message": "server_error"}), 500


@app.route("/api/trip/photo/set_main", methods=["POST"])
def api_set_main_photo():
    """
    특정 여행(trip_code)에서 한 장의 사진(photo_id)을 대표사진(is_main=1)으로 지정
      - 해당 trip의 다른 사진들은 모두 is_main=0으로 초기화
    """
    try:
        data = request.get_json(silent=True) or {}
        trip_code = (data.get("trip_code") or "").strip()
        photo_id = data.get("photo_id")

        if not trip_code or not photo_id:
            return (
                jsonify({"ok": False, "message": "trip_code_and_photo_id_required"}),
                400,
            )

        conn = get_db_connection()
        if conn is None:
            return jsonify({"ok": False, "message": "db_connect_failed"}), 500

        cur = conn.cursor()

        # 1) trip_code → trip_id 조회
        cur.execute("SELECT id FROM travel_trip WHERE trip_code = %s", (trip_code,))
        row = cur.fetchone()
        if not row:
            cur.close()
            conn.close()
            return jsonify({"ok": False, "message": "trip_not_found"}), 404

        trip_id = row[0]

        # 2) 해당 trip의 모든 사진 is_main=0
        cur.execute(
            "UPDATE travel_trip_photo SET is_main = 0 WHERE trip_id = %s", (trip_id,)
        )

        # 3) 이번에 선택된 사진만 is_main=1
        cur.execute(
            """
            UPDATE travel_trip_photo
            SET is_main = 1
            WHERE id = %s AND trip_id = %s
            """,
            (photo_id, trip_id),
        )

        conn.commit()
        cur.close()
        conn.close()

        return jsonify({"ok": True})
    except Exception as e:
        print("[api_set_main_photo] error:", e)
        return jsonify({"ok": False, "message": "server_error"}), 500


@app.route("/api/trip/photo/delete_batch", methods=["POST"])
def api_delete_trip_photos_batch():
    try:
        data = request.get_json(silent=True) or {}
        trip_code = (data.get("trip_code") or "").strip()
        photo_ids = data.get("photo_ids") or []

        if not trip_code:
            return jsonify({"ok": False, "message": "trip_code_required"}), 400
        if not isinstance(photo_ids, list) or not photo_ids:
            return jsonify({"ok": False, "message": "photo_ids_required"}), 400

        # 숫자만 정리
        cleaned_ids = []
        for x in photo_ids:
            try:
                cleaned_ids.append(int(x))
            except Exception:
                pass
        cleaned_ids = list(sorted(set(cleaned_ids)))
        if not cleaned_ids:
            return jsonify({"ok": False, "message": "no_valid_photo_ids"}), 400

        conn = get_db_connection()
        if conn is None:
            return jsonify({"ok": False, "message": "db_connect_failed"}), 500

        cur = conn.cursor(dictionary=True)

        # trip_code -> trip_id
        cur.execute("SELECT id FROM travel_trip WHERE trip_code = %s", (trip_code,))
        row = cur.fetchone()
        if not row:
            cur.close()
            conn.close()
            return jsonify({"ok": False, "message": "trip_not_found"}), 404
        trip_id = row["id"]

        # 삭제 대상이 진짜 이 trip에 속하는지 확인 + 로컬 썸네일 경로 확보
        placeholders = ",".join(["%s"] * len(cleaned_ids))
        cur.execute(
            f"""
            SELECT id, google_base_url, is_main
            FROM travel_trip_photo
            WHERE trip_id = %s AND id IN ({placeholders})
            """,
            tuple([trip_id] + cleaned_ids),
        )
        targets = cur.fetchall() or []

        if not targets:
            cur.close()
            conn.close()
            return jsonify({"ok": True, "deleted": 0})

        # DB 삭제
        target_ids = [t["id"] for t in targets]
        placeholders2 = ",".join(["%s"] * len(target_ids))
        cur.execute(
            f"DELETE FROM travel_trip_photo WHERE trip_id = %s AND id IN ({placeholders2})",
            tuple([trip_id] + target_ids),
        )

        conn.commit()

        # 로컬 파일 삭제 (google_base_url은 현재 로컬 썸네일 URL로 쓰고 있음 :contentReference[oaicite:6]{index=6})
        deleted_files = 0
        for t in targets:
            base_url = (t.get("google_base_url") or "").strip()
            # 예: /static/trip_photos/<trip_code>/<filename>
            if base_url.startswith("/static/"):
                fs_path = os.path.join(app.root_path, base_url.lstrip("/"))
                try:
                    if os.path.isfile(fs_path):
                        os.remove(fs_path)
                        deleted_files += 1
                except Exception as e:
                    print("[delete_batch] file remove error:", e, fs_path)

        # 대표사진(is_main) 공백이 됐으면 남아있는 것 중 하나를 대표로 복구
        cur2 = conn.cursor()
        cur2.execute(
            "SELECT COUNT(*) AS c FROM travel_trip_photo WHERE trip_id=%s AND is_main=1",
            (trip_id,),
        )
        c1 = cur2.fetchone()[0]
        if c1 == 0:
            cur2.execute(
                "SELECT id FROM travel_trip_photo WHERE trip_id=%s ORDER BY id ASC LIMIT 1",
                (trip_id,),
            )
            r = cur2.fetchone()
            if r:
                cur2.execute(
                    "UPDATE travel_trip_photo SET is_main=1 WHERE id=%s AND trip_id=%s",
                    (r[0], trip_id),
                )
                conn.commit()

        cur2.close()
        cur.close()
        conn.close()

        return jsonify(
            {"ok": True, "deleted": len(target_ids), "deleted_files": deleted_files}
        )

    except Exception as e:
        print("[api_delete_trip_photos_batch] error:", e)
        return jsonify({"ok": False, "message": "server_error"}), 500


@app.route("/api/trip/delete", methods=["POST"])
def api_trip_delete():
    """
    trip_code 로 해당 여행의
      1) travel_trip_photo 레코드 삭제
      2) travel_trip 레코드 삭제
      3) static/trip_photos/<trip_code>/ 디렉토리 삭제(있으면)
    """
    trip_code = (request.form.get("trip_code") or "").strip()
    if not trip_code:
        return jsonify({"ok": False, "message": "trip_code_required"}), 400

    conn = get_db_connection()
    if conn is None:
        return jsonify({"ok": False, "message": "db_connect_failed"}), 500

    try:
        cur = conn.cursor()

        # 1) trip_code로 id 조회
        cur.execute("SELECT id FROM travel_trip WHERE trip_code = %s", (trip_code,))
        row = cur.fetchone()
        if not row:
            cur.close()
            conn.close()
            return jsonify({"ok": False, "message": "trip_not_found"}), 404

        trip_id = row[0]

        # 2) 사진 레코드 먼저 삭제
        cur.execute("DELETE FROM travel_trip_photo WHERE trip_id = %s", (trip_id,))

        # 3) 여행 레코드 삭제
        cur.execute("DELETE FROM travel_trip WHERE id = %s", (trip_id,))

        conn.commit()
        cur.close()
        conn.close()

        # 4) 로컬 썸네일 폴더도 같이 삭제 (static/trip_photos/<trip_code>)
        photos_dir = os.path.join(app.root_path, "static", "trip_photos", trip_code)
        try:
            if os.path.isdir(photos_dir):
                shutil.rmtree(photos_dir)
                print(f"[api_trip_delete] removed dir: {photos_dir}")
        except Exception as e:
            # 썸네일 폴더 삭제 실패해도 치명적은 아니니 로그만
            print("[api_trip_delete] remove dir error:", e)

        return jsonify({"ok": True})

    except Error as e:
        print("[api_trip_delete] DB Error:", e)
        try:
            conn.close()
        except Exception:
            pass
        return jsonify({"ok": False, "message": "server_error"}), 500


@app.route("/api/trip/list_map")
def api_trip_list_map():
    keyword = (request.args.get("q") or "").strip() or None

    conn = get_db_connection()
    if conn is None:
        return jsonify({"ok": False, "message": "db_connect_failed"}), 500

    cur = conn.cursor(dictionary=True)

    sql = """
        SELECT
            t.trip_code,
            t.title,
            t.location_lat,
            t.location_lon,
            (SELECT google_base_url
             FROM travel_trip_photo
             WHERE trip_id = t.id AND is_main = 1
             LIMIT 1)
            AS thumb_url
        FROM travel_trip t
    """
    params = []
    if keyword:
        sql += " WHERE t.title LIKE %s"
        params.append(f"%{keyword}%")

    cur.execute(sql, params)
    rows = cur.fetchall()
    cur.close()
    conn.close()

    return jsonify({"ok": True, "items": rows})


# ---------- 연/월 리포트용 trip_code 조회 ---------- #


@app.route("/api/trip/report", methods=["GET"])
def api_trip_report():
    key = (request.args.get("q") or "").strip()
    if not key:
        return jsonify({"ok": False, "items": [], "stats": {}})

    pattern = key + "%"

    conn = get_db_connection()
    if conn is None:
        return jsonify({"ok": False, "items": [], "stats": {}})

    try:
        cur = conn.cursor(dictionary=True)
        sql = """
            SELECT
                trip_code,
                title,
                start_date,
                end_date,
                location_text,
                location_lat,
                location_lon
            FROM travel_trip
            WHERE DATE_FORMAT(start_date, '%Y%m%d') LIKE %s
            ORDER BY start_date ASC
        """
        cur.execute(sql, (pattern,))
        rows = cur.fetchall()
        cur.close()
        conn.close()

        if not rows:
            return jsonify({"ok": True, "items": [], "stats": {}})

        # ----- 통계 계산 -----
        trip_count = len(rows)
        total_days = 0
        location_count = {}

        for r in rows:
            sd = r["start_date"]
            ed = r["end_date"]

            if isinstance(sd, datetime):
                sd = sd.date()
            if isinstance(ed, datetime):
                ed = ed.date()

            days = (ed - sd).days + 1 if sd and ed else 1
            total_days += days

            loc = (r["location_text"] or "미정").strip()
            location_count[loc] = location_count.get(loc, 0) + 1

        stats = {
            "trip_count": trip_count,
            "total_days": total_days,
            "locations": location_count,
        }

        # ----- 프론트로 내려줄 items -----
        items = []
        for r in rows:
            sd = r["start_date"]
            if isinstance(sd, (datetime, date)):
                sd = sd.strftime("%Y-%m-%d")

            items.append(
                {
                    "trip_code": r["trip_code"],
                    "title": r["title"],
                    "start_date": sd,  # "YYYY-MM-DD"
                    "location": r["location_text"],
                    "location_lat": (
                        float(r["location_lat"])
                        if r["location_lat"] is not None
                        else None
                    ),
                    "location_lon": (
                        float(r["location_lon"])
                        if r["location_lon"] is not None
                        else None
                    ),
                }
            )

        return jsonify({"ok": True, "items": items, "stats": stats})

    except Exception as e:
        print("/api/trip/report error:", e)
        return jsonify({"ok": False, "items": [], "stats": {}})


def save_thumbnail_from_bytes(image_bytes, save_path, max_size=600, quality=70):
    """
    업로드된 원본 바이트 → 리사이즈 썸네일 JPG 저장
    """
    with Image.open(BytesIO(image_bytes)) as img:
        img = ImageOps.exif_transpose(img)  # ✅ 회전 보정
        img = img.convert("RGB")

        # 긴 변 기준 리사이즈
        img.thumbnail((max_size, max_size))

        img.save(save_path, format="JPEG", quality=quality, optimize=True)


def create_upload_job(trip_code: str, total: int) -> str:
    job_id = uuid.uuid4().hex  # 32 chars
    conn = get_db_connection()
    if not conn:
        raise Exception("db_connect_failed")
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO travel_upload_job (id, trip_code, total, done, failed, status, message)
        VALUES (%s, %s, %s, 0, 0, 'queued', NULL)
        """,
        (job_id, trip_code, int(total)),
    )
    conn.commit()
    cur.close()
    conn.close()
    return job_id


def update_upload_job(
    job_id: str, *, done=None, failed=None, status=None, message=None
):
    fields = []
    params = []
    if done is not None:
        fields.append("done=%s")
        params.append(int(done))
    if failed is not None:
        fields.append("failed=%s")
        params.append(int(failed))
    if status is not None:
        fields.append("status=%s")
        params.append(status)
    if message is not None:
        fields.append("message=%s")
        params.append(message)

    if not fields:
        return

    sql = "UPDATE travel_upload_job SET " + ", ".join(fields) + " WHERE id=%s"
    params.append(job_id)

    conn = get_db_connection()
    if not conn:
        return
    cur = conn.cursor()
    cur.execute(sql, tuple(params))
    conn.commit()
    cur.close()
    conn.close()


def get_upload_job(job_id: str):
    conn = get_db_connection()
    if not conn:
        return None
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT * FROM travel_upload_job WHERE id=%s", (job_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    return row


def create_upload_job_item(
    job_id: str,
    trip_code: str,
    idx: int,
    original_filename: str,
    tmp_path: str,
    thumb_url: str,
):
    conn = get_db_connection()
    if not conn:
        raise Exception("db_connect_failed")
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO travel_upload_job_item
          (job_id, trip_code, idx, original_filename, tmp_path, thumb_url, status, error_message)
        VALUES
          (%s, %s, %s, %s, %s, %s, 'pending', NULL)
        """,
        (job_id, trip_code, int(idx), original_filename, tmp_path, thumb_url),
    )
    conn.commit()
    cur.close()
    conn.close()


def set_upload_job_item_status(
    item_id: int,
    status: str,
    error_message: Optional[str] = None,
    google_media_id: Optional[str] = None,
    google_product_url: Optional[str] = None,
):
    conn = get_db_connection()
    if not conn:
        return
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE travel_upload_job_item
        SET status=%s,
            error_message=%s,
            google_media_id=%s,
            google_product_url=%s
        WHERE id=%s
        """,
        (status, error_message, google_media_id, google_product_url, int(item_id)),
    )
    conn.commit()
    cur.close()
    conn.close()


def fetch_pending_items(job_id: str):
    conn = get_db_connection()
    if not conn:
        return []
    cur = conn.cursor(dictionary=True)
    cur.execute(
        """
        SELECT id, idx, original_filename, tmp_path, thumb_url, status
        FROM travel_upload_job_item
        WHERE job_id=%s AND status='pending'
        ORDER BY idx ASC, id ASC
        """,
        (job_id,),
    )
    rows = cur.fetchall() or []
    cur.close()
    conn.close()
    return rows


def count_job_item_stats(job_id: str):
    """
    job_item 기준으로 total/done/failed/running/pending 집계
    """
    conn = get_db_connection()
    if not conn:
        return {"total": 0, "done": 0, "failed": 0, "running": 0, "pending": 0}

    cur = conn.cursor()
    cur.execute(
        """
        SELECT
          SUM(CASE WHEN status IN ('pending','running','ok','failed') THEN 1 ELSE 0 END) AS total,
          SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) AS done,
          SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,
          SUM(CASE WHEN status='running' THEN 1 ELSE 0 END) AS running,
          SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) AS pending
        FROM travel_upload_job_item
        WHERE job_id=%s
        """,
        (job_id,),
    )
    row = cur.fetchone() or (0, 0, 0, 0, 0)
    cur.close()
    conn.close()

    return {
        "total": int(row[0] or 0),
        "done": int(row[1] or 0),
        "failed": int(row[2] or 0),
        "running": int(row[3] or 0),
        "pending": int(row[4] or 0),
    }


def sync_job_header_from_items(job_id: str):
    """
    travel_upload_job(done/failed/status/message)을 job_item 집계로 동기화
    """
    stats = count_job_item_stats(job_id)
    total = stats["total"]
    done = stats["done"]
    failed = stats["failed"]
    pending = stats["pending"]
    running = stats["running"]

    # status 결정
    if total == 0:
        status = "failed"
        msg = "no_items"
    elif done == total:
        status = "done"
        msg = "" if failed == 0 else "partial_failed"
    elif failed == total:
        status = "failed"
        msg = "all_failed"
    elif running > 0 or pending > 0:
        status = "running"
        msg = ""
    else:
        status = "running"
        msg = ""

    update_upload_job(job_id, done=done, failed=failed, status=status, message=msg)
    return stats, status, msg


def reset_failed_items_to_pending(job_id: str) -> int:
    """
    failed → pending으로 되돌려 재시도 대상 만들기
    """
    conn = get_db_connection()
    if not conn:
        return 0
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE travel_upload_job_item
        SET status='pending', error_message=NULL, google_media_id=NULL, google_product_url=NULL
        WHERE job_id=%s AND status='failed'
        """,
        (job_id,),
    )
    conn.commit()
    n = cur.rowcount or 0
    cur.close()
    conn.close()
    return int(n)


@app.route("/api/photos/upload_progress", methods=["GET"])
def api_photos_upload_progress():
    job_id = (request.args.get("job_id") or "").strip()
    if not job_id:
        return jsonify({"ok": False, "message": "job_id_required"}), 400

    row = get_upload_job(job_id)
    if not row:
        return jsonify({"ok": False, "message": "job_not_found"}), 404

    # ✅ item 집계 → 헤더 동기화
    stats, status, msg = sync_job_header_from_items(job_id)

    return jsonify(
        {
            "ok": True,
            "job_id": row["id"],
            "trip_code": row["trip_code"],
            "total": int(stats["total"]),
            "done": int(stats["done"]),
            "failed": int(stats["failed"]),
            "status": status,
            "message": msg or "",
        }
    )


def _run_upload_job_in_background(
    job_id: str,
    trip_code: str,
    trip_id: int,
    trip_title: str,
    force_main_index,
    is_first_upload_for_trip: bool,
):
    try:
        update_upload_job(job_id, status="running", message=None)

        access_token = get_valid_google_access_token()
        if not access_token:
            update_upload_job(job_id, status="failed", message="no_google_token")
            return

        album_id = ensure_album(access_token, "mytravel app")
        if not album_id:
            update_upload_job(job_id, status="failed", message="album_error")
            return

        # 대표사진 강제 지정이면 기존 대표 초기화(기존 로직 유지)
        if force_main_index is not None:
            try:
                conn_reset = get_db_connection()
                if conn_reset:
                    cur_reset = conn_reset.cursor()
                    cur_reset.execute(
                        "UPDATE travel_trip_photo SET is_main=0 WHERE trip_id=%s",
                        (trip_id,),
                    )
                    conn_reset.commit()
                    cur_reset.close()
                    conn_reset.close()
            except Exception as e:
                print("[upload_job] reset is_main error:", e)

        headers_json = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }

        # ✅ pending item만 처리 (재시도도 동일 로직)
        pending_items = fetch_pending_items(job_id)
        for it in pending_items:
            item_id = int(it["id"])
            idx = int(it["idx"] or 0)
            tmp_path = (it["tmp_path"] or "").strip()
            orig_name = (it["original_filename"] or "").strip()
            local_thumb_url = (it["thumb_url"] or "").strip()

            # item 시작
            set_upload_job_item_status(item_id, "running", error_message=None)

            try:
                if not tmp_path or not os.path.isfile(tmp_path):
                    set_upload_job_item_status(
                        item_id, "failed", error_message="tmp_file_missing"
                    )
                    sync_job_header_from_items(job_id)
                    continue

                with open(tmp_path, "rb") as f:
                    file_bytes = f.read()

                upload_token = upload_to_google_photos(
                    access_token, file_bytes, orig_name or "photo.jpg"
                )
                if not upload_token:
                    set_upload_job_item_status(
                        item_id, "failed", error_message="upload_token_failed"
                    )
                    sync_job_header_from_items(job_id)
                    continue

                body = {
                    "albumId": album_id,
                    "newMediaItems": [
                        {
                            "description": trip_title or "",
                            "simpleMediaItem": {"uploadToken": upload_token},
                        }
                    ],
                }

                resp = requests.post(
                    "https://photoslibrary.googleapis.com/v1/mediaItems:batchCreate",
                    headers=headers_json,
                    json=body,
                    timeout=30,
                )
                data = resp.json()

                if resp.status_code != 200 or "newMediaItemResults" not in data:
                    set_upload_job_item_status(
                        item_id, "failed", error_message="google_batch_create_failed"
                    )
                    sync_job_header_from_items(job_id)
                    continue

                r0 = (data.get("newMediaItemResults") or [None])[0] or {}
                st = r0.get("status", {}) or {}
                if st.get("code") not in (0, None):
                    set_upload_job_item_status(item_id, "failed", error_message=str(st))
                    sync_job_header_from_items(job_id)
                    continue

                media = r0.get("mediaItem", {}) or {}
                media_id = media.get("id")
                product_url = media.get("productUrl") or ""
                file_name = media.get("filename") or (orig_name or "")

                # 대표사진 결정 로직(기존 의미 유지)
                is_main = 0
                if force_main_index is not None and idx == force_main_index:
                    is_main = 1
                elif force_main_index is None and is_first_upload_for_trip and idx == 0:
                    is_main = 1

                ok_photo, err_photo = insert_trip_photo(
                    trip_id=trip_id,
                    file_name=file_name,
                    is_main=is_main,
                    media_id=media_id,
                    base_url=local_thumb_url,
                    product_url=product_url,
                )
                if not ok_photo:
                    print("[upload_job] insert_trip_photo failed:", err_photo)

                # ✅ item 성공 처리
                set_upload_job_item_status(
                    item_id,
                    "ok",
                    error_message=None,
                    google_media_id=media_id,
                    google_product_url=product_url,
                )

                # 진행률 동기화
                sync_job_header_from_items(job_id)

            except Exception as e:
                print("[upload_job] item error:", e)
                set_upload_job_item_status(item_id, "failed", error_message=str(e))
                sync_job_header_from_items(job_id)

        # ✅ 최종 상태 동기화
        sync_job_header_from_items(job_id)

    finally:
        # ✅ 실패가 남아있으면 tmp 유지(재시도 위해)
        try:
            stats = count_job_item_stats(job_id)
            if stats["failed"] == 0:
                tmp_dir = os.path.join(app.root_path, "static", "_upload_tmp", job_id)
                if os.path.isdir(tmp_dir):
                    shutil.rmtree(tmp_dir)
        except Exception as e:
            print("[upload_job] cleanup error:", e)


@app.route("/api/photos/upload_retry", methods=["POST"])
def api_photos_upload_retry():
    """
    실패한 사진만 pending으로 되돌리고, 같은 job_id로 백그라운드 재실행
    body: { job_id: "..." }
    """
    try:
        data = request.get_json(silent=True) or {}
        job_id = (data.get("job_id") or "").strip()
        if not job_id:
            return jsonify({"ok": False, "message": "job_id_required"}), 400

        job = get_upload_job(job_id)
        if not job:
            return jsonify({"ok": False, "message": "job_not_found"}), 404

        trip_code = job["trip_code"]
        trip_id = get_trip_id_by_code(trip_code)
        if not trip_id:
            return jsonify({"ok": False, "message": "trip_not_found"}), 400

        # failed → pending 리셋
        retried = reset_failed_items_to_pending(job_id)

        if retried <= 0:
            # 재시도할 게 없음
            sync_job_header_from_items(job_id)
            return (
                jsonify({"ok": True, "retried": 0, "message": "no_failed_items"}),
                200,
            )

        # 헤더를 queued/running으로 되돌림
        update_upload_job(job_id, status="queued", message="")

        # trip_title은 DB에서 굳이 다시 뽑지 않아도 되지만,
        # 업로드 description용으로 쓰고 있어서 간단히 여행 title 조회
        trip_title = ""
        try:
            conn = get_db_connection()
            if conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT title FROM travel_trip WHERE trip_code=%s", (trip_code,)
                )
                r = cur.fetchone()
                if r:
                    trip_title = r[0] or ""
                cur.close()
                conn.close()
        except Exception:
            pass

        # force_main_index / is_first_upload_for_trip은 “재시도”에서는 바꾸지 않는 게 안전
        # -> 대표사진 로직이 흔들리지 않게, 재시도는 is_main=0으로 들어갈 수도 있음
        #    (현재 로직은 idx==0일 때만 대표 가능)
        # 그래서 기존과 동일하게 계산:
        existing_count = 0
        try:
            conn_check = get_db_connection()
            if conn_check:
                cur_chk = conn_check.cursor()
                cur_chk.execute(
                    "SELECT COUNT(*) FROM travel_trip_photo WHERE trip_id=%s",
                    (trip_id,),
                )
                row = cur_chk.fetchone()
                if row:
                    existing_count = row[0]
                cur_chk.close()
                conn_check.close()
        except Exception:
            pass
        is_first_upload_for_trip = existing_count == 0

        # 대표 인덱스는 재시도에서는 건드리지 않는 걸 권장(None)
        force_main_index = None

        t = threading.Thread(
            target=_run_upload_job_in_background,
            args=(
                job_id,
                trip_code,
                trip_id,
                trip_title,
                force_main_index,
                is_first_upload_for_trip,
            ),
            daemon=False,
        )
        t.start()

        return jsonify({"ok": True, "retried": retried, "job_id": job_id})

    except Exception as e:
        print("[api_photos_upload_retry] error:", e)
        return jsonify({"ok": False, "message": "server_error"}), 500


@app.route("/api/photos/upload_async", methods=["POST"])
def api_photos_upload_async():
    try:
        trip_code = (request.form.get("trip_code") or "").strip()
        if not trip_code:
            return jsonify({"ok": False, "message": "trip_code_required"}), 400

        trip_id = get_trip_id_by_code(trip_code)
        if not trip_id:
            return jsonify({"ok": False, "message": "trip_not_found"}), 400

        # 대표 인덱스
        main_new_index_raw = request.form.get("main_new_index")
        force_main_index = None
        if main_new_index_raw not in (None, "", "null"):
            try:
                force_main_index = int(main_new_index_raw)
            except Exception:
                force_main_index = None

        # 첫 업로드 여부
        existing_count = 0
        try:
            conn_check = get_db_connection()
            if conn_check:
                cur_chk = conn_check.cursor()
                cur_chk.execute(
                    "SELECT COUNT(*) FROM travel_trip_photo WHERE trip_id=%s",
                    (trip_id,),
                )
                row = cur_chk.fetchone()
                if row:
                    existing_count = row[0]
                cur_chk.close()
                conn_check.close()
        except Exception as e:
            print("[upload_async] existing_count error:", e)

        is_first_upload_for_trip = existing_count == 0

        files = request.files.getlist("photos")
        if not files:
            return jsonify({"ok": False, "message": "no_files"}), 400

        trip_title = request.form.get("trip_title", "").strip()

        # job 생성
        job_id = create_upload_job(trip_code, total=len(files))

        # 임시 원본 폴더
        tmp_dir = os.path.join(app.root_path, "static", "_upload_tmp", job_id)
        os.makedirs(tmp_dir, exist_ok=True)

        # 썸네일 폴더
        thumb_base_dir = os.path.join(app.root_path, "static", "trip_photos", trip_code)
        os.makedirs(thumb_base_dir, exist_ok=True)

        saved_count = 0
        for idx, f in enumerate(files):
            file_bytes = f.read()
            if not file_bytes:
                continue

            original_filename = f.filename or f"photo_{idx+1}.jpg"
            safe_name = secure_filename(original_filename)

            # 썸네일 저장(네 함수 사용)
            thumb_filename = f"{uuid.uuid4().hex}.jpg"
            thumb_fs_path = os.path.join(thumb_base_dir, thumb_filename)
            save_thumbnail_from_bytes(
                file_bytes, thumb_fs_path, max_size=600, quality=70
            )
            thumb_url = f"/static/trip_photos/{trip_code}/{thumb_filename}"

            # 원본 임시 저장
            tmp_path = os.path.join(tmp_dir, f"{idx+1}_{safe_name}")
            with open(tmp_path, "wb") as out:
                out.write(file_bytes)

            # job_item 생성
            create_upload_job_item(
                job_id, trip_code, idx, original_filename, tmp_path, thumb_url
            )
            saved_count += 1

        if saved_count == 0:
            update_upload_job(job_id, status="failed", message="no_files_saved")
            return jsonify({"ok": False, "message": "no_files_saved"}), 400

        # 백그라운드 시작
        t = threading.Thread(
            target=_run_upload_job_in_background,
            args=(
                job_id,
                trip_code,
                trip_id,
                trip_title,
                force_main_index,
                is_first_upload_for_trip,
            ),
            daemon=False,
        )
        t.start()

        return jsonify({"ok": True, "job_id": job_id, "total": saved_count})

    except Exception as e:
        print("[api_photos_upload_async] error:", e)
        return jsonify({"ok": False, "message": "server_error"}), 500


UPLOAD_TMP_DIR = "_upload_tmp"
TMP_EXPIRE_SECONDS = 30 * 60  # 🔥 30분 = 1800초
CLEANUP_INTERVAL = 60  # 🔁 1분마다 정리


def cleanup_upload_tmp():
    while True:
        try:
            now = datetime.now()
            expire_time = now - timedelta(seconds=TMP_EXPIRE_SECONDS)

            if not os.path.exists(UPLOAD_TMP_DIR):
                time.sleep(CLEANUP_INTERVAL)
                continue

            for filename in os.listdir(UPLOAD_TMP_DIR):
                file_path = os.path.join(UPLOAD_TMP_DIR, filename)

                if not os.path.isfile(file_path):
                    continue

                mtime = datetime.fromtimestamp(os.path.getmtime(file_path))

                if mtime < expire_time:
                    os.remove(file_path)
                    print(f"[CLEANUP] Deleted tmp file: {filename}")

        except Exception as e:
            print("[CLEANUP ERROR]", e)

        time.sleep(CLEANUP_INTERVAL)


####여기부터 travel for you


@app.route("/travelforyou")
def travelforyou_home():
    return render_template("index01.html")  # 지금 만든 HTML


def get_db_connection_mycute80():
    try:
        conn = mysql.connector.connect(
            host="db.mycute80.gabia.io",
            user="mycute80",
            password=os.getenv("MYCUTE80_DB_PASSWORD", ""),
            database="dbmycute80",
            port=3306,
        )
        return conn
    except Error as e:
        print("DB Connection Error (mycute80):", e)
        return None


# travel for you 정적 저장 경로
TFY_UPLOAD_DIR = os.path.join(app.root_path, "static", "travelforyou", "uploads")
TFY_THUMB_DIR = os.path.join(
    app.root_path, "static", "travelforyou", "thumbs"
)  # (현재 미사용이지만 남겨둠)

os.makedirs(TFY_UPLOAD_DIR, exist_ok=True)
os.makedirs(TFY_THUMB_DIR, exist_ok=True)


def save_thumb(image_bytes: bytes, save_fs_path: str, max_size=600, quality=75):
    # (현재 정책: thumb 저장 안 함 / 필요 시 다시 쓸 수 있어서 남겨둠)
    with Image.open(BytesIO(image_bytes)) as img:
        img = ImageOps.exif_transpose(img)  # 회전 보정
        img = img.convert("RGB")
        img.thumbnail((max_size, max_size))
        img.save(save_fs_path, format="JPEG", quality=quality, optimize=True)


def save_optimized_image(
    src_bytes: bytes, out_path: str, max_size: int = 1280, quality: int = 60
) -> int:
    """
    업로드 이미지를 모바일 보기 충분한 수준으로 최적화 저장.
    - 긴 변 max_size로 축소
    - JPEG로 저장(메타 제거)
    - quality로 용량 절감
    반환: 저장된 파일 바이트 수
    """
    img = Image.open(BytesIO(src_bytes))

    # EXIF 회전 보정(아이폰 사진 필수)
    img = ImageOps.exif_transpose(img)

    # JPEG 저장을 위해 RGB로 통일
    if img.mode != "RGB":
        img = img.convert("RGB")

    w, h = img.size
    long_edge = max(w, h)
    if long_edge > max_size:
        scale = max_size / float(long_edge)
        img = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS)

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    img.save(
        out_path, format="JPEG", quality=int(quality), optimize=True, progressive=True
    )

    return os.path.getsize(out_path)


# ===== EXIF/GPS 파서 =====
_EXIF_TAGS = {v: k for k, v in ExifTags.TAGS.items()}
_GPS_TAGS = ExifTags.GPSTAGS


def _parse_exif_datetime(s: str):
    """
    EXIF: "YYYY:MM:DD HH:MM:SS" 형태를 datetime으로 변환
    """
    if not s:
        return None
    try:
        return datetime.strptime(str(s), "%Y:%m:%d %H:%M:%S")
    except Exception:
        return None


def _rational_to_float(x):
    try:
        if hasattr(x, "numerator") and hasattr(x, "denominator"):
            return float(x.numerator) / float(x.denominator)
        if isinstance(x, tuple) and len(x) == 2:
            return float(x[0]) / float(x[1])
        return float(x)
    except Exception:
        return None


def _gps_to_deg(value):
    """
    GPS 좌표 (deg, min, sec) -> decimal degrees
    """
    if not value or len(value) < 3:
        return None
    d = _rational_to_float(value[0])
    m = _rational_to_float(value[1])
    s = _rational_to_float(value[2])
    if d is None or m is None or s is None:
        return None
    return d + (m / 60.0) + (s / 3600.0)


def extract_photo_meta(image_bytes: bytes):
    """
    return: (captured_at, lat, lon, has_gps, has_exif)
    """
    captured_at = None
    lat = None
    lon = None
    has_exif = False
    has_gps = False

    try:
        with Image.open(BytesIO(image_bytes)) as img:
            exif = None
            try:
                exif = img.getexif()
            except Exception:
                exif = None

            if not exif:
                return (None, None, None, 0, 0)

            has_exif = True

            # 1) 촬영 시각: DateTimeOriginal 우선, 없으면 Digitized/DateTime 등
            dt_original_tag = _EXIF_TAGS.get("DateTimeOriginal")
            dt_digitized_tag = _EXIF_TAGS.get("DateTimeDigitized")
            dt_tag = _EXIF_TAGS.get("DateTime")

            dt_raw = None
            for tag in (dt_original_tag, dt_digitized_tag, dt_tag):
                if tag and tag in exif:
                    dt_raw = exif.get(tag)
                    if dt_raw:
                        break

            captured_at = _parse_exif_datetime(dt_raw)

            # 2) GPS
            gps_tag = _EXIF_TAGS.get("GPSInfo")
            gps_info = exif.get(gps_tag) if gps_tag else None

            if gps_info:
                gps = {}
                try:
                    for k, v in gps_info.items():
                        name = _GPS_TAGS.get(k, k)
                        gps[name] = v
                except Exception:
                    gps = {}

                lat_val = _gps_to_deg(gps.get("GPSLatitude"))
                lon_val = _gps_to_deg(gps.get("GPSLongitude"))

                lat_ref = gps.get("GPSLatitudeRef")
                lon_ref = gps.get("GPSLongitudeRef")

                if lat_val is not None and lat_ref in ("S", b"S"):
                    lat_val = -lat_val
                if lon_val is not None and lon_ref in ("W", b"W"):
                    lon_val = -lon_val

                if lat_val is not None and lon_val is not None:
                    lat = lat_val
                    lon = lon_val
                    has_gps = True

    except Exception as e:
        print("[extract_photo_meta] error:", e)

    return (captured_at, lat, lon, 1 if has_gps else 0, 1 if has_exif else 0)


def reverse_geocode_city_country(lat: float, lon: float):
    """
    Google Geocoding API로 (city, country) 추출
    - city: locality > admin_level_1 > admin_level_2 순으로 fallback
    """
    try:
        if lat is None or lon is None:
            return None, None

        params = {
            "latlng": f"{lat},{lon}",
            "key": GOOGLE_GEOCODING_API_KEY,
            "language": "ko",
        }
        resp = requests.get(
            "https://maps.googleapis.com/maps/api/geocode/json",
            params=params,
            timeout=5,
        )
        data = resp.json()

        status = data.get("status")
        if status != "OK" or not data.get("results"):
            return None, None

        components = data["results"][0].get("address_components", [])

        city = None
        country = None

        for comp in components:
            types = comp.get("types", [])
            if "country" in types:
                country = comp.get("long_name") or comp.get("short_name")
                break

        for comp in components:
            types = comp.get("types", [])
            if "locality" in types:
                city = comp.get("long_name") or comp.get("short_name")
                break

        if city is None:
            for comp in components:
                types = comp.get("types", [])
                if "administrative_area_level_1" in types:
                    city = comp.get("long_name") or comp.get("short_name")
                    break

        if city is None:
            for comp in components:
                types = comp.get("types", [])
                if "administrative_area_level_2" in types:
                    city = comp.get("long_name") or comp.get("short_name")
                    break

        if city:
            if city.endswith("광역시") or city.endswith("특별시"):
                city = city.replace("광역시", "").replace("특별시", "").strip()

        return city, country

    except Exception as e:
        print("[reverse_geocode_city_country] error:", e)
        return None, None


def _image_path_to_data_url_jpeg(image_fs_path: str) -> str:
    """
    파일 경로의 이미지를 data_url(base64)로 변환 (OpenAI Vision 입력용)
    """
    with open(image_fs_path, "rb") as f:
        b = f.read()
    b64 = base64.b64encode(b).decode("utf-8")
    return f"data:image/jpeg;base64,{b64}"


def _run_ai_tag_background(items: list):
    """
    items: [(photo_id:int, optimized_fs_path:str), .]
    - GPT로 사진 5분류 후 trip_photo.ai_category에 저장
    - 문서(영수증/티켓/가이드/메뉴)면 trip_photo.ai_tags에 {"type": "..."} 저장
      (단, ai_tags가 이미 있으면 덮어쓰지 않음)
    """
    try:
        conn = get_db_connection_mycute80()
        if not conn:
            print("[TFY][AI_CAT] db_connect_failed")
            return

        cur = conn.cursor()

        for photo_id, optimized_fs_path in items:
            try:
                data_url = _image_path_to_data_url_jpeg(optimized_fs_path)

                # 1) 기본 하이라이트 카테고리(people/scene/food/move/moment)
                cat = classify_photo_category_by_gpt(data_url)

                # 2) 문서 4분류(receipt/ticket/guide/menu/other)
                doc = classify_travel_doc_by_gpt(data_url)  # {"type":..., "confidence":..., "reason":...}
                doc_type = (doc.get("type") or "other").strip()

                doc_ai_tags_json = None
                if doc_type in ("receipt", "ticket", "guide", "menu"):
                    doc_ai_tags_json = json.dumps({"type": doc_type}, ensure_ascii=False)
                    # ✅ 문서면 ai_category는 moment로 고정
                    cat = "moment"

                # ✅ ai_tags는 NULL일 때만 채움(기존 값 있으면 유지)
                cur.execute(
                    """
                    UPDATE trip_photo
                    SET
                      ai_category=%s,
                      ai_tags = CASE
                        WHEN ai_tags IS NULL AND %s IS NOT NULL THEN %s
                        ELSE ai_tags
                      END
                    WHERE photo_id=%s
                    """,
                    (cat, doc_ai_tags_json, doc_ai_tags_json, int(photo_id)),
                )

                conn.commit()
                print(f"[TFY][AI_CAT] photo_id={photo_id} -> {cat} / doc={doc_type}")

            except Exception as e:
                print(f"[TFY][AI_CAT] item_failed photo_id={photo_id} err:", e)
                try:
                    conn.rollback()
                except:
                    pass

        cur.close()
        conn.close()

    except Exception as e:
        print("[TFY][AI_CAT] fatal:", e)



def build_trip_title_from_meta(meta_list, main_city):
    dates = []

    for m in meta_list:
        dt = m.get("captured_at")
        if not dt:
            continue
        try:
            dates.append(datetime.fromisoformat(str(dt).replace("Z", "+00:00")))
        except:
            continue

    if not dates:
        return f"{main_city}여행" if main_city else None

    dates.sort()
    s = dates[0]
    e = dates[-1]

    city_part = f" {main_city}여행" if main_city else " 여행"

    if s.year == e.year and s.month == e.month:
        return f"{s.year}년 {s.month:02d}월{city_part}"

    if s.year == e.year:
        return f"{s.year}년 {s.month:02d}월~{e.month:02d}월{city_part}"

    return f"{s.year}년 {s.month:02d}월~{e.year}년 {e.month:02d}월{city_part}"


# ===== 핵심: trip 자동 생성 + 업로드까지 한 번에 =====
@app.route("/api/mytravel/photo/insert", methods=["POST"])
def api_mytravel_photo_insert():
    """
    - 최적화본(긴변 1280, quality 60)만 저장
    - meta_json 우선 → 서버 EXIF fallback
    - cover_order로 cover_photo_id 지정
    - cover 위경도로 main_city/main_country 저장
    - ai_tag_json(list/dict)을 받으면 즉시 저장 가능
    - ✅ do_ai_tag=1이면 서버가 백그라운드로 GPT 분류해서 ai_tags를 채움(프론트 receipt/check 호출 제거 가능)
    """
    trip_id = (request.form.get("trip_id") or "").strip()
    title = (request.form.get("title") or "").strip()

    files = request.files.getlist("photos")
    if not files:
        return jsonify({"ok": False, "message": "no_files"}), 400

    # ✅ (추가) 백그라운드 분류 실행 여부 (프론트에서 formData.append("do_ai_tag","1") 보내면 켜짐)
    do_ai_tag = (request.form.get("do_ai_tag") or "0").strip() == "1"

    # ✅ 대표사진 순서(1부터)
    cover_order_raw = (request.form.get("cover_order") or "1").strip()
    try:
        cover_order = int(cover_order_raw)
    except:
        cover_order = 1
    if cover_order < 1:
        cover_order = 1

    # ✅ 프론트에서 같이 보낸 메타(JSON) 파싱
    meta_list = []
    meta_raw = (request.form.get("meta_json") or "").strip()
    if meta_raw:
        try:
            meta_list = json.loads(meta_raw)
            if not isinstance(meta_list, list):
                meta_list = []
        except Exception as e:
            print("[TFY] meta_json parse error:", e)
            meta_list = []

    # ✅ ai_tag_json 파싱 (filename -> tag) 또는 (업로드 순서 기반 list)
    ai_tag_map = {}
    ai_tag_list = []

    ai_tag_raw = (request.form.get("ai_tag_json") or "").strip()
    if ai_tag_raw:
        try:
            obj = json.loads(ai_tag_raw)
            if isinstance(obj, list):
                ai_tag_list = obj
            elif isinstance(obj, dict):
                ai_tag_map = obj
            else:
                ai_tag_map = {}
                ai_tag_list = []
        except Exception as e:
            print("[TFY] ai_tag_json parse error:", e)
            ai_tag_map = {}
            ai_tag_list = []

    conn = get_db_connection_mycute80()
    if not conn:
        return jsonify({"ok": False, "message": "db_connect_failed"}), 500

    try:
        cur = conn.cursor()

        # 1) trip 확보 (없으면 생성)
        cover_photo_id = None

        if not trip_id:
            if not title:
                title = datetime.now().strftime("MyTravel %Y-%m-%d %H:%M")
            cur.execute("INSERT INTO trip (title) VALUES (%s)", (title,))
            trip_id = str(cur.lastrowid)
        else:
            cur.execute(
                "SELECT trip_id, cover_photo_id FROM trip WHERE trip_id=%s",
                (int(trip_id),),
            )
            trip_row = cur.fetchone()
            if not trip_row:
                return jsonify({"ok": False, "message": "trip_not_found"}), 400
            cover_photo_id = trip_row[1]

        # 2) trip_id별 폴더 (uploads만 사용: 최적화본 저장 위치)
        upload_dir = os.path.join(TFY_UPLOAD_DIR, str(trip_id))
        os.makedirs(upload_dir, exist_ok=True)

        saved = 0
        min_dt = None
        max_dt = None

        inserted_photo_ids = []
        inserted_photo_lats = []
        inserted_photo_lons = []

        # ✅ (추가) 백그라운드 작업 리스트
        ai_tag_job_items = []  # [(photo_id, optimized_fs_path), ...]

        # ✅ ai_tags 포함 INSERT (ai_tags는 JSON 컬럼)
        sql = """
            INSERT INTO trip_photo
              (trip_id, file_name, origin_path, thumb_path,
               captured_at, lat, lon, has_gps, has_exif, ai_tags, ai_category, created_at)
            VALUES
              (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
        """

        inserted_photo_fs_paths = []

        for i, f in enumerate(files):
            original_name = f.filename or "photo.jpg"
            b = f.read()
            if not b:
                continue

            # ✅ 최적화본 저장
            optimized_filename = f"{uuid.uuid4().hex}.jpg"
            optimized_fs_path = os.path.join(upload_dir, optimized_filename)
            saved_bytes = save_optimized_image(
                b, optimized_fs_path, max_size=1280, quality=60
            )

            optimized_path = (
                f"/static/travelforyou/uploads/{trip_id}/{optimized_filename}"
            )
            origin_path = optimized_path
            thumb_path = optimized_path  # 컬럼 호환 유지
            inserted_photo_fs_paths.append(optimized_fs_path)

            # ✅ 메타 결정
            captured_at = None
            lat = None
            lon = None
            has_gps = 0
            has_exif = 0

            if i < len(meta_list) and isinstance(meta_list[i], dict):
                m = meta_list[i]
                try:

                    def _to_float(v):
                        if v is None:
                            return None
                        if isinstance(v, (int, float)):
                            return float(v)
                        s = str(v).strip()
                        if s == "" or s.lower() in ("null", "none", "nan", "undefined"):
                            return None
                        try:
                            return float(s)
                        except:
                            return None

                    lat = _to_float(m.get("lat"))
                    lon = _to_float(m.get("lon"))

                    # has_gps는 lat/lon이 실제로 있으면 자동으로 1로 보정
                    has_gps = (
                        1
                        if (lat is not None and lon is not None)
                        else int(m.get("has_gps", 0) or 0)
                    )
                    has_exif = int(m.get("has_exif", 0) or 0)

                    cap = m.get("captured_at")
                    if cap:
                        try:
                            captured_at = datetime.fromisoformat(
                                str(cap).replace("Z", "+00:00")
                            )
                            if captured_at.tzinfo is not None:
                                captured_at = captured_at.astimezone(tz=None).replace(
                                    tzinfo=None
                                )
                        except Exception:
                            captured_at = None
                except Exception as e:
                    print("[TFY] meta_json item parse error:", e)

            if captured_at is None and lat is None and lon is None:
                cap2, lat2, lon2, gps2, exif2 = extract_photo_meta(b)
                captured_at = cap2
                lat = lat2
                lon = lon2
                has_gps = int(gps2)
                has_exif = int(exif2)

            # ✅ ai_tags 결정(프론트에서 준 값이 있으면 즉시 저장)
            ai_tags = None

            # 1) 순서(i) 기반
            if ai_tag_list and i < len(ai_tag_list):
                v = ai_tag_list[i]
                v = str(v).strip() if v is not None else ""
                if v and v != "other":
                    ai_tags = v

            # 2) filename 기반 fallback
            if ai_tags is None and ai_tag_map:
                v = ai_tag_map.get(original_name)
                v = str(v).strip() if v is not None else ""
                if v and v != "other":
                    ai_tags = v

            # ✅ JSON 컬럼이므로 반드시 JSON 문자열로 저장
            ai_tags_json = None
            if ai_tags is not None:
                ai_tags_json = json.dumps({"type": ai_tags}, ensure_ascii=False)

            print(
                f"[TFY] meta file={original_name} i={i} captured_at={captured_at} lat={lat} lon={lon} has_gps={has_gps} has_exif={has_exif} ai_tags={ai_tags}"
            )
            print(f"[TFY] optimized saved: {optimized_fs_path} ({saved_bytes} bytes)")

            ai_category = None

            cur.execute(
                sql,
                (
                    int(trip_id),
                    original_name,
                    origin_path,
                    thumb_path,
                    captured_at,
                    lat,
                    lon,
                    int(has_gps),
                    int(has_exif),
                    ai_tags_json,
                    ai_category,
                ),
            )

            photo_id = cur.lastrowid

            # ✅ (추가) 프론트 ai_tag가 없거나, 아예 프론트에서 안 보내는 구조면 백그라운드로 태깅
            if do_ai_tag:
                ai_tag_job_items.append((photo_id, optimized_fs_path))

            inserted_photo_ids.append(photo_id)
            inserted_photo_lats.append(lat)
            inserted_photo_lons.append(lon)
            saved += 1

            if captured_at:
                if (min_dt is None) or (captured_at < min_dt):
                    min_dt = captured_at
                if (max_dt is None) or (captured_at > max_dt):
                    max_dt = captured_at

        # 3) trip 업데이트
        if saved > 0:
            picked_cover_lat = None
            picked_cover_lon = None

            if cover_photo_id is None and inserted_photo_ids:
                pos = cover_order - 1
                if pos < 0 or pos >= len(inserted_photo_ids):
                    pos = 0

                picked_cover_photo_id = inserted_photo_ids[pos]
                picked_cover_lat = (
                    inserted_photo_lats[pos] if pos < len(inserted_photo_lats) else None
                )
                picked_cover_lon = (
                    inserted_photo_lons[pos] if pos < len(inserted_photo_lons) else None
                )

                cur.execute(
                    "UPDATE trip SET cover_photo_id=%s WHERE trip_id=%s",
                    (int(picked_cover_photo_id), int(trip_id)),
                )

            if picked_cover_lat is not None and picked_cover_lon is not None:
                city, country = reverse_geocode_city_country(
                    float(picked_cover_lat), float(picked_cover_lon)
                )
                if city or country:
                    cur.execute(
                        """
                        UPDATE trip
                        SET main_city = COALESCE(NULLIF(main_city,''), %s),
                            main_country = COALESCE(NULLIF(main_country,''), %s)
                        WHERE trip_id=%s
                        """,
                        (city, country, int(trip_id)),
                    )
                    print(f"[TFY] main_city/main_country set: {city} / {country}")

            cur.execute(
                "UPDATE trip SET photo_count = photo_count + %s WHERE trip_id=%s",
                (int(saved), int(trip_id)),
            )

            if min_dt and max_dt:
                cur.execute(
                    "SELECT start_at, end_at FROM trip WHERE trip_id=%s",
                    (int(trip_id),),
                )
                row = cur.fetchone()
                old_start = row[0] if row else None
                old_end = row[1] if row else None

                new_start = min_dt if old_start is None else min(old_start, min_dt)
                new_end = max_dt if old_end is None else max(old_end, max_dt)
                days = (new_end.date() - new_start.date()).days + 1

                cur.execute(
                    """
                    UPDATE trip
                    SET start_at=%s,
                        end_at=%s,
                        days=%s
                    WHERE trip_id=%s
                """,
                    (new_start, new_end, int(days), int(trip_id)),
                )

                # ===============================
                # ✅ title 자동 생성 (cover 기준 + title_mode 반영)
                # ===============================
                try:
                    title_mode = (request.form.get("title_mode") or "typed").strip().lower()

                    # 현재 main_city 조회(cover rgeo로 채워졌을 수 있음)
                    cur.execute(
                        "SELECT main_city, title FROM trip WHERE trip_id=%s",
                        (int(trip_id),),
                    )
                    row = cur.fetchone()
                    main_city = (row[0] or "").strip() if row and row[0] else None
                    current_title = (row[1] or "").strip() if row and row[1] else ""

                    if title_mode == "typed":
                        # 사용자가 제목 직접 입력한 경우만 반영
                        if title:
                            cur.execute(
                                "UPDATE trip SET title=%s WHERE trip_id=%s",
                                (title, int(trip_id)),
                            )
                    else:
                        # auto면 cover 메타(1개)로 제목 생성
                        cover_idx = max(0, int(cover_order) - 1)
                        meta_for_title = []

                        if isinstance(meta_list, list) and 0 <= cover_idx < len(meta_list) and isinstance(meta_list[cover_idx], dict):
                            meta_for_title = [meta_list[cover_idx]]
                        else:
                            meta_for_title = meta_list if isinstance(meta_list, list) else []

                        auto_title = build_trip_title_from_meta(meta_for_title, main_city)

                        if auto_title:
                            cur.execute(
                                "UPDATE trip SET title=%s WHERE trip_id=%s",
                                (auto_title, int(trip_id)),
                            )
                            print(f"[TFY] auto title set(by cover): {auto_title}")

                except Exception as e:
                    print("[TFY] auto title(by cover) failed:", e)


        # ===============================
        # ✅ summary(1줄 요약) 자동 생성 - 백그라운드
        # ===============================
        try:
            # cover 사진 fs_path 찾기 (선택된 cover_order 기반)
            cover_fs_path = None
            if inserted_photo_fs_paths:
                pos = cover_order - 1
                if pos < 0 or pos >= len(inserted_photo_fs_paths):
                    pos = 0
                cover_fs_path = inserted_photo_fs_paths[pos]

            # 최신 trip 정보 조회 (title/main_city/main_country/start_at/end_at)
            cur.execute(
                "SELECT title, main_city, main_country, start_at, end_at FROM trip WHERE trip_id=%s",
                (int(trip_id),),
            )
            r = cur.fetchone()
            t_title = (r[0] or "").strip() if r else ""
            t_city = (r[1] or "").strip() if r and r[1] else None
            t_country = (r[2] or "").strip() if r and r[2] else None
            t_start = r[3] if r else None
            t_end = r[4] if r else None

            # 백그라운드 요약 생성
            def _bg_summary_job(
                _trip_id: int,
                _title: str,
                _start,
                _end,
                _city,
                _country,
                _cover_path: Optional[str],
            ):
                try:
                    data_url = None
                    if _cover_path:
                        try:
                            data_url = _image_path_to_data_url_jpeg(_cover_path)
                        except Exception as e:
                            print("[TFY][SUMMARY] cover_to_data_url failed:", e)

                    summary = generate_trip_summary_by_gpt(
                        title=_title or f"Trip #{_trip_id}",
                        start_at=_start,
                        end_at=_end,
                        main_city=_city,
                        main_country=_country,
                        cover_image_data_url=data_url,
                    )

                    conn3 = get_db_connection_mycute80()
                    if not conn3:
                        print("[TFY][SUMMARY] db_connect_failed")
                        return
                    cur3 = conn3.cursor()
                    cur3.execute(
                        "UPDATE trip SET summary=%s WHERE trip_id=%s",
                        (summary, int(_trip_id)),
                    )
                    conn3.commit()
                    cur3.close()
                    conn3.close()
                    print(f"[TFY][SUMMARY] trip_id={_trip_id} summary_saved:", summary)

                except Exception as e:
                    print("[TFY][SUMMARY] fatal:", e)

            threading.Thread(
                target=_bg_summary_job,
                args=(
                    int(trip_id),
                    t_title,
                    t_start,
                    t_end,
                    t_city,
                    t_country,
                    cover_fs_path,
                ),
                daemon=True,
            ).start()

        except Exception as e:
            print("[TFY] summary auto failed:", e)

        conn.commit()

        # ✅ (추가) 업로드 응답은 즉시 완료, ai_tags는 백그라운드로 채우기
        if do_ai_tag and ai_tag_job_items:
            threading.Thread(
                target=_run_ai_tag_background, args=(ai_tag_job_items,), daemon=False
            ).start()

        cur.close()
        conn.close()

        return jsonify(
            {
                "ok": True,
                "trip_id": int(trip_id),
                "saved": int(saved),
                "cover_order": int(cover_order),
                "start_at": min_dt.isoformat() if min_dt else None,
                "end_at": max_dt.isoformat() if max_dt else None,
                "ai_tag_background": (
                    True if (do_ai_tag and ai_tag_job_items) else False
                ),
            }
        )

    except Exception as e:
        print("[api_mytravel_photo_insert] error:", e)
        try:
            conn.rollback()
        except:
            pass
        try:
            conn.close()
        except:
            pass
        return jsonify({"ok": False, "message": "server_error"}), 500


# =========================
# TFY Travel Report (A안)
# =========================


def _tfy_group_photos_by_date(photo_rows):
    """
    photo_rows: list of dict {photo_id, origin_path, captured_at, ai_tags}
    return: [{date: "YYYY-MM-DD" or "Unknown", photos:[...]}]
    """
    groups = {}
    for p in photo_rows:
        cap = p.get("captured_at")
        if cap:
            try:
                key = cap.date().isoformat()
            except:
                key = "Unknown"
        else:
            key = "Unknown"

        if key not in groups:
            groups[key] = []
        groups[key].append(p)

    # 날짜 정렬: Unknown은 마지막
    keys = sorted([k for k in groups.keys() if k != "Unknown"])
    if "Unknown" in groups:
        keys.append("Unknown")

    out = []
    for k in keys:
        out.append({"date": k, "photos": groups[k]})
    return out


def _tfy_extract_doc_stats(photo_rows):
    """
    ai_tags 컬럼(JSON)에 {"type": "."} 형태가 저장되는 전제.
    receipt / ticket / guide / menu 카운트
    """
    stats = {
        "receipt": 0,
        "ticket": 0,
        "guide": 0,
        "menu": 0,
    }

    for p in photo_rows:
        tags = p.get("ai_tags")
        if not tags:
            continue

        try:
            # tags가 dict이거나 json-string일 수 있어서 둘 다 처리
            if isinstance(tags, str):
                tags = json.loads(tags)
        except:
            continue

        t = None
        if isinstance(tags, dict):
            t = tags.get("type")

        if t in stats:
            stats[t] += 1

    return stats




# =========================
# GPT 문서 판별 (영수증/기차표/항공권/보딩패스/기타)
# =========================


client = OpenAI(
    api_key=os.getenv("OPENAI_API_KEY", "")
)


_DOC_CLASSIFIER_PROMPT = """
You are analyzing a photo taken during travel.

Determine whether this image belongs to one of the following document types:

- receipt:
  Payment receipts, purchase receipts, card slips, cash receipts, tax refund receipts,
  documents showing total amounts, itemized prices, payment confirmations.

- ticket:
  Boarding passes, flight tickets, train tickets, bus tickets,
  concert / exhibition / attraction admission tickets,
  reservation confirmations or QR codes used for boarding, entry, or transportation.

- guide:
  Travel guide materials such as maps, brochures,
  information boards, instruction signs, notice boards,
  operating hours, rules, warnings, or directional guidance at destinations.

- menu:
  Restaurant or cafe menus, price lists,
  service menus (massage, rental, activities, etc.)
  where items and prices are listed.

- other:
  If the image does not clearly belong to any of the above categories.

Respond ONLY in the following JSON format:

{
  "type": "receipt | ticket | guide | menu | other",
  "confidence": 0.0,
  "reason": "One short sentence explaining the decision"
}
""".strip()



def _safe_parse_classifier_json(text: str) -> dict:
    text = (text or "").strip()
    try:
        return json.loads(text)
    except Exception:
        try:
            s = text.find("{")
            e = text.rfind("}")
            if s != -1 and e != -1 and e > s:
                return json.loads(text[s : e + 1])
        except Exception:
            pass
    return {}


def classify_travel_doc_by_gpt(image_data_url: str) -> dict:
    resp = _openai_call_with_retry(lambda: client.responses.create(
        model="gpt-4.1-mini",
        input=[
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": _DOC_CLASSIFIER_PROMPT},
                    {"type": "input_image", "image_url": image_data_url},
                ],
            }
        ],
    ))


    raw = (resp.output_text or "").strip()
    print("[TFY][DOC] raw:", raw)  # 🔥 추가
    obj = _safe_parse_classifier_json(raw)

    doc_type = str(obj.get("type") or "other").strip()
    conf = obj.get("confidence", 0.0)
    reason = str(obj.get("reason") or "").strip()

    allowed = {"receipt", "ticket", "guide", "menu", "other"}
    if doc_type not in allowed:
        doc_type = "other"

    try:
        conf = float(conf)
    except Exception:
        conf = 0.0
    conf = max(0.0, min(1.0, conf))

    return {"type": doc_type, "confidence": conf, "reason": reason}


@app.route("/api/mytravel/receipt/check", methods=["POST"])
def api_mytravel_receipt_check():
    try:
        payload = request.get_json(silent=True) or {}
        images = payload.get("images") or []
        if not isinstance(images, list) or len(images) == 0:
            return jsonify({"ok": False, "message": "no_images"}), 400

        results = []
        by_type = {
            "receipt": [],
            "train_ticket": [],
            "flight_ticket": [],
            "boarding_pass": [],
            "other": [],
        }

        for item in images:
            filename = (item.get("filename") or "").strip()
            data_url = item.get("data_url") or ""
            if not data_url:
                continue

            r = classify_travel_doc_by_gpt(data_url)
            doc_type = r["type"]

            row = {
                "filename": filename,
                "type": doc_type,
                "confidence": r["confidence"],
                "reason": r["reason"],
            }
            results.append(row)

            if filename:
                by_type.setdefault(doc_type, []).append(filename)

        return jsonify({"ok": True, "results": results, "by_type": by_type})

    except Exception as e:
        print("[api_mytravel_receipt_check] error:", e)
        return jsonify({"ok": False, "message": "server_error"}), 500


# ✅ TFY: 앨범(Trip) 목록 조회 API
@app.route("/api/tfy/trips", methods=["GET"])
def api_tfy_trips():
    conn = get_db_connection_mycute80()
    if not conn:
        return jsonify({"ok": False, "message": "db_connect_failed"}), 500

    try:
        cur = conn.cursor(dictionary=True)

        # trip 목록 + 대표(cover) 이미지 URL + 사진 개수
        cur.execute(
            """
            SELECT
                t.trip_id,
                t.title,
                t.cover_photo_id,
                t.main_city,
                t.main_country,
                (
                    SELECT tp.origin_path
                    FROM trip_photo tp
                    WHERE tp.photo_id = t.cover_photo_id
                    LIMIT 1
                ) AS cover_url,
                (
                    SELECT COUNT(*)
                    FROM trip_photo tp2
                    WHERE tp2.trip_id = t.trip_id
                ) AS photo_count
            FROM trip t
            ORDER BY t.trip_id DESC
        """
        )

        rows = cur.fetchall() or []
        return jsonify({"ok": True, "trips": rows})

    except Exception as e:
        print("[api_tfy_trips] error:", e)
        return jsonify({"ok": False, "message": "server_error"}), 500
    finally:
        try:
            cur.close()
        except:
            pass
        try:
            conn.close()
        except:
            pass


from urllib.parse import quote
from datetime import datetime
import json


@app.route("/travelforyou/report/<int:trip_id>", endpoint="travelforyou_report_page")
def travelforyou_report_page(trip_id: int):
    conn = get_db_connection_mycute80()
    if not conn:
        return "db_connect_failed", 500

    try:
        cur = conn.cursor(dictionary=True)

        # -------------------------------
        # helpers
        # -------------------------------
        def _fmt_date(dt):
            if not dt:
                return None
            if isinstance(dt, str):
                return dt[:10]
            try:
                return dt.strftime("%Y-%m-%d")
            except:
                return str(dt)[:10]

        def _abs_path(u: str) -> str:
            """상대경로(예: static/...)가 넘어와도 항상 /static/... 형태로 보정"""
            if not u:
                return ""
            u = str(u).strip()
            if u.startswith("http://") or u.startswith("https://"):
                return u
            if u.startswith("/"):
                return u
            return "/" + u.lstrip("./")

        def _css_url_safe(u: str) -> str:
            """
            background-image: url('...')에 안전하게 넣기 위해 인코딩
            - 경로에 공백/한글/특수문자 있으면 CSS에서 깨질 수 있음
            """
            if not u:
                return ""
            u = _abs_path(u)
            return quote(u, safe="/:._-?&=%")

        def _group_by_day(photos):
            """
            timeline = [{date:'YYYY-MM-DD', photos:[{thumb:...}, ...]}, ...]
            """
            groups = []
            m = {}  # date -> idx

            for p in photos:
                cap = p.get("captured_at")
                if not cap:
                    continue

                if isinstance(cap, str):
                    try:
                        cap_dt = datetime.fromisoformat(cap.replace("Z", "+00:00"))
                    except:
                        continue
                else:
                    cap_dt = cap

                day = cap_dt.strftime("%Y-%m-%d")

                thumb = p.get("thumb_path") or p.get("origin_path") or ""
                thumb = _abs_path(thumb)

                if day not in m:
                    m[day] = len(groups)
                    groups.append({"date": day, "photos": []})

                groups[m[day]]["photos"].append({"thumb": thumb})

            groups.sort(key=lambda x: x["date"])
            return groups

        # -------------------------------
        # 1) trip
        # -------------------------------
        cur.execute("SELECT * FROM trip WHERE trip_id=%s", (trip_id,))
        trip = cur.fetchone()
        if not trip:
            return "trip_not_found", 404

        title = (trip.get("title") or "").strip() or f"Trip #{trip_id}"
        main_city = (trip.get("main_city") or "").strip()
        main_country = (trip.get("main_country") or "").strip()

        start_at = trip.get("start_at")
        end_at = trip.get("end_at")
        trip_days = int(trip.get("days") or 0)
        photo_count = int(trip.get("photo_count") or 0)

        # ✅ 요약(한 줄) 추가: 템플릿에서 trip을 직접 참조하지 않게 함
        trip_summary = (trip.get("summary") or "").strip()
        if not trip_summary:
            trip_summary = "사진으로 남긴 여행의 한 장면."

        s = _fmt_date(start_at)
        e = _fmt_date(end_at)
        if s and e:
            date_range_text = f"{s} ~ {e}"
        elif s:
            date_range_text = s
        elif e:
            date_range_text = e
        else:
            date_range_text = "-"

        location_line = " · ".join([x for x in [main_city, main_country] if x])

        # -------------------------------
        # 2) 대표사진 URL (cover)
        # -------------------------------
        cover_photo_url = ""
        cover_photo_id = trip.get("cover_photo_id")

        if cover_photo_id:
            cur.execute(
                "SELECT thumb_path, origin_path FROM trip_photo WHERE photo_id=%s",
                (int(cover_photo_id),),
            )
            r = cur.fetchone()
            if r:
                cover_photo_url = r.get("thumb_path") or r.get("origin_path") or ""

        if not cover_photo_url:
            cur.execute(
                "SELECT thumb_path, origin_path FROM trip_photo WHERE trip_id=%s ORDER BY photo_id ASC LIMIT 1",
                (trip_id,),
            )
            r = cur.fetchone()
            if r:
                cover_photo_url = r.get("thumb_path") or r.get("origin_path") or ""

        cover_photo_url = _css_url_safe(cover_photo_url)

        # -------------------------------
        # 3) 하이라이트(카테고리별) + doc_stats
        # -------------------------------
        doc_stats = {
            "receipt": 0,
            "ticket": 0,
            "guide": 0,
            "menu": 0,
        }


        cur.execute(
            """
            SELECT
              thumb_path,
              origin_path,
              ai_tags,
              ai_category
            FROM trip_photo
            WHERE trip_id=%s
            ORDER BY captured_at DESC, photo_id DESC
            LIMIT 60
            """,
            (trip_id,),
        )

        # ✅ 카테고리별 하이라이트 묶기
        highlight_by_cat = {
            "people": [],
            "scene": [],
            "food": [],
            "move": [],
            "moment": [],
        }

        for row in cur.fetchall() or []:
            u = row.get("thumb_path") or row.get("origin_path") or ""
            u = _abs_path(u)
            if not u:
                continue

            # --- category ---
            cat = (row.get("ai_category") or "moment").strip().lower()
            if cat not in highlight_by_cat:
                cat = "moment"
            highlight_by_cat[cat].append({"thumb": u})

            # --- doc_stats (ai_tags) ---
            tags = row.get("ai_tags")
            if tags:
                try:
                    if isinstance(tags, str):
                        tags = json.loads(tags)
                except:
                    tags = None

                if isinstance(tags, dict):
                    t = tags.get("type")
                    tags = row.get("ai_tags")
                    if tags:
                        try:
                            if isinstance(tags, str):
                                tags = json.loads(tags)
                        except:
                            tags = None

                        if isinstance(tags, dict):
                            t = (tags.get("type") or "").strip().lower()

                            # ✅ 구버전 타입 호환 (train/flight/boarding => ticket)
                            if t in ("train_ticket", "flight_ticket", "boarding_pass"):
                                t = "ticket"
                            # ✅ info 라벨을 guide로 흡수하고 싶으면
                            if t == "info":
                                t = "guide"

                            if t in doc_stats:
                                doc_stats[t] += 1

        # ✅ (옵션) 기존 highlight_photos를 템플릿이 아직 쓰고 있으면 유지용으로 만들어둠 (전체 합본)
        highlight_photos = []
        for k in ("people", "scene", "food", "move", "moment"):
            highlight_photos.extend(highlight_by_cat[k])

        # -------------------------------
        # 4) 타임라인용 사진(그룹)
        # -------------------------------
        cur.execute(
            """
            SELECT captured_at, thumb_path, origin_path
            FROM trip_photo
            WHERE trip_id=%s AND captured_at IS NOT NULL
            ORDER BY captured_at ASC, photo_id ASC
            LIMIT 300
            """,
            (trip_id,),
        )
        timeline = _group_by_day(cur.fetchall() or [])

        # -------------------------------
        # 5) 간단 통계
        # -------------------------------
        cur.execute(
            "SELECT COUNT(*) AS c FROM trip_photo WHERE trip_id=%s AND has_gps=1",
            (trip_id,),
        )
        gps_count = int((cur.fetchone() or {}).get("c") or 0)

        cur.execute(
            "SELECT COUNT(*) AS c FROM trip_photo WHERE trip_id=%s AND captured_at IS NOT NULL",
            (trip_id,),
        )
        time_count = int((cur.fetchone() or {}).get("c") or 0)

        cur.execute(
            "SELECT COUNT(*) AS c FROM trip_photo WHERE trip_id=%s AND ai_tags IS NOT NULL",
            (trip_id,),
        )
        tag_count = int((cur.fetchone() or {}).get("c") or 0)

        highlight_text = "Auto-generated summary based on your photos."

        # -------------------------------
        # 5.5) 지도 중심점(대표사진 GPS 우선, 없으면 첫 GPS)
        # -------------------------------
        map_center_lat = None
        map_center_lon = None

        try:
            # 1) cover_photo_id GPS 우선
            if cover_photo_id:
                cur.execute(
                    """
                    SELECT lat, lon
                    FROM trip_photo
                    WHERE photo_id=%s AND lat IS NOT NULL AND lon IS NOT NULL
                    LIMIT 1
                """,
                    (int(cover_photo_id),),
                )
                rr = cur.fetchone()
                if rr:
                    map_center_lat = rr.get("lat")
                    map_center_lon = rr.get("lon")

            # 2) 없으면 trip 내 첫 GPS
            if map_center_lat is None or map_center_lon is None:
                cur.execute(
                    """
                    SELECT lat, lon
                    FROM trip_photo
                    WHERE trip_id=%s AND lat IS NOT NULL AND lon IS NOT NULL
                    ORDER BY captured_at ASC, photo_id ASC
                    LIMIT 1
                """,
                    (int(trip_id),),
                )
                rr = cur.fetchone()
                if rr:
                    map_center_lat = rr.get("lat")
                    map_center_lon = rr.get("lon")
        except Exception as e:
            print("[TFY] map center build failed:", e)

        # -------------------------------
        # 6) render
        # -------------------------------
        return render_template(
            "report01.html",
            trip_id=trip_id,
            trip_title=title,
            main_city=main_city or "-",
            main_country=main_country or "-",
            location_line=location_line,
            date_range_text=date_range_text,
            trip_days=trip_days,
            photo_count=photo_count,
            cover_photo_url=cover_photo_url,
            highlight_text=highlight_text,
            timeline=timeline,
            highlight_photos=highlight_photos,
            gps_count=gps_count,
            time_count=time_count,
            tag_count=tag_count,
            doc_stats=doc_stats,
            # ✅ 추가
            trip_summary=trip_summary,
            map_center_lat=map_center_lat,
            map_center_lon=map_center_lon,
            highlight_by_cat=highlight_by_cat,
        )

    except Exception as e:
        print("[TFY] /travelforyou/report error:", e)
        return "report_error", 500
    finally:
        try:
            conn.close()
        except:
            pass


# =========================
# TFY: Trip Prepare API
# =========================
@app.route("/api/tfy/trip/prepare", methods=["POST"])
def api_tfy_trip_prepare():
    """
    - 여행정리하기 버튼 클릭 시 호출
    - meta_json 기준으로 제목 생성 + (가능하면) 대표사진 GPS로 city 추출
    - DB 저장 없음 (임시 데이터)
    """
    try:
        payload = request.get_json(silent=True) or {}

        meta_list = payload.get("meta_list") or []
        if not isinstance(meta_list, list):
            meta_list = []

        # ✅ 커버 인덱스(프론트가 보내면 우선 사용)
        cover_index = payload.get("cover_index", 0)
        try:
            cover_index = int(cover_index)
        except:
            cover_index = 0

        def _to_float(v):
            if v is None:
                return None
            if isinstance(v, (int, float)):
                return float(v)
            s = str(v).strip()
            if s == "" or s.lower() in ("null", "none", "nan", "undefined"):
                return None
            try:
                return float(s)
            except:
                return None

        # ✅ 1) cover_index 위치의 lat/lon 우선
        picked_lat = None
        picked_lon = None

        if 0 <= cover_index < len(meta_list) and isinstance(
            meta_list[cover_index], dict
        ):
            m = meta_list[cover_index]
            picked_lat = _to_float(m.get("lat"))
            picked_lon = _to_float(m.get("lon"))

        # ✅ 2) 없으면 meta_list 전체에서 첫 GPS 사진 찾기
        if picked_lat is None or picked_lon is None:
            for m in meta_list:
                if not isinstance(m, dict):
                    continue
                lat = _to_float(m.get("lat"))
                lon = _to_float(m.get("lon"))
                if lat is not None and lon is not None:
                    picked_lat, picked_lon = lat, lon
                    break

        # ✅ 3) 서버에서 city/country 확정(가능할 때만)
        city = None
        country = None
        if picked_lat is not None and picked_lon is not None:
            city, country = reverse_geocode_city_country(
                float(picked_lat), float(picked_lon)
            )

        # ✅ 4) title 생성(도시 있으면 포함)
        title = build_trip_title_from_meta(meta_list, city)

        if not title:
            title = "여행"

        return jsonify(
            {
                "ok": True,
                "suggested_title": title,
                "suggested_city": city,
                "suggested_country": country,
            }
        )

    except Exception as e:
        print("[TFY] trip_prepare error:", e)
        return (
            jsonify(
                {
                    "ok": False,
                    "suggested_title": "여행",
                    "suggested_city": None,
                    "suggested_country": None,
                }
            ),
            500,
        )


_TRIP_SUMMARY_PROMPT = """
너는 여행 기록 앱의 '한줄 요약'을 만드는 작가다.

입력 정보(여행 기간/도시/국가 + 대표사진 1장)를 참고해서,
사람이 누군지는 절대 특정하지 말고(이름/관계 추정 금지),
사진 분위기(날씨/색감/활기/고요함/도시감성/자연감성 등)와 여행의 느낌을 살려
한국어로 '한 줄'만 작성하라.

규칙:
- 한 줄만 (줄바꿈 금지)
- 과장 금지
- 이모지는 0~1개만 허용(없어도 됨)
- 결과는 텍스트만 (JSON 금지)
""".strip()


def generate_trip_summary_by_gpt(
    title: str,
    start_at,
    end_at,
    main_city: Optional[str] = None,
    main_country: Optional[str] = None,
    cover_image_data_url: Optional[str] = None,
) -> str:
    """
    대표사진 1장 + 여행 메타로 1줄 요약 생성
    """

    def _fmt(dt):
        if not dt:
            return ""
        try:
            return dt.strftime("%Y-%m-%d")
        except:
            return str(dt)[:10]

    s = _fmt(start_at)
    e = _fmt(end_at)

    where = " · ".join(
        [x for x in [(main_city or "").strip(), (main_country or "").strip()] if x]
    )
    if not where:
        where = "어딘가"

    meta_line = f"여행 제목: {title}\n기간: {s} ~ {e}\n장소: {where}"

    # ✅ 이미지 없이도 생성은 가능하게
    content = [
        {"type": "input_text", "text": _TRIP_SUMMARY_PROMPT + "\n\n" + meta_line}
    ]
    if cover_image_data_url:
        content.append({"type": "input_image", "image_url": cover_image_data_url})

    resp = _openai_call_with_retry(lambda: client.responses.create(
        model="gpt-4.1-mini",
        input=[{"role": "user", "content": content}],
    ))

    out = (resp.output_text or "").strip()
    out = out.replace("\n", " ").strip()

    # 너무 길면 안전하게 컷(원하면 기준 조정)
    if len(out) > 120:
        out = out[:120].rstrip()

    return out or "사진으로 남긴 여행의 한 장면."


@app.route("/api/tfy/trip/points/<int:trip_id>", methods=["GET"])
def api_tfy_trip_points(trip_id: int):
    """
    trip_photo의 lat/lon + thumb를 모아서 지도 마커용으로 반환
    - null 제거
    - 소수점 5자리로 정리(너무 촘촘한 중복 감소)
    """
    conn = get_db_connection_mycute80()
    if not conn:
        return jsonify({"ok": False, "message": "db_connect_failed"}), 500

    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            """
            SELECT
                photo_id,
                lat,
                lon,
                captured_at,
                thumb_path,
                origin_path
            FROM trip_photo
            WHERE trip_id=%s
              AND lat IS NOT NULL
              AND lon IS NOT NULL
            ORDER BY captured_at ASC, photo_id ASC
            LIMIT 800
        """,
            (trip_id,),
        )

        rows = cur.fetchall() or []

        def _abs_path(u: str) -> str:
            if not u:
                return ""
            u = str(u).strip()
            if u.startswith("http://") or u.startswith("https://"):
                return u
            if u.startswith("/"):
                return u
            return "/" + u.lstrip("./")

        # ✅ 중복 좌표(비슷한 장소) 약간 합치기 (좌표 기준)
        seen = set()
        pts = []
        for r in rows:
            try:
                lat = float(r["lat"])
                lon = float(r["lon"])
            except:
                continue

            key = (round(lat, 5), round(lon, 5))
            if key in seen:
                continue
            seen.add(key)

            thumb = r.get("thumb_path") or r.get("origin_path") or ""
            thumb = _abs_path(thumb)

            pts.append(
                {
                    "photo_id": int(r["photo_id"]),
                    "lat": lat,
                    "lon": lon,
                    "captured_at": (
                        r["captured_at"].isoformat() if r.get("captured_at") else None
                    ),
                    "thumb": thumb,
                }
            )

        return jsonify({"ok": True, "trip_id": int(trip_id), "points": pts})

    except Exception as e:
        print("[api_tfy_trip_points] error:", e)
        return jsonify({"ok": False, "message": "server_error"}), 500
    finally:
        try:
            cur.close()
        except:
            pass
        try:
            conn.close()
        except:
            pass


AI_CATEGORIES = {"people", "scene", "food", "move", "moment"}


def classify_photo_category_by_gpt(data_url: str) -> str:
    """
    data_url: "data:image/jpeg;base64,...."
    return one of: people|scene|food|move|moment
    """
    prompt = (
        "Classify this travel photo into ONE category only.\n"
        "Categories:\n"
        "- people: portraits, selfies, people close-up\n"
        "- scene: landscapes, city views, landmarks (명소/풍경 포함)\n"
        "- food: food, restaurant, cafe, drinks\n"
        "- move: transportation (car, bus, train, plane, airport, road)\n"
        "- moment: small details, objects, signs, tickets, random moments\n"
        "Reply with ONLY ONE word from: people, scene, food, move, moment.\n"
        "No explanation."
    )

    resp = _openai_call_with_retry(lambda: client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {"role": "system", "content": "You are a strict image classifier."},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            },
        ],
        temperature=0,
        max_tokens=5,
    ))


    out = (resp.choices[0].message.content or "").strip().lower()
    return out if out in AI_CATEGORIES else "moment"


@app.route("/api/mytravel/trip/delete", methods=["POST"])
def api_mytravel_trip_delete():
    try:
        data = request.get_json(silent=True) or {}
        trip_id = int(data.get("trip_id", 0))

        if trip_id <= 0:
            return jsonify({"ok": False, "message": "invalid_trip_id"}), 400

        conn = get_db_connection_mycute80()
        if not conn:
            return jsonify({"ok": False, "message": "db_connect_failed"}), 500

        cur = conn.cursor(dictionary=True)

        # 1️⃣ trip 존재 확인
        cur.execute("SELECT trip_id FROM trip WHERE trip_id=%s", (trip_id,))
        row = cur.fetchone()
        if not row:
            return jsonify({"ok": False, "message": "trip_not_found"}), 404

        # 2️⃣ 사진 파일 경로 수집
        cur.execute("SELECT origin_path FROM trip_photo WHERE trip_id=%s", (trip_id,))
        photo_rows = cur.fetchall() or []

        # 3️⃣ DB 삭제 (자식 → 부모)
        cur.execute("DELETE FROM trip_photo WHERE trip_id=%s", (trip_id,))
        cur.execute("DELETE FROM trip WHERE trip_id=%s", (trip_id,))
        conn.commit()

        cur.close()
        conn.close()

        # 4️⃣ 실제 파일 삭제 (실패해도 전체 실패로 보지 않음)
        for r in photo_rows:
            p = (r.get("origin_path") or "").strip()
            if not p:
                continue

            # "/static/travelforyou/uploads/..." → 실제 FS 경로
            fs_path = os.path.join(TFY_UPLOAD_DIR, os.path.basename(p))

            try:
                if os.path.exists(fs_path):
                    os.remove(fs_path)
            except Exception as e:
                print("[TRIP DELETE] file remove failed:", fs_path, e)

        print(f"[TRIP DELETE] trip_id={trip_id} deleted")

        return jsonify({"ok": True, "trip_id": trip_id})

    except Exception as e:
        print("[api_mytravel_trip_delete] fatal:", e)
        try:
            conn.rollback()
        except:
            pass
        return jsonify({"ok": False, "message": "server_error"}), 500


@app.route("/api/tfy/trip/<int:trip_id>", methods=["GET"])
def api_tfy_trip_detail(trip_id):
    conn = get_db_connection_mycute80()
    cur = conn.cursor(dictionary=True)

    cur.execute(
        "SELECT trip_id, title, cover_photo_id FROM trip WHERE trip_id=%s", (trip_id,)
    )
    trip = cur.fetchone()
    if not trip:
        return jsonify({"ok": False, "message": "not_found"}), 404

    cur.execute(
        """
        SELECT photo_id, thumb_path
        FROM trip_photo
        WHERE trip_id=%s
        ORDER BY photo_id ASC
    """,
        (trip_id,),
    )
    photos = cur.fetchall()

    cur.close()
    conn.close()

    return jsonify(
        {
            "ok": True,
            "trip_id": trip["trip_id"],
            "title": trip["title"],
            "cover_photo_id": trip["cover_photo_id"],
            "photos": photos,
        }
    )


@app.route("/api/tfy/photo/delete", methods=["POST"])
def api_tfy_photo_delete():
    try:
        payload = request.get_json(silent=True) or {}
        trip_id = int(payload.get("trip_id") or 0)
        photo_id = int(payload.get("photo_id") or 0)

        if trip_id <= 0 or photo_id <= 0:
            return jsonify({"ok": False, "message": "invalid_params"}), 400

        conn = get_db_connection_mycute80()
        if not conn:
            return jsonify({"ok": False, "message": "db_connect_failed"}), 500

        cur = conn.cursor(dictionary=True)

        # photo 존재 + 소속 확인
        cur.execute(
            "SELECT photo_id, origin_path, thumb_path FROM trip_photo WHERE photo_id=%s AND trip_id=%s",
            (photo_id, trip_id),
        )
        p = cur.fetchone()
        if not p:
            cur.close()
            conn.close()
            return jsonify({"ok": False, "message": "not_found"}), 404

        # 현재 cover 확인
        cur.execute("SELECT cover_photo_id FROM trip WHERE trip_id=%s", (trip_id,))
        t = cur.fetchone() or {}
        cover_id = t.get("cover_photo_id")

        # DB 삭제
        cur.execute("DELETE FROM trip_photo WHERE photo_id=%s AND trip_id=%s", (photo_id, trip_id))

        # cover가 삭제된 경우: 남은 사진 중 최소 photo_id로 교체(없으면 NULL)
        new_cover = cover_id
        if cover_id == photo_id:
            cur.execute(
                "SELECT MIN(photo_id) AS pid FROM trip_photo WHERE trip_id=%s",
                (trip_id,),
            )
            r = cur.fetchone() or {}
            new_cover = r.get("pid")
            cur.execute(
                "UPDATE trip SET cover_photo_id=%s WHERE trip_id=%s",
                (new_cover, trip_id),
            )

        # ✅ (TFY) 대표사진이 삭제되어 new_cover로 바뀐 경우: main_city/main_country + title + summary 갱신
        if cover_id == photo_id and new_cover:
            try:
                # 1) new_cover의 lat/lon으로 main_city/main_country 갱신
                cur.execute("SELECT lat, lon FROM trip_photo WHERE photo_id=%s", (int(new_cover),))
                rr = cur.fetchone() or {}
                _lat = rr.get("lat")
                _lon = rr.get("lon")

                if _lat is not None and _lon is not None:
                    _city, _country = reverse_geocode_city_country(float(_lat), float(_lon))
                    cur.execute(
                        "UPDATE trip SET main_city=%s, main_country=%s WHERE trip_id=%s",
                        (_city, _country, int(trip_id)),
                    )

                # 2) ✅ title 자동 갱신: _auto_title_from_cover_photo는 '튜플 커서'가 필요함
                cur2 = conn.cursor()  # dictionary=False (tuple)
                auto_title = _auto_title_from_cover_photo(cur2, int(trip_id), int(new_cover))
                cur2.close()

                if auto_title:
                    cur.execute(
                        "UPDATE trip SET title=%s WHERE trip_id=%s",
                        (auto_title, int(trip_id)),
                    )

                # 3) ✅ summary 갱신(백그라운드): new_cover의 origin_path로 fs 경로 만들기
                cover_fs = None
                cur.execute("SELECT origin_path FROM trip_photo WHERE photo_id=%s", (int(new_cover),))
                rpath = cur.fetchone() or {}
                cover_fs = _fs_path_from_origin_path(int(trip_id), rpath.get("origin_path"))

                # 최신 trip 메타 조회(요약 생성용)
                cur.execute(
                    "SELECT title, main_city, main_country, start_at, end_at FROM trip WHERE trip_id=%s",
                    (int(trip_id),),
                )
                trow = cur.fetchone() or {}
                t_title = (trow.get("title") or "").strip()
                t_city = (trow.get("main_city") or "").strip() if trow.get("main_city") else None
                t_country = (trow.get("main_country") or "").strip() if trow.get("main_country") else None
                t_start = trow.get("start_at")
                t_end = trow.get("end_at")

                def _bg_summary_job(_trip_id, _title, _start, _end, _city, _country, _cover_path):
                    try:
                        data_url = None
                        if _cover_path:
                            data_url = _image_path_to_data_url_jpeg(_cover_path)

                        summary = generate_trip_summary_by_gpt(
                            title=_title or f"Trip #{_trip_id}",
                            start_at=_start,
                            end_at=_end,
                            main_city=_city,
                            main_country=_country,
                            cover_image_data_url=data_url,
                        )

                        conn3 = get_db_connection_mycute80()
                        if not conn3:
                            return
                        cur3 = conn3.cursor()
                        cur3.execute("UPDATE trip SET summary=%s WHERE trip_id=%s", (summary, int(_trip_id)))
                        conn3.commit()
                        cur3.close()
                        conn3.close()
                    except Exception as e:
                        print("[TFY][PHOTO DELETE] summary regen failed:", e)

                threading.Thread(
                    target=_bg_summary_job,
                    args=(int(trip_id), t_title, t_start, t_end, t_city, t_country, cover_fs),
                    daemon=True,
                ).start()

            except Exception as e:
                print("[TFY][PHOTO DELETE] cover/title/summary refresh failed:", e)



        # photo_count 재계산
        cur.execute("SELECT COUNT(*) AS c FROM trip_photo WHERE trip_id=%s", (trip_id,))
        c = cur.fetchone() or {}
        photo_count = int(c.get("c") or 0)
        cur.execute("UPDATE trip SET photo_count=%s WHERE trip_id=%s", (photo_count, trip_id))

        # start/end/days 재계산
        cur.execute(
            "SELECT MIN(captured_at) AS mn, MAX(captured_at) AS mx FROM trip_photo WHERE trip_id=%s AND captured_at IS NOT NULL",
            (trip_id,),
        )
        mm = cur.fetchone() or {}
        start_at, end_at = mm.get("mn"), mm.get("mx")
        cur.execute(
            "UPDATE trip SET start_at=%s, end_at=%s WHERE trip_id=%s",
            (start_at, end_at, trip_id),
        )
        days = 0
        try:
            if start_at and end_at:
                days = (end_at.date() - start_at.date()).days + 1
        except:
            days = 0
        cur.execute("UPDATE trip SET days=%s WHERE trip_id=%s", (int(days), trip_id))

        conn.commit()
        cur.close()
        conn.close()

        # 실제 파일 삭제(실패해도 전체 실패 X)
        for key in ("origin_path", "thumb_path"):
            urlp = (p.get(key) or "").strip()
            if not urlp:
                continue
            fs_path = os.path.join(TFY_UPLOAD_DIR, os.path.basename(urlp))
            try:
                if os.path.exists(fs_path):
                    os.remove(fs_path)
            except Exception as e:
                print("[TFY][PHOTO DELETE] file remove failed:", fs_path, e)

        return jsonify({"ok": True, "trip_id": trip_id, "photo_id": photo_id, "cover_photo_id": new_cover})

    except Exception as e:
        print("[api_tfy_photo_delete] error:", e)
        try:
            conn.rollback()
        except:
            pass
        return jsonify({"ok": False, "message": "server_error"}), 500



@app.route("/api/tfy/trip/update", methods=["POST"])
def api_tfy_trip_update():
    """
    - JSON 요청: title/cover_photo_id만 업데이트
    - multipart(form-data): 새 사진만 추가 업로드 + (옵션) cover를 새 사진/기존 사진으로 업데이트
      - trip_id (필수)
      - title (옵션)
      - cover_photo_id (기존 사진을 대표로 쓸 때)
      - cover_new_index (새로 업로드한 사진들 중 몇번째를 대표로 쓸지, 0-base; 없으면 -1)
      - photos (새로 추가한 파일들)
      - meta_json (새 파일들에 대한 메타 리스트)
      - do_ai_tag=1 (새 파일들만 GPT 분류)
    """
    try:
        conn = get_db_connection_mycute80()
        if not conn:
            return jsonify({"ok": False, "message": "db_connect_failed"}), 500

        cur = conn.cursor()

        # -------------------------
        # 1) JSON 모드: 제목/대표만 업데이트
        # -------------------------
        if request.is_json:
            data = request.get_json(silent=True) or {}

            trip_id = int(data.get("trip_id") or 0)
            title = (data.get("title") or "").strip()
            title_mode = (data.get("title_mode") or "typed").strip().lower()
            do_ai_tag = str(data.get("do_ai_tag") or "0").strip() in ("1", "true", "True")
            cover_photo_id = data.get("cover_photo_id", None)

            if trip_id <= 0:
                return jsonify({"ok": False, "message": "bad_trip_id"}), 400

            # trip 존재 + 기존 cover 조회
            cur.execute("SELECT trip_id, cover_photo_id FROM trip WHERE trip_id=%s", (trip_id,))
            row = cur.fetchone()
            if not row:
                return jsonify({"ok": False, "message": "trip_not_found"}), 400

            old_cover_id = row[1]

            # 1) cover 업데이트 (숫자만 허용)
            new_cover_id = old_cover_id
            if cover_photo_id not in (None, "", "null"):
                s = str(cover_photo_id).strip()
                if s.isdigit():
                    new_cover_id = int(s)
                    if new_cover_id != old_cover_id:
                        cur.execute(
                            "UPDATE trip SET cover_photo_id=%s WHERE trip_id=%s",
                            (new_cover_id, trip_id),
                        )

            cover_changed = (new_cover_id != old_cover_id)

            # ===============================
            # ✅ JSON 모드에서도: photo_count / start_at / end_at / days 재계산
            # ===============================
            try:
                # photo_count
                cur.execute("SELECT COUNT(*) FROM trip_photo WHERE trip_id=%s", (int(trip_id),))
                _pc = cur.fetchone()
                photo_count = int(_pc[0]) if _pc and _pc[0] is not None else 0
                cur.execute("UPDATE trip SET photo_count=%s WHERE trip_id=%s", (photo_count, int(trip_id)))

                # start_at / end_at
                cur.execute(
                    "SELECT MIN(captured_at), MAX(captured_at) FROM trip_photo WHERE trip_id=%s AND captured_at IS NOT NULL",
                    (int(trip_id),),
                )
                mm = cur.fetchone() or (None, None)
                start_at, end_at = mm[0], mm[1]
                cur.execute(
                    "UPDATE trip SET start_at=%s, end_at=%s WHERE trip_id=%s",
                    (start_at, end_at, int(trip_id)),
                )

                # days
                try:
                    if start_at and end_at:
                        days = (end_at.date() - start_at.date()).days + 1
                    else:
                        days = 0
                    cur.execute("UPDATE trip SET days=%s WHERE trip_id=%s", (int(days), int(trip_id)))
                except Exception as _e2:
                    print("[TFY][UPDATE][JSON] days recompute failed:", _e2)

            except Exception as _e:
                print("[TFY][UPDATE][JSON] stats recompute failed:", _e)

            # ===============================
            # ✅ JSON 모드에서도: 대표사진 GPS 기반 main_city/main_country 갱신
            # ===============================
            try:
                if new_cover_id:
                    cur.execute(
                        "SELECT lat, lon FROM trip_photo WHERE photo_id=%s",
                        (int(new_cover_id),),
                    )
                    r2 = cur.fetchone()
                    if r2 and r2[0] is not None and r2[1] is not None:
                        _city, _country = reverse_geocode_city_country(float(r2[0]), float(r2[1]))
                        if _city or _country:
                            cur.execute(
                                "UPDATE trip SET main_city=%s, main_country=%s WHERE trip_id=%s",
                                (_city, _country, int(trip_id)),
                            )
            except Exception as _e:
                print("[TFY][UPDATE][JSON] reverse_geocode failed:", _e)


            # ✅ cover 사진 GPS 있으면 도시/국가 업데이트 (대표사진 변경 시)
            try:
                if new_cover_id:
                    cur.execute(
                        "SELECT lat, lon FROM trip_photo WHERE photo_id=%s",
                        (int(new_cover_id),),
                    )
                    r2 = cur.fetchone()
                    if r2 and r2[0] is not None and r2[1] is not None:
                        _city, _country = reverse_geocode_city_country(float(r2[0]), float(r2[1]))
                        if _city or _country:
                            cur.execute(
                                "UPDATE trip SET main_city=%s, main_country=%s WHERE trip_id=%s",
                                (_city, _country, int(trip_id)),
                            )
            except Exception as _e:
                print("[TFY][UPDATE][JSON] reverse_geocode failed:", _e)
                
            # 2) title 업데이트 규칙
            # - typed: title이 있으면 그대로 저장
            # - auto: cover가 바뀐 경우(또는 do_ai_tag=1) cover 기반으로 재생성
            if title_mode == "typed":
                if title:
                    cur.execute("UPDATE trip SET title=%s WHERE trip_id=%s", (title, trip_id))
            else:
                if (cover_changed or do_ai_tag) and new_cover_id:
                    auto_title = _auto_title_from_cover_photo(cur, int(trip_id), int(new_cover_id))
                    if auto_title:
                        cur.execute("UPDATE trip SET title=%s WHERE trip_id=%s", (auto_title, trip_id))

            # 3) summary: 대표사진 변경됐으면(또는 do_ai_tag=1이면) 항상 cover 기준 재생성
            if (cover_changed or do_ai_tag) and new_cover_id:
                try:
                    cover_fs = None
                    cur.execute(
                        "SELECT origin_path FROM trip_photo WHERE photo_id=%s",
                        (int(new_cover_id),),
                    )
                    rr = cur.fetchone()
                    cover_fs = _fs_path_from_origin_path(int(trip_id), rr[0] if rr else None)

                    cur.execute(
                        "SELECT title, main_city, main_country, start_at, end_at FROM trip WHERE trip_id=%s",
                        (int(trip_id),),
                    )
                    r = cur.fetchone()
                    t_title = (r[0] or "").strip() if r else ""
                    t_city = (r[1] or "").strip() if r and r[1] else None
                    t_country = (r[2] or "").strip() if r and r[2] else None
                    t_start = r[3] if r else None
                    t_end = r[4] if r else None

                    def _bg_summary_job(_trip_id, _title, _start, _end, _city, _country, _cover_path):
                        try:
                            data_url = None
                            if _cover_path:
                                data_url = _image_path_to_data_url_jpeg(_cover_path)

                            summary = generate_trip_summary_by_gpt(
                                title=_title or f"Trip #{_trip_id}",
                                start_at=_start,
                                end_at=_end,
                                main_city=_city,
                                main_country=_country,
                                cover_image_data_url=data_url,
                            )

                            conn3 = get_db_connection_mycute80()
                            if not conn3:
                                return
                            cur3 = conn3.cursor()
                            cur3.execute(
                                "UPDATE trip SET summary=%s WHERE trip_id=%s",
                                (summary, int(_trip_id)),
                            )
                            conn3.commit()
                            cur3.close()
                            conn3.close()
                        except Exception as e:
                            print("[TFY][SUMMARY][UPDATE] fatal:", e)

                    threading.Thread(
                        target=_bg_summary_job,
                        args=(int(trip_id), t_title, t_start, t_end, t_city, t_country, cover_fs),
                        daemon=True,
                    ).start()

                except Exception as e:
                    print("[TFY][UPDATE] summary regen failed:", e)

            conn.commit()
            cur.close()
            conn.close()
            return jsonify({"ok": True, "trip_id": trip_id, "cover_changed": cover_changed})


        # -------------------------
        # 2) multipart 모드: 새 사진 업로드 + 대표/제목 업데이트
        # -------------------------
        trip_id = int((request.form.get("trip_id") or "0").strip() or 0)
        title = (request.form.get("title") or "").strip()

        cover_photo_id_raw = (request.form.get("cover_photo_id") or "").strip()
        if cover_photo_id_raw.startswith("new_"):
            cover_photo_id_raw = ""
        cover_new_index_raw = (request.form.get("cover_new_index") or "-1").strip()
        do_ai_tag = (request.form.get("do_ai_tag") or "0").strip() == "1"

        try:
            cover_new_index = int(cover_new_index_raw)
        except:
            cover_new_index = -1

        if trip_id <= 0:
            return jsonify({"ok": False, "message": "bad_trip_id"}), 400

        cur.execute(
            "SELECT trip_id, cover_photo_id FROM trip WHERE trip_id=%s", (trip_id,)
        )
        row = cur.fetchone()
        if not row:
            return jsonify({"ok": False, "message": "trip_not_found"}), 400

        existing_cover = row[1]

        # title 업데이트
        if title:
            cur.execute("UPDATE trip SET title=%s WHERE trip_id=%s", (title, trip_id))

        files = request.files.getlist("photos") or []

        # meta_json 파싱(새 파일들만)
        meta_list = []
        meta_raw = (request.form.get("meta_json") or "").strip()
        if meta_raw:
            try:
                meta_list = json.loads(meta_raw)
                if not isinstance(meta_list, list):
                    meta_list = []
            except:
                meta_list = []

        # 새 파일이 없으면 대표만 반영하고 종료
                # 새 파일이 없으면 대표/제목/요약만 반영하고 종료
        if not files:
            # 1) cover 반영
            new_cover = existing_cover
            if cover_photo_id_raw:
                try:
                    new_cover = int(cover_photo_id_raw)
                except:
                    new_cover = existing_cover

            if new_cover != existing_cover:
                cur.execute(
                    "UPDATE trip SET cover_photo_id=%s WHERE trip_id=%s",
                    (int(new_cover), int(trip_id))
                )

            # ✅ photo_count / start_at / end_at / days 재계산 (multipart-no-files)
            try:
                cur.execute("SELECT COUNT(*) FROM trip_photo WHERE trip_id=%s", (int(trip_id),))
                _pc = cur.fetchone()
                photo_count = int(_pc[0]) if _pc and _pc[0] is not None else 0
                cur.execute("UPDATE trip SET photo_count=%s WHERE trip_id=%s", (photo_count, int(trip_id)))

                cur.execute(
                    "SELECT MIN(captured_at), MAX(captured_at) FROM trip_photo WHERE trip_id=%s AND captured_at IS NOT NULL",
                    (int(trip_id),),
                )
                mm = cur.fetchone() or (None, None)
                start_at, end_at = mm[0], mm[1]
                cur.execute(
                    "UPDATE trip SET start_at=%s, end_at=%s WHERE trip_id=%s",
                    (start_at, end_at, int(trip_id)),
                )
                days = (end_at.date() - start_at.date()).days + 1 if (start_at and end_at) else 0
                cur.execute("UPDATE trip SET days=%s WHERE trip_id=%s", (int(days), int(trip_id)))
            except Exception as _e:
                print("[TFY][UPDATE][MULTIPART-no-files] stats recompute failed:", _e)

            # ✅ main_city/main_country (대표사진 GPS 기준)
            try:
                if new_cover:
                    cur.execute("SELECT lat, lon FROM trip_photo WHERE photo_id=%s", (int(new_cover),))
                    rgeo = cur.fetchone()
                    if rgeo and rgeo[0] is not None and rgeo[1] is not None:
                        _city, _country = reverse_geocode_city_country(float(rgeo[0]), float(rgeo[1]))
                        if _city or _country:
                            cur.execute(
                                "UPDATE trip SET main_city=%s, main_country=%s WHERE trip_id=%s",
                                (_city, _country, int(trip_id)),
                            )
            except Exception as _e:
                print("[TFY][UPDATE][MULTIPART-no-files] reverse_geocode failed:", _e)

            # 2) title 모드 처리 (typed/auto)
            title_mode = (request.form.get("title_mode") or "typed").strip().lower()

            # 최종 cover 재조회(위 update 반영된 값 기준)
            cur.execute(
                "SELECT cover_photo_id FROM trip WHERE trip_id=%s",
                (int(trip_id),)
            )
            rr = cur.fetchone()
            final_cover_id = int(rr[0]) if rr and rr[0] else None

            # title: typed면 사용자가 준 title만, auto면 cover 기반 재생성
            if title_mode == "typed":
                if title:
                    cur.execute(
                        "UPDATE trip SET title=%s WHERE trip_id=%s",
                        (title, int(trip_id))
                    )
            else:
                if final_cover_id:
                    auto_title = _auto_title_from_cover_photo(cur, int(trip_id), int(final_cover_id))
                    if auto_title:
                        cur.execute(
                            "UPDATE trip SET title=%s WHERE trip_id=%s",
                            (auto_title, int(trip_id))
                        )

            # 3) summary: 무조건 cover 기준으로 재생성(백그라운드)
            try:
                cover_fs = None
                if final_cover_id:
                    cur.execute(
                        "SELECT origin_path FROM trip_photo WHERE photo_id=%s",
                        (int(final_cover_id),)
                    )
                    r2 = cur.fetchone()
                    cover_fs = _fs_path_from_origin_path(int(trip_id), r2[0] if r2 else None)

                cur.execute(
                    "SELECT title, main_city, main_country, start_at, end_at FROM trip WHERE trip_id=%s",
                    (int(trip_id),)
                )
                r = cur.fetchone()
                t_title = (r[0] or "").strip() if r else ""
                t_city = (r[1] or "").strip() if r and r[1] else None
                t_country = (r[2] or "").strip() if r and r[2] else None
                t_start = r[3] if r else None
                t_end = r[4] if r else None

                def _bg_summary_job(_trip_id, _title, _start, _end, _city, _country, _cover_path):
                    try:
                        data_url = None
                        if _cover_path:
                            data_url = _image_path_to_data_url_jpeg(_cover_path)

                        summary = generate_trip_summary_by_gpt(
                            title=_title or f"Trip #{_trip_id}",
                            start_at=_start,
                            end_at=_end,
                            main_city=_city,
                            main_country=_country,
                            cover_image_data_url=data_url,
                        )

                        conn3 = get_db_connection_mycute80()
                        if not conn3:
                            return
                        cur3 = conn3.cursor()
                        cur3.execute(
                            "UPDATE trip SET summary=%s WHERE trip_id=%s",
                            (summary, int(_trip_id)),
                        )
                        conn3.commit()
                        cur3.close()
                        conn3.close()
                    except Exception as e:
                        print("[TFY][SUMMARY][UPDATE] fatal:", e)

                threading.Thread(
                    target=_bg_summary_job,
                    args=(int(trip_id), t_title, t_start, t_end, t_city, t_country, cover_fs),
                    daemon=False
                ).start()

            except Exception as e:
                print("[TFY][UPDATE] summary regen failed:", e)

            conn.commit()
            cur.close()
            conn.close()
            return jsonify({"ok": True, "trip_id": int(trip_id)})


        # 업로드 폴더
        upload_dir = os.path.join(TFY_UPLOAD_DIR, str(trip_id))
        os.makedirs(upload_dir, exist_ok=True)

        sql = """
            INSERT INTO trip_photo
              (trip_id, file_name, origin_path, thumb_path,
               captured_at, lat, lon, has_gps, has_exif, ai_tags, ai_category, created_at)
            VALUES
              (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
        """

        inserted_photo_ids = []
        ai_tag_job_items = []

        saved = 0

        for i, f in enumerate(files):
            original_name = f.filename or "photo.jpg"
            b = f.read()
            if not b:
                continue

            optimized_filename = f"{uuid.uuid4().hex}.jpg"
            optimized_fs_path = os.path.join(upload_dir, optimized_filename)
            save_optimized_image(b, optimized_fs_path, max_size=1280, quality=60)

            optimized_path = (
                f"/static/travelforyou/uploads/{trip_id}/{optimized_filename}"
            )
            origin_path = optimized_path
            thumb_path = optimized_path

            # meta 결정
            captured_at = None
            lat = None
            lon = None
            has_gps = 0
            has_exif = 0

            if i < len(meta_list) and isinstance(meta_list[i], dict):
                m = meta_list[i]
                cap = m.get("captured_at")
                captured_at = None
                if cap:
                    try:
                        captured_at = datetime.fromisoformat(str(cap).replace("Z", "+00:00"))
                        if captured_at.tzinfo is not None:
                            captured_at = captured_at.astimezone(tz=None).replace(tzinfo=None)
                    except:
                        captured_at = None
                lat = m.get("lat", None)
                lon = m.get("lon", None)
                has_gps = int(m.get("has_gps") or 0)
                has_exif = int(m.get("has_exif") or 0)

            # ai_tags는 일단 비움(백그라운드 분류는 ai_category만 채움)
            cur.execute(
                sql,
                (
                    trip_id,
                    original_name,
                    origin_path,
                    thumb_path,
                    captured_at,
                    lat,
                    lon,
                    has_gps,
                    has_exif,
                    None,
                    None,
                ),
            )
            photo_id = int(cur.lastrowid)
            inserted_photo_ids.append(photo_id)
            saved += 1

            if do_ai_tag:
                ai_tag_job_items.append((photo_id, optimized_fs_path))

        # 대표사진 결정
        new_cover = existing_cover

        if 0 <= cover_new_index < len(inserted_photo_ids):
            new_cover = inserted_photo_ids[cover_new_index]
        elif cover_photo_id_raw:
            try:
                new_cover = int(cover_photo_id_raw)
            except:
                new_cover = existing_cover

        if new_cover != existing_cover and new_cover is not None:
            cur.execute(
                "UPDATE trip SET cover_photo_id=%s WHERE trip_id=%s",
                (int(new_cover), trip_id),
            )

        # ===============================
        # ✅ photo_count 재계산 (multiple 업로드 포함)
        # ===============================
        try:
            cur.execute("SELECT COUNT(*) FROM trip_photo WHERE trip_id=%s", (int(trip_id),))
            _pc = cur.fetchone()
            photo_count = int(_pc[0]) if _pc and _pc[0] is not None else 0
            cur.execute(
                "UPDATE trip SET photo_count=%s WHERE trip_id=%s",
                (photo_count, int(trip_id)),
            )
        except Exception as _e:
            print("[TFY][UPDATE][MULTIPART] photo_count recompute failed:", _e)

        # start/end 재계산(전체 사진 기준)
        cur.execute(
            "SELECT MIN(captured_at), MAX(captured_at) FROM trip_photo WHERE trip_id=%s",
            (trip_id,),
        )
        mm = cur.fetchone() or (None, None)
        cur.execute(
            "UPDATE trip SET start_at=%s, end_at=%s WHERE trip_id=%s",
            (mm[0], mm[1], trip_id),
        )
        try:
            if mm[0] and mm[1]:
                days = (mm[1].date() - mm[0].date()).days + 1
                cur.execute(
                    "UPDATE trip SET days=%s WHERE trip_id=%s",
                    (int(days), trip_id),
                )
        except Exception as _e:
            print("[TFY][UPDATE] days recompute failed:", _e)

        # 대표사진이 GPS 있으면 도시/국가 업데이트
        try:
            cur.execute(
                "SELECT lat, lon FROM trip_photo WHERE photo_id=%s", (int(new_cover),)
            )
            r2 = cur.fetchone()
            if r2 and r2[0] is not None and r2[1] is not None:
                _city, _country = reverse_geocode_city_country(
                    float(r2[0]), float(r2[1])
                )
                if _city or _country:
                    cur.execute(
                        "UPDATE trip SET main_city=%s, main_country=%s WHERE trip_id=%s",
                        (_city, _country, trip_id),
                    )
        except Exception as _e:
            print("[TFY][UPDATE] reverse_geocode failed:", _e)


        # ===============================
        # ✅ (추가) 대표사진 기준 title/summary 갱신 (새사진 포함)
        # ===============================
        title_mode = (request.form.get("title_mode") or "typed").strip().lower()

        # 최종 cover 기준 (new_cover가 최종)
        final_cover_id = int(new_cover) if new_cover else None

        # ✅ title: typed면 사용자가 준 title 유지 / auto면 대표사진 기준 재생성
        if title_mode == "typed":
            if title:
                cur.execute(
                    "UPDATE trip SET title=%s WHERE trip_id=%s",
                    (title, int(trip_id)),
                )
        else:
            if final_cover_id:
                auto_title = _auto_title_from_cover_photo(cur, int(trip_id), int(final_cover_id))
                if auto_title:
                    cur.execute(
                        "UPDATE trip SET title=%s WHERE trip_id=%s",
                        (auto_title, int(trip_id)),
                    )

        # ✅ summary: 무조건 대표사진 기준으로 재생성(백그라운드)
        try:
            cover_fs = None
            if final_cover_id:
                cur.execute(
                    "SELECT origin_path FROM trip_photo WHERE photo_id=%s",
                    (int(final_cover_id),),
                )
                rr = cur.fetchone()
                cover_fs = _fs_path_from_origin_path(int(trip_id), rr[0] if rr else None)

            cur.execute(
                "SELECT title, main_city, main_country, start_at, end_at FROM trip WHERE trip_id=%s",
                (int(trip_id),),
            )
            r = cur.fetchone()
            t_title = (r[0] or "").strip() if r else ""
            t_city = (r[1] or "").strip() if r and r[1] else None
            t_country = (r[2] or "").strip() if r and r[2] else None
            t_start = r[3] if r else None
            t_end = r[4] if r else None

            def _bg_summary_job(_trip_id, _title, _start, _end, _city, _country, _cover_path):
                try:
                    data_url = None
                    if _cover_path:
                        data_url = _image_path_to_data_url_jpeg(_cover_path)

                    summary = generate_trip_summary_by_gpt(
                        title=_title or f"Trip #{_trip_id}",
                        start_at=_start,
                        end_at=_end,
                        main_city=_city,
                        main_country=_country,
                        cover_image_data_url=data_url,
                    )

                    conn3 = get_db_connection_mycute80()
                    if not conn3:
                        return
                    cur3 = conn3.cursor()
                    cur3.execute(
                        "UPDATE trip SET summary=%s WHERE trip_id=%s",
                        (summary, int(_trip_id)),
                    )
                    conn3.commit()
                    cur3.close()
                    conn3.close()
                except Exception as e:
                    print("[TFY][SUMMARY][UPDATE] fatal:", e)

            threading.Thread(
                target=_bg_summary_job,
                args=(int(trip_id), t_title, t_start, t_end, t_city, t_country, cover_fs),
                daemon=True,
            ).start()

        except Exception as e:
            print("[TFY][UPDATE] summary regen failed:", e)


        conn.commit()

        # 새 사진만 GPT 분류(백그라운드)
        if do_ai_tag and ai_tag_job_items:
            threading.Thread(
                target=_run_ai_tag_background, args=(ai_tag_job_items,), daemon=False
            ).start()

        cur.close()
        conn.close()

        return jsonify(
            {
                "ok": True,
                "trip_id": trip_id,
                "added": int(saved),
                "cover_photo_id": int(new_cover) if new_cover else None,
                "ai_tag_background": (
                    True if (do_ai_tag and ai_tag_job_items) else False
                ),
            }
        )

    except Exception as e:
        print("[api_tfy_trip_update] error:", e)
        try:
            conn.rollback()
        except:
            pass
        try:
            conn.close()
        except:
            pass
        return jsonify({"ok": False, "message": "server_error"}), 500


def _fs_path_from_origin_path(
    trip_id: int, origin_path: Optional[str]
) -> Optional[str]:
    if not origin_path:
        return None
    try:
        name = os.path.basename(origin_path)
        return os.path.join(TFY_UPLOAD_DIR, str(int(trip_id)), name)
    except:
        return None


def _auto_title_from_cover_photo(
    cur, trip_id: int, cover_photo_id: int
) -> Optional[str]:
    try:
        cur.execute(
            """
            SELECT captured_at, lat, lon
            FROM trip_photo
            WHERE photo_id=%s AND trip_id=%s
            LIMIT 1
        """,
            (int(cover_photo_id), int(trip_id)),
        )
        r = cur.fetchone()
        if not r:
            return None

        captured_at = r[0]
        lat = r[1]
        lon = r[2]

        city = None
        if lat is not None and lon is not None:
            try:
                city, _country = reverse_geocode_city_country(float(lat), float(lon))
            except:
                city = None

        meta_list = [
            {
                "captured_at": captured_at.isoformat() if captured_at else None,
                "lat": float(lat) if lat is not None else None,
                "lon": float(lon) if lon is not None else None,
                "has_gps": 1 if (lat is not None and lon is not None) else 0,
                "has_exif": 1 if captured_at else 0,
            }
        ]

        title = build_trip_title_from_meta(meta_list, city)
        return title.strip() if title else None

    except Exception as e:
        print("[TFY][UPDATE] auto_title_from_cover failed:", e)
        return None

print("=== ROUTES ===")
print(app.url_map)


# =========================
# TFY: Documents modal APIs
# =========================

_DOC_DESCRIBE_PROMPT = """
You will receive ONE travel document photo. The document is one of:
- receipt
- ticket (boarding pass / train ticket / bus ticket / event ticket / reservation proof)
- guide (maps, signs, attraction info, instructions)
- menu (restaurant menu / service menu)

Task:
1) Identify what this document is.
2) Extract the most useful info for a traveler (short and practical).
3) Write in Korean. Keep it concise.

Output format (Korean):
- 한 줄 요약
- 핵심 포인트 3~6개 (가능하면 날짜/금액/장소/항목 등)
If unreadable, say "텍스트를 명확히 읽기 어려워요" and still infer what you can.
""".strip()


def _tfy_url_to_fs(url_path: str) -> str:
    """
    DB의 origin_path/thumb_path가 /static/... 형태일 때 파일시스템 경로로 변환
    (현재 프로젝트 구조에 맞춰 안전하게 처리)
    """
    p = (url_path or "").strip()
    if not p:
        return ""
    if p.startswith("/static/"):
        # app.root_path 기준
        return os.path.join(app.root_path, p.lstrip("/"))
    # 이미 절대경로로 저장된 경우
    if os.path.isabs(p) and os.path.exists(p):
        return p
    return ""


def _tfy_parse_ai_tags(tags_val):
    if not tags_val:
        return None
    try:
        if isinstance(tags_val, str):
            return json.loads(tags_val)
        if isinstance(tags_val, dict):
            return tags_val
    except:
        return None
    return None


@app.route("/api/tfy/docs/list", methods=["GET"])
def api_tfy_docs_list():
    trip_id = request.args.get("trip_id", type=int)
    doc_type = (request.args.get("doc_type") or "").strip().lower()

    if not trip_id or doc_type not in ("receipt", "ticket", "guide", "menu"):
        return jsonify({"ok": False, "message": "bad_request"}), 400

    conn = get_db_connection_mycute80()
    if not conn:
        return jsonify({"ok": False, "message": "db_connect_failed"}), 500

    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            """
            SELECT photo_id, thumb_path, origin_path, ai_tags, captured_at
            FROM trip_photo
            WHERE trip_id=%s
            ORDER BY captured_at DESC, photo_id DESC
            """,
            (trip_id,),
        )

        out = []
        for r in cur.fetchall() or []:
            tags = _tfy_parse_ai_tags(r.get("ai_tags"))
            if not isinstance(tags, dict):
                continue

            t = (tags.get("type") or "").strip().lower()

            # ✅ 구버전 호환: ticket 계열 합치기
            if t in ("train_ticket", "flight_ticket", "boarding_pass"):
                t = "ticket"
            if t == "info":
                t = "guide"

            if t != doc_type:
                continue

            thumb = r.get("thumb_path") or r.get("origin_path") or ""
            origin = r.get("origin_path") or r.get("thumb_path") or ""

            out.append(
                {
                    "photo_id": int(r["photo_id"]),
                    "thumb": _abs_path(thumb),
                    "origin": _abs_path(origin),
                    "captured_at": (r.get("captured_at").isoformat() if r.get("captured_at") else None),
                }
            )

        return jsonify({"ok": True, "items": out})

    except Exception as e:
        print("[api_tfy_docs_list] error:", e)
        return jsonify({"ok": False, "message": "server_error"}), 500
    finally:
        try:
            cur.close()
        except:
            pass
        try:
            conn.close()
        except:
            pass


@app.route("/api/tfy/docs/describe", methods=["POST"])
def api_tfy_docs_describe():
    payload = request.get_json(silent=True) or {}
    photo_id = payload.get("photo_id")

    try:
        photo_id = int(photo_id)
    except:
        return jsonify({"ok": False, "message": "bad_request"}), 400

    conn = get_db_connection_mycute80()
    if not conn:
        return jsonify({"ok": False, "message": "db_connect_failed"}), 500

    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT origin_path, thumb_path, ai_tags FROM trip_photo WHERE photo_id=%s LIMIT 1",
            (photo_id,),
        )
        r = cur.fetchone()
        if not r:
            return jsonify({"ok": False, "message": "not_found"}), 404

        origin_url = r.get("origin_path") or r.get("thumb_path") or ""
        fs_path = _tfy_url_to_fs(origin_url)

        # 파일이 없으면 thumb로 한번 더 시도
        if not fs_path or not os.path.exists(fs_path):
            thumb_url = r.get("thumb_path") or ""
            fs_path = _tfy_url_to_fs(thumb_url)

        if not fs_path or not os.path.exists(fs_path):
            return jsonify({"ok": False, "message": "file_not_found"}), 404

        data_url = _image_path_to_data_url_jpeg(fs_path)

        resp = client.responses.create(
            model="gpt-4.1-mini",
            input=[
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": _DOC_DESCRIBE_PROMPT},
                        {"type": "input_image", "image_url": data_url},
                    ],
                }
            ],
        )

        text = ""
        try:
            text = (resp.output_text or "").strip()
        except:
            pass

        if not text:
            text = "텍스트를 명확히 읽기 어려워요. 그래도 문서 형태로 보이는 내용만 간단히 추정했어요."

        return jsonify({"ok": True, "text": text})

    except Exception as e:
        print("[api_tfy_docs_describe] error:", e)
        return jsonify({"ok": False, "message": "server_error"}), 500
    finally:
        try:
            cur.close()
        except:
            pass
        try:
            conn.close()
        except:
            pass

def _abs_path(p: str) -> str:
    """
    DB에 저장된 /static/... 경로를 그대로 브라우저에서 쓸 수 있게 보정
    """
    if not p:
        return ""
    p = p.strip()
    if p.startswith("/"):
        return p
    return "/" + p

# =========================
# TFY: AI Tag Progress Status
# =========================
@app.route("/api/tfy/trip/ai_status/<int:trip_id>", methods=["GET"])
def api_tfy_trip_ai_status(trip_id: int):
    """
    - trip_photo.ai_category 가 모두 채워졌으면(=분류 완료) finished=True
    - 문서(ai_tags)도 같은 백그라운드에서 같이 업데이트되므로 ai_category 완료를 기준으로 본다
    """
    conn = None
    try:
        conn = get_db_connection_mycute80()
        if not conn:
            return jsonify({"ok": False, "message": "db_connect_failed"}), 500

        cur = conn.cursor(dictionary=True)

        cur.execute("SELECT title FROM trip WHERE trip_id=%s LIMIT 1", (int(trip_id),))
        row = cur.fetchone() or {}
        title = row.get("title") or ""

        cur.execute("SELECT COUNT(*) AS c FROM trip_photo WHERE trip_id=%s", (int(trip_id),))
        total = int((cur.fetchone() or {}).get("c") or 0)

        cur.execute(
            "SELECT COUNT(*) AS c FROM trip_photo WHERE trip_id=%s AND ai_category IS NOT NULL",
            (int(trip_id),),
        )
        done = int((cur.fetchone() or {}).get("c") or 0)

        finished = (total > 0 and done >= total)

        return jsonify(
            {
                "ok": True,
                "trip_id": int(trip_id),
                "title": title,
                "total": total,
                "done": done,
                "finished": bool(finished),
            }
        )

    except Exception as e:
        print("[api_tfy_trip_ai_status] error:", e)
        return jsonify({"ok": False, "message": "server_error"}), 500
    finally:
        try:
            if conn:
                conn.close()
        except:
            pass


@app.route("/api/mytravel/summary", methods=["GET"])
def api_mytravel_summary():
    conn = get_db_connection_mycute80()
    if not conn:
        return jsonify({"ok": False, "message": "db_connect_failed"}), 500

    try:
        cur = conn.cursor(dictionary=True)

        cur.execute("""
            SELECT
                COUNT(*) AS trip_count,
                COALESCE(SUM(days), 0) AS total_days,
                COALESCE(SUM(total_distance_km), 0) AS total_distance_km
            FROM trip
        """)

        row = cur.fetchone() or {}

        cur.close()
        conn.close()

        return jsonify({
            "ok": True,
            "trip_count": int(row.get("trip_count", 0)),
            "total_days": int(row.get("total_days", 0)),
            "total_distance_km": float(row.get("total_distance_km", 0))
        })

    except Exception as e:
        print("[api_mytravel_summary] error:", e)
        try:
            conn.close()
        except:
            pass
        return jsonify({"ok": False, "message": "server_error"}), 500


@app.route("/api/mytravel/trip/distance", methods=["POST"])
def api_mytravel_trip_distance():
    data = request.get_json(silent=True) or {}

    trip_id = data.get("trip_id")
    total_distance_km = data.get("total_distance_km")

    if not trip_id or total_distance_km is None:
        return jsonify({"ok": False, "message": "invalid_params"}), 400

    conn = get_db_connection_mycute80()
    if not conn:
        return jsonify({"ok": False, "message": "db_connect_failed"}), 500

    try:
        cur = conn.cursor()

        cur.execute(
            """
            UPDATE trip
            SET total_distance_km = %s
            WHERE trip_id = %s
            """,
            (round(float(total_distance_km), 2), int(trip_id)),
        )

        conn.commit()
        cur.close()
        conn.close()

        return jsonify({"ok": True})

    except Exception as e:
        print("[api_mytravel_trip_distance] error:", e)
        try:
            conn.rollback()
            conn.close()
        except:
            pass
        return jsonify({"ok": False, "message": "server_error"}), 500


def _openai_call_with_retry(fn, *, max_tries=6, base_sleep=0.25):
    """
    429(rate limit) / 일시적 5xx 계열을 짧게 재시도해서 흡수
    """
    last_err = None
    for attempt in range(1, max_tries + 1):
        try:
            return fn()
        except Exception as e:
            last_err = e
            msg = str(e)

            # ✅ 429 / rate_limit_exceeded / Too Many Requests
            is_rate = ("429" in msg) or ("rate_limit" in msg) or ("rate limit" in msg) or ("too many" in msg.lower())

            # ✅ 가끔 5xx도 일시적이라 재시도
            is_5xx = any(x in msg for x in ["500", "502", "503", "504"])

            if not (is_rate or is_5xx) or attempt == max_tries:
                raise

            sleep = (base_sleep * (2 ** (attempt - 1))) + random.uniform(0, 0.15)
            time.sleep(sleep)

    raise last_err


####여기부터 toilet


# =========================
# Admin Sync (서울 전량)
# =========================
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "ccd-admin")  # 배포시 반드시 env로 변경 권장

SYNC_STATE = {
    "running": False,
    "started_at": None,
    "ended_at": None,
    "last_result": None,
    "last_error": None,
}

def _run_sync_seoul_job():
    SYNC_STATE["running"] = True
    SYNC_STATE["started_at"] = time.time()
    SYNC_STATE["ended_at"] = None
    SYNC_STATE["last_result"] = None
    SYNC_STATE["last_error"] = None

    try:
        result = sync_seoul_all(get_db, page_size=1000, max_pages=None)
        SYNC_STATE["last_result"] = result
    except Exception as e:
        SYNC_STATE["last_error"] = str(e)
    finally:
        SYNC_STATE["ended_at"] = time.time()
        SYNC_STATE["running"] = False


@app.get("/admin/sync/seoul")
def admin_sync_seoul_all():
    token = request.args.get("token", "")
    if token != ADMIN_TOKEN:
        return jsonify({"ok": False, "error": "unauthorized"}), 401

    if SYNC_STATE["running"]:
        return jsonify({"ok": True, "running": True, "state": SYNC_STATE}), 200

    t = threading.Thread(target=_run_sync_seoul_job, daemon=True)
    t.start()
    return jsonify({"ok": True, "started": True, "state": SYNC_STATE}), 200


@app.get("/admin/sync/status")
def admin_sync_status():
    token = request.args.get("token", "")
    if token != ADMIN_TOKEN:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    return jsonify({"ok": True, "state": SYNC_STATE}), 200


SEOUL_API_KEY = os.getenv("SEOUL_API_KEY", "587851415a6d7963393051626b505a")
SEOUL_SERVICE = "mgisToiletPoi"
SEOUL_BASE = "http://openapi.seoul.go.kr:8088"

OPENAI_TRANSLATION_MODEL = os.getenv("OPENAI_TRANSLATION_MODEL", "gpt-4.1-mini")
OPENAI_TRANSLATION_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
TRANSLATION_LANGS = {
    "en": "English",
    "ja": "Japanese",
    "zh": "Chinese",
    "th": "Thai",
    "vi": "Vietnamese",
    "ru": "Russian",
}
_translation_table_checked = False
_translation_lock = threading.Lock()

def get_openai_translation_api_key() -> str:
    env_key = os.getenv("OPENAI_API_KEY", "").strip()
    if env_key:
        return env_key
    existing_client = globals().get("client")
    return (getattr(existing_client, "api_key", "") or "").strip()

def get_db_connection():
    try:
        conn = mysql.connector.connect(
            host=os.getenv("MYCUTE80_DB_HOST", "db.mycute80.gabia.io"),
            user=os.getenv("MYCUTE80_DB_USER", "mycute80"),
            password=os.getenv("MYCUTE80_DB_PASSWORD", ""),
            database=os.getenv("MYCUTE80_DB_NAME", "dbmycute80"),
            port=int(os.getenv("MYCUTE80_DB_PORT", "3306"))
        )
        return conn
    except Error as e:
        print("DB Connection Error:", e)
        return None
    
def get_db():
    conn = get_db_connection()
    if conn is None:
        raise RuntimeError("DB connection failed")
    return conn

def generate_member_uid(length=12):
    chars = string.ascii_uppercase + string.digits
    return ''.join(random.choice(chars) for _ in range(length))

def normalize_translation_lang(lang: Optional[str]) -> str:
    lang = (lang or "").strip().lower()
    return lang if lang in TRANSLATION_LANGS else "ko"

def translation_source_hash(name=None, address=None, memo=None, lang: Optional[str] = None) -> str:
    lang = normalize_translation_lang(lang)
    payload = json.dumps({
        "name": name or "",
        "address": address or "",
        "memo": memo or "",
        "prompt_version": "v3-no-hangul" if lang not in ("ko", "en") else "v1",
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

def ensure_translation_table(conn):
    global _translation_table_checked
    if _translation_table_checked:
        return
    with _translation_lock:
        if _translation_table_checked:
            return
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dbmycute80.toilet_translations (
              id BIGINT AUTO_INCREMENT PRIMARY KEY,
              toilet_uid VARCHAR(120) NOT NULL,
              lang VARCHAR(10) NOT NULL,
              name_translated TEXT NULL,
              address_translated TEXT NULL,
              memo_translated TEXT NULL,
              source_hash CHAR(64) NOT NULL,
              provider VARCHAR(40) NOT NULL DEFAULT 'openai',
              created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
              UNIQUE KEY uq_toilet_lang (toilet_uid, lang),
              KEY idx_lang_hash (lang, source_hash)
            ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci
        """)
        conn.commit()
        _translation_table_checked = True

def item_translation_ref(item: Dict[str, Any], lang: str) -> Dict[str, Any]:
    return {
        "toilet_uid": item.get("id"),
        "name": item.get("name"),
        "address": item.get("address"),
        "memo": item.get("memo"),
        "source_hash": translation_source_hash(
            item.get("name"),
            item.get("address"),
            item.get("memo"),
            lang,
        ),
    }

def apply_cached_translations(conn, items, lang: str):
    if lang == "ko" or not items:
        return []

    ensure_translation_table(conn)
    refs = [item_translation_ref(item, lang) for item in items if item.get("id")]
    refs_by_uid = {ref["toilet_uid"]: ref for ref in refs}
    if not refs_by_uid:
        return []

    cur = conn.cursor(dictionary=True)
    placeholders = ",".join(["%s"] * len(refs_by_uid))
    cur.execute(f"""
        SELECT toilet_uid, name_translated, address_translated, memo_translated, source_hash
        FROM dbmycute80.toilet_translations
        WHERE lang=%s AND toilet_uid IN ({placeholders})
    """, tuple([lang] + list(refs_by_uid.keys())))
    cached = {row["toilet_uid"]: row for row in cur.fetchall()}

    missing = []
    for item in items:
        uid = item.get("id")
        ref = refs_by_uid.get(uid)
        row = cached.get(uid)
        if row and row.get("source_hash") == ref["source_hash"]:
            item["original_name"] = item.get("name")
            item["original_address"] = item.get("address")
            item["original_memo"] = item.get("memo")
            if row.get("name_translated"):
                item["name"] = row["name_translated"]
            if row.get("address_translated"):
                item["address"] = row["address_translated"]
            if row.get("memo_translated"):
                item["memo"] = row["memo_translated"]
            item["translated"] = True
            item["translation_lang"] = lang
        else:
            missing.append(ref)

    return missing

def parse_translation_response(content: str) -> Dict[str, Dict[str, Optional[str]]]:
    data = json.loads(content)
    rows = data.get("items", data if isinstance(data, list) else [])
    result = {}
    for row in rows:
        uid = str(row.get("toilet_uid") or "").strip()
        if not uid:
            continue
        result[uid] = {
            "name": (row.get("name") or "").strip() or None,
            "address": (row.get("address") or "").strip() or None,
            "memo": (row.get("memo") or "").strip() or None,
        }
    return result

def has_hangul_text(value) -> bool:
    return any("\uac00" <= ch <= "\ud7a3" for ch in str(value or ""))

def row_has_hangul(row: Dict[str, Optional[str]]) -> bool:
    return any(has_hangul_text(row.get(field)) for field in ("name", "address", "memo"))

def translate_refs_with_openai(refs, lang: str) -> Dict[str, Dict[str, Optional[str]]]:
    api_key = get_openai_translation_api_key()
    if not api_key or lang not in TRANSLATION_LANGS or not refs:
        return {}

    target = TRANSLATION_LANGS[lang]
    payload_items = [
        {
            "toilet_uid": ref["toilet_uid"],
            "name": ref.get("name") or "",
            "address": ref.get("address") or "",
            "memo": ref.get("memo") or "",
        }
        for ref in refs
    ]

    def call_openai_translation(batch_refs, extra_rules=None):
        payload = [
            {
                "toilet_uid": ref["toilet_uid"],
                "name": ref.get("name") or "",
                "address": ref.get("address") or "",
                "memo": ref.get("memo") or "",
            }
            for ref in batch_refs
        ]
        prompt = dict(user_prompt)
        prompt["items"] = payload
        if extra_rules:
            prompt["rules"] = translation_rules + extra_rules

        res = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": OPENAI_TRANSLATION_MODEL,
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": "Return JSON only."},
                    {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
                ],
            },
            timeout=45,
        )
        res.raise_for_status()
        content = res.json()["choices"][0]["message"]["content"]
        return parse_translation_response(content)

    translation_rules = [
        "Translate public restroom data for a navigation app used by foreign visitors.",
        "Return concise, map-friendly translations.",
        "Preserve place names when useful and do not add facts.",
        "If a field is empty, return null for that field.",
        "Do not translate toilet_uid.",
    ]
    if lang == "en":
        translation_rules.append("Use 'Restroom' or 'Public Restroom' consistently in English.")
    else:
        translation_rules.extend([
            f"Translate name, address, and memo into {target}.",
            f"Do not return English unless the original place name is normally written in English.",
            "Translate restroom-related words into the target language instead of using 'Restroom' or 'Public Restroom'.",
            "Do not leave Korean Hangul characters in name, address, or memo.",
            "If a Korean proper noun cannot be naturally written in the target language, romanize it in Latin letters instead of keeping Hangul.",
            "Prefer the target language script for common words like market, building, center, restroom, pharmacy, spring, district, and neighborhood.",
        ])

    user_prompt = {
        "target_language": target,
        "rules": translation_rules,
        "items": payload_items,
        "response_shape": {
            "items": [
                {
                    "toilet_uid": "same id",
                    "name": "translated name or null",
                    "address": "translated address or null",
                    "memo": "translated memo or null"
                }
            ]
        }
    }

    translated = call_openai_translation(refs)

    if lang not in ("ko", "en"):
        retry_refs = [
            ref for ref in refs
            if row_has_hangul(translated.get(ref["toilet_uid"], {}))
        ]
        if retry_refs:
            retry_result = call_openai_translation(retry_refs, [
                f"Critical validation rule: output MUST NOT contain Korean Hangul characters.",
                f"Rewrite every remaining Korean Hangul word into {target} when possible.",
                "If exact translation is uncertain, use a clear Latin romanization or English fallback, but never leave Hangul.",
                "Examples: '개포' should become a target-language form or 'Gaepo'; '리엔' should become 'Lien'; '6차' should become a target-language expression or '6th complex'.",
            ])
            translated.update(retry_result)

    return translated

def save_translations(conn, refs, lang: str, translated: Dict[str, Dict[str, Optional[str]]]):
    if not translated:
        return 0
    ensure_translation_table(conn)
    refs_by_uid = {ref["toilet_uid"]: ref for ref in refs}
    cur = conn.cursor()
    saved = 0
    for uid, row in translated.items():
        ref = refs_by_uid.get(uid)
        if not ref:
            continue
        cur.execute("""
            INSERT INTO dbmycute80.toilet_translations
              (toilet_uid, lang, name_translated, address_translated, memo_translated, source_hash, provider)
            VALUES (%s,%s,%s,%s,%s,%s,'openai')
            ON DUPLICATE KEY UPDATE
              name_translated=VALUES(name_translated),
              address_translated=VALUES(address_translated),
              memo_translated=VALUES(memo_translated),
              source_hash=VALUES(source_hash),
              provider=VALUES(provider),
              updated_at=NOW()
        """, (
            uid,
            lang,
            row.get("name"),
            row.get("address"),
            row.get("memo"),
            ref["source_hash"],
        ))
        saved += 1
    conn.commit()
    return saved

def translate_and_store_refs(refs, lang: str):
    if lang == "ko" or lang not in TRANSLATION_LANGS or not refs:
        return {"requested": 0, "saved": 0, "skipped": True}
    refs = refs[:50]
    translated = translate_refs_with_openai(refs, lang)
    if not translated:
        return {"requested": len(refs), "saved": 0, "skipped": True}
    conn = get_db()
    try:
        saved = save_translations(conn, refs, lang, translated)
        return {"requested": len(refs), "saved": saved}
    finally:
        try:
            conn.close()
        except Exception:
            pass

def queue_missing_translations(refs, lang: str):
    if lang == "ko" or lang not in TRANSLATION_LANGS or not refs or not get_openai_translation_api_key():
        return
    refs_copy = [dict(ref) for ref in refs[:30]]
    t = threading.Thread(target=translate_and_store_refs, args=(refs_copy, lang), daemon=True)
    t.start()

@app.route("/toilet")
def toilet_home():
    return render_template(
        "toilet01.html",
        google_maps_api_key=GOOGLE_GEOCODING_API_KEY,
    )

@app.route("/api/signup", methods=["POST"])
def signup():
    data = request.get_json(silent=True) or {}
    phone = (data.get("phone") or "").strip()
    name  = (data.get("name") or "").strip()

    if not phone or not name:
        return jsonify({"ok": False, "msg": "phone and name required"}), 400

    conn = get_db_connection()
    if not conn:
        return jsonify({"ok": False, "msg": "db connection failed"}), 500

    cursor = None
    try:
        cursor = conn.cursor(dictionary=True)

        # 1) 기존 회원 조회
        cursor.execute(
            "SELECT member_id, member_uid, phone, name FROM members_sos WHERE phone = %s",
            (phone,)
        )
        row = cursor.fetchone()
        if row:
            return jsonify({"ok": True, "type": "existing", "member": row})

        # 2) 신규 회원 INSERT (uid 충돌 대비 재시도)
        for _ in range(3):
            member_uid = generate_member_uid()
            try:
                cursor.execute(
                    "INSERT INTO members_sos (member_uid, phone, name) VALUES (%s, %s, %s)",
                    (member_uid, phone, name)
                )
                conn.commit()

                member_id = cursor.lastrowid
                return jsonify({
                    "ok": True,
                    "type": "new",
                    "member": {
                        "member_id": member_id,
                        "member_uid": member_uid,
                        "phone": phone,
                        "name": name
                    }
                })

            except IntegrityError as ie:
                # phone UNIQUE 충돌: 누가 동시에 가입했거나 이미 존재
                if "phone" in str(ie).lower():
                    cursor.execute(
                        "SELECT member_id, member_uid, phone, name FROM members_sos WHERE phone = %s",
                        (phone,)
                    )
                    row = cursor.fetchone()
                    if row:
                        return jsonify({"ok": True, "type": "existing", "member": row})
                # member_uid UNIQUE 충돌: 다시 생성해서 재시도
                conn.rollback()
                continue

        return jsonify({"ok": False, "msg": "uid generation failed"}), 500

    except Exception as e:
        conn.rollback()
        print("Signup Error:", e)
        return jsonify({"ok": False, "msg": "signup failed"}), 500

    finally:
        if cursor:
            cursor.close()
        conn.close()


@app.route("/api/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    phone = (data.get("phone") or "").strip()

    if not phone:
        return jsonify({"ok": False, "msg": "phone required"}), 400

    conn = get_db_connection()
    if not conn:
        return jsonify({"ok": False, "msg": "db connection failed"}), 500

    cursor = None
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(
            "SELECT member_id, member_uid, phone, name FROM members_sos WHERE phone = %s",
            (phone,)
        )
        row = cursor.fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "not found"}), 404

        return jsonify({"ok": True, "member": row})

    except Exception as e:
        print("Login Error:", e)
        return jsonify({"ok": False, "msg": "login failed"}), 500
    finally:
        if cursor:
            cursor.close()
        conn.close()


def clean_val(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    if not s or s == " ":
        return None
    # 좌우 | 제거
    s = s.strip("|").strip()
    if not s or s == " ":
        return None
    return s

def parse_open_hours(v2: Optional[str]) -> Optional[str]:
    """
    예)
    "상시(24시간)|" -> "상시(24시간)"
    "정시(07:00~23:00)|" -> "정시(07:00~23:00)"
    "기타|7:00~23:00|" -> "기타|7:00~23:00" (표시용으로는 이대로도 OK)
    """
    s = clean_val(v2)
    return s  # 일단은 문자열 그대로 저장(추후 정교 파싱 가능)

def parse_gender_sep(v4: Optional[str]) -> str:
    s = clean_val(v4) or ""
    # "남자|여자" 형태가 많음
    if ("남자" in s) and ("여자" in s):
        return "separate"
    if ("공용" in s) or ("남녀공용" in s) or ("공동" in s):
        return "unisex"
    return "unknown"

def get_seoul_page(start: int, end: int) -> Dict[str, Any]:
    url = f"{SEOUL_BASE}/{SEOUL_API_KEY}/json/{SEOUL_SERVICE}/{start}/{end}/"
    r = requests.get(url, timeout=20)
    r.raise_for_status()
    return r.json()

def upsert_toilets_ext_seoul(conn, items):
    """
    items: list of dict already normalized
    """
    sql = """
    INSERT INTO dbmycute80.toilets_ext
      (toilet_uid, source, source_id, name, lat, lon,
       open_status, open_hours, gender_sep, indoor_outdoor,
       address, raw_json, fetched_at, active)
    VALUES
      (%s,%s,%s,%s,%s,%s,
       %s,%s,%s,%s,
       %s,%s,NOW(),1)
    ON DUPLICATE KEY UPDATE
      name=VALUES(name),
      lat=VALUES(lat),
      lon=VALUES(lon),
      open_status=VALUES(open_status),
      open_hours=VALUES(open_hours),
      gender_sep=VALUES(gender_sep),
      indoor_outdoor=VALUES(indoor_outdoor),
      address=VALUES(address),
      raw_json=VALUES(raw_json),
      fetched_at=NOW(),
      active=1
    """
    cur = conn.cursor()
    for it in items:
        cur.execute(sql, (
            it["toilet_uid"],
            it["source"],
            it["source_id"],
            it["name"],
            it["lat"],
            it["lon"],
            it["open_status"],
            it["open_hours"],
            it["gender_sep"],
            it["indoor_outdoor"],
            it["address"],
            json.dumps(it["raw_json"], ensure_ascii=False),
        ))
    conn.commit()

def sync_seoul_all(get_db, page_size=1000, max_pages=None) -> Dict[str, Any]:
    first = get_seoul_page(1, min(page_size, 1000))
    root = first.get(SEOUL_SERVICE, {})
    total = int(root.get("list_total_count", 0))

    conn = get_db()
    try:
        # 이번 동기화에서 안 나온 데이터는 inactive로 만들기 준비
        cur = conn.cursor()
        cur.execute("UPDATE dbmycute80.toilets_ext SET active=0 WHERE source='seoul'")
        conn.commit()

        fetched = 0
        page = 0
        start = 1

        while start <= total:
            page += 1
            if max_pages and page > max_pages:
                break

            end = min(start + page_size - 1, total)
            data = first if start == 1 else get_seoul_page(start, end)
            rows = (data.get(SEOUL_SERVICE, {}) or {}).get("row", []) or []

            normalized = []
            for r in rows:
                obj_id = str(r.get("OBJECTID", "")).replace(".0", "").strip()
                if not obj_id:
                    continue

                name = clean_val(r.get("CONTS_NAME")) or "이름없음"
                lon = r.get("COORD_X")
                lat = r.get("COORD_Y")
                if lon is None or lat is None:
                    continue

                address = clean_val(r.get("ADDR_NEW")) or clean_val(r.get("ADDR_OLD"))
                open_hours = parse_open_hours(r.get("VALUE_02"))
                gender_sep = parse_gender_sep(r.get("VALUE_04"))

                normalized.append({
                    "toilet_uid": f"SEOUL:{obj_id}",
                    "source": "seoul",
                    "source_id": obj_id,
                    "name": name,
                    "lat": float(lat),
                    "lon": float(lon),
                    "open_status": "unknown",
                    "open_hours": open_hours,
                    "gender_sep": gender_sep,
                    "indoor_outdoor": "unknown",
                    "address": address,
                    "raw_json": r,
                })

            upsert_toilets_ext_seoul(conn, normalized)
            fetched += len(normalized)

            print(f"[SEOUL SYNC] {start}-{end} / total={total} (saved={len(normalized)})")
            start = end + 1

        return {"total": total, "saved": fetched, "pages": page}

    finally:
        try:
            conn.close()
        except Exception:
            pass


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    R = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dlon/2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))
    return R * c

def sync_seoul_first_1000(get_db):
    # 1~1000
    url = f"{SEOUL_BASE}/{SEOUL_API_KEY}/json/{SEOUL_SERVICE}/1/1000/"
    r = requests.get(url, timeout=25)
    r.raise_for_status()
    data = r.json()
    rows = (data.get(SEOUL_SERVICE, {}) or {}).get("row", []) or []

    conn = get_db()
    cur = conn.cursor()

    # 이번 테스트는 seoul만 싹 비우고 넣는 게 보기 편함(원하면 주석 처리)
    cur.execute("DELETE FROM dbmycute80.toilets_ext WHERE source='seoul'")
    conn.commit()

    sql = """
    INSERT INTO dbmycute80.toilets_ext
      (toilet_uid, source, source_id, name, lat, lon,
       open_status, open_hours, gender_sep, indoor_outdoor,
       address, raw_json, fetched_at, active)
    VALUES
      (%s,%s,%s,%s,%s,%s,
       %s,%s,%s,%s,
       %s,%s,NOW(),1)
    ON DUPLICATE KEY UPDATE
      name=VALUES(name),
      lat=VALUES(lat),
      lon=VALUES(lon),
      open_hours=VALUES(open_hours),
      gender_sep=VALUES(gender_sep),
      address=VALUES(address),
      raw_json=VALUES(raw_json),
      fetched_at=NOW(),
      active=1
    """

    saved = 0
    for r0 in rows:
        obj_id = str(r0.get("OBJECTID", "")).replace(".0", "").strip()
        if not obj_id:
            continue

        name = clean_val(r0.get("CONTS_NAME")) or "이름없음"
        lon = r0.get("COORD_X")
        lat = r0.get("COORD_Y")
        if lon is None or lat is None:
            continue

        address = clean_val(r0.get("ADDR_NEW")) or clean_val(r0.get("ADDR_OLD"))
        open_hours = clean_val(r0.get("VALUE_02"))
        gender_sep = parse_gender_sep(r0.get("VALUE_04"))

        toilet_uid = f"SEOUL:{obj_id}"

        cur.execute(sql, (
            toilet_uid, "seoul", obj_id, name, float(lat), float(lon),
            "unknown", open_hours, gender_sep, "unknown",
            address, json.dumps(r0, ensure_ascii=False)
        ))
        saved += 1

    conn.commit()
    return {"saved": saved, "total_received": len(rows)}

@app.get("/api/toilets/near")
def api_toilets_near():
    try:
        lat = float(request.args.get("lat"))
        lon = float(request.args.get("lon"))
    except Exception:
        return jsonify({"ok": False, "error": "lat/lon required"}), 400

    radius_m = float(request.args.get("radius_m", 800))
    limit = int(request.args.get("limit", 10))
    lang = normalize_translation_lang(request.args.get("lang"))

    # ✅ 바운딩박스(대략적인 위경도 범위)로 후보를 DB에서 먼저 줄이기
    # 1도 위도 ~= 111,320m
    delta_lat = radius_m / 111320.0
    # 경도는 위도에 따라 축소
    cos_lat = math.cos(math.radians(lat))
    delta_lon = radius_m / (111320.0 * max(cos_lat, 0.000001))

    min_lat = lat - delta_lat
    max_lat = lat + delta_lat
    min_lon = lon - delta_lon
    max_lon = lon + delta_lon

    conn = get_db()
    cur = conn.cursor(dictionary=True)

    # ext: 후보만 가져오기
    cur.execute("""
      SELECT toilet_uid, source, source_id, name, lat, lon,
             open_status, open_hours, gender_sep, indoor_outdoor, address
      FROM dbmycute80.toilets_ext
      WHERE active=1
        AND lat BETWEEN %s AND %s
        AND lon BETWEEN %s AND %s
    """, (min_lat, max_lat, min_lon, max_lon))
    ext = cur.fetchall()

    # user: 후보만 가져오기
    cur.execute("""
      SELECT toilet_uid, name, lat, lon, memo, created_by_uid, created_by_name
      FROM dbmycute80.toilets_user
      WHERE lat BETWEEN %s AND %s
        AND lon BETWEEN %s AND %s
    """, (min_lat, max_lat, min_lon, max_lon))
    user = cur.fetchall()

    items = []

    for t in ext:
        d = haversine_m(lat, lon, float(t["lat"]), float(t["lon"]))
        if d <= radius_m:
            items.append({
                "id": t["toilet_uid"],
                "name": t["name"],
                "lat": float(t["lat"]),
                "lon": float(t["lon"]),
                "type": t["source"],  # seoul/national/rail/gg
                "distance_m": int(round(d)),
                "open_status": t["open_status"] or "unknown",
                "open_hours": t["open_hours"] or "unknown",
                "gender_sep": t["gender_sep"] or "unknown",
                "indoor_outdoor": t["indoor_outdoor"] or "unknown",
                "address": t.get("address"),
                "memo": None,
                "created_by": None,
            })

    for t in user:
        d = haversine_m(lat, lon, float(t["lat"]), float(t["lon"]))
        if d <= radius_m:
            items.append({
                "id": t["toilet_uid"],
                "name": t["name"],
                "lat": float(t["lat"]),
                "lon": float(t["lon"]),
                "type": "user",
                "distance_m": int(round(d)),
                "open_status": "unknown",
                "open_hours": "unknown",
                "gender_sep": "unknown",
                "indoor_outdoor": "unknown",
                "address": None,
                "memo": t.get("memo"),
                "created_by": {
                    "member_uid": t.get("created_by_uid"),
                    "name": t.get("created_by_name"),
                }
            })

    items.sort(key=lambda x: x["distance_m"])
    items = items[:limit]

    missing_translation_refs = []
    if lang != "ko":
        try:
            missing_translation_refs = apply_cached_translations(conn, items, lang)
        except Exception as e:
            print("[TRANSLATION CACHE ERROR]", e)

    try:
        conn.close()
    except Exception:
        pass

    if missing_translation_refs:
        queue_missing_translations(missing_translation_refs, lang)

    return jsonify({"ok": True, "count": len(items), "lang": lang, "items": items})



@app.get("/admin/sync/seoul1000")
def admin_sync_seoul1000():
    try:
        result = sync_seoul_first_1000(get_db)
        return jsonify({"ok": True, "result": result})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.get("/admin/translate/toilets")
def admin_translate_toilets():
    token = request.args.get("token", "")
    if token != ADMIN_TOKEN:
        return jsonify({"ok": False, "error": "unauthorized"}), 401

    lang = normalize_translation_lang(request.args.get("lang", "en"))
    if lang == "ko":
        return jsonify({"ok": False, "error": "translation lang required"}), 400

    limit = max(1, min(int(request.args.get("limit", 50)), 100))
    source = (request.args.get("source") or "seoul").strip()

    conn = get_db()
    try:
        ensure_translation_table(conn)
        cur = conn.cursor(dictionary=True)
        cur.execute("""
            SELECT e.toilet_uid, e.name, e.address, NULL AS memo, tr.source_hash AS translated_hash
            FROM dbmycute80.toilets_ext e
            LEFT JOIN dbmycute80.toilet_translations tr
              ON tr.toilet_uid=e.toilet_uid AND tr.lang=%s
            WHERE e.active=1
              AND e.source=%s
            ORDER BY e.toilet_uid
        """, (lang, source))
        rows = cur.fetchall()
    finally:
        try:
            conn.close()
        except Exception:
            pass

    refs = []
    for row in rows:
        source_hash = translation_source_hash(row.get("name"), row.get("address"), row.get("memo"), lang)
        if row.get("translated_hash") == source_hash:
            continue
        refs.append({
            "toilet_uid": row["toilet_uid"],
            "name": row.get("name"),
            "address": row.get("address"),
            "memo": row.get("memo"),
            "source_hash": source_hash,
        })
        if len(refs) >= limit:
            break

    result = translate_and_store_refs(refs, lang)
    return jsonify({"ok": True, "lang": lang, "source": source, "result": result})
     
@app.post("/api/toilets/user/add")
def api_add_user_toilet():
    data = request.get_json(silent=True) or {}

    name = (data.get("name") or "").strip()
    memo = (data.get("memo") or "").strip()
    lat = data.get("lat")
    lon = data.get("lon")

    member_uid = (data.get("member_uid") or "").strip()
    member_name = (data.get("member_name") or "").strip()

    if not name or lat is None or lon is None or not member_uid or not member_name:
        return jsonify({"ok": False, "error": "invalid params"}), 400

    toilet_uid = f"USER:{member_uid}:{uuid.uuid4().hex[:12]}"

    conn = get_db()
    cur = conn.cursor()

    try:
        cur.execute("""
            INSERT INTO dbmycute80.toilets_user
              (toilet_uid, name, lat, lon, memo,
               created_by_uid, created_by_name,
               created_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,NOW())
        """, (
            toilet_uid,
            name,
            float(lat),
            float(lon),
            memo or None,
            member_uid,
            member_name
        ))

        conn.commit()

        return jsonify({
            "ok": True,
            "toilet_uid": toilet_uid
        })

    except Exception as e:
        conn.rollback()
        print("[ADD USER TOILET ERROR]", e)
        return jsonify({"ok": False, "error": "db error"}), 500

    finally:
        cur.close()
        conn.close()


@app.post("/api/toilets/user/update")
def api_update_user_toilet():
    data = request.get_json(silent=True) or {}

    toilet_uid = (data.get("toilet_uid") or "").strip()
    name = (data.get("name") or "").strip()
    memo = (data.get("memo") or "").strip()

    member_uid = (data.get("member_uid") or "").strip()
    member_name = (data.get("member_name") or "").strip()

    if not toilet_uid or not name or not member_uid or not member_name:
        return jsonify({"ok": False, "error": "invalid params"}), 400

    conn = get_db()
    cur = conn.cursor(dictionary=True)
    try:
        # 1) 소유권 확인
        cur.execute("""
          SELECT created_by_uid
          FROM dbmycute80.toilets_user
          WHERE toilet_uid=%s
        """, (toilet_uid,))
        row = cur.fetchone()
        if not row:
            return jsonify({"ok": False, "error": "not found"}), 404
        if (row.get("created_by_uid") or "") != member_uid:
            return jsonify({"ok": False, "error": "forbidden"}), 403

        # 2) 업데이트
        cur.execute("""
          UPDATE dbmycute80.toilets_user
          SET name=%s,
              memo=%s,
              updated_at=NOW()
          WHERE toilet_uid=%s
        """, (name, memo or None, toilet_uid))
        conn.commit()

        return jsonify({"ok": True})

    except Exception as e:
        conn.rollback()
        print("[UPDATE USER TOILET ERROR]", e)
        return jsonify({"ok": False, "error": "db error"}), 500
    finally:
        cur.close()
        conn.close()


@app.post("/api/toilets/user/delete")
def api_delete_user_toilet():
    data = request.get_json(silent=True) or {}

    toilet_uid = (data.get("toilet_uid") or "").strip()
    member_uid = (data.get("member_uid") or "").strip()
    member_name = (data.get("member_name") or "").strip()

    if not toilet_uid or not member_uid or not member_name:
        return jsonify({"ok": False, "error": "invalid params"}), 400

    conn = get_db()
    cur = conn.cursor(dictionary=True)
    try:
        # 1) 소유권 확인
        cur.execute("""
          SELECT created_by_uid
          FROM dbmycute80.toilets_user
          WHERE toilet_uid=%s
        """, (toilet_uid,))
        row = cur.fetchone()
        if not row:
            return jsonify({"ok": False, "error": "not found"}), 404
        if (row.get("created_by_uid") or "") != member_uid:
            return jsonify({"ok": False, "error": "forbidden"}), 403

        # 2) 삭제
        cur.execute("""
          DELETE FROM dbmycute80.toilets_user
          WHERE toilet_uid=%s
        """, (toilet_uid,))
        conn.commit()

        return jsonify({"ok": True})

    except Exception as e:
        conn.rollback()
        print("[DELETE USER TOILET ERROR]", e)
        return jsonify({"ok": False, "error": "db error"}), 500
    finally:
        cur.close()
        conn.close()


@app.get("/api/toilets/ext/memo")
def api_get_ext_memo():
    toilet_uid = (request.args.get("toilet_uid") or "").strip()
    if not toilet_uid:
        return jsonify({"ok": False, "error": "toilet_uid required"}), 400

    conn = get_db()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("""
            SELECT toilet_uid, memo, updated_by_uid, updated_by_name, updated_at
            FROM dbmycute80.toilets_ext_memo
            WHERE toilet_uid=%s
        """, (toilet_uid,))
        row = cur.fetchone()
        if not row:
            return jsonify({"ok": True, "exists": False, "memo": None})

        return jsonify({"ok": True, "exists": True, "memo": row})
    except Exception as e:
        print("[GET EXT MEMO ERROR]", e)
        return jsonify({"ok": False, "error": "db error"}), 500
    finally:
        try: cur.close()
        except: pass
        try: conn.close()
        except: pass

@app.post("/api/toilets/ext/memo/save")
def api_save_ext_memo():
    data = request.get_json(silent=True) or {}

    toilet_uid = (data.get("toilet_uid") or "").strip()
    memo = (data.get("memo") or "").strip()

    member_uid = (data.get("member_uid") or "").strip()
    member_name = (data.get("member_name") or "").strip()

    if not toilet_uid or not memo or not member_uid or not member_name:
        return jsonify({"ok": False, "error": "invalid params"}), 400

    conn = get_db()
    cur = conn.cursor()
    try:
        # UPSERT
        cur.execute("""
            INSERT INTO dbmycute80.toilets_ext_memo
              (toilet_uid, memo, updated_by_uid, updated_by_name)
            VALUES (%s,%s,%s,%s)
            ON DUPLICATE KEY UPDATE
              memo=VALUES(memo),
              updated_by_uid=VALUES(updated_by_uid),
              updated_by_name=VALUES(updated_by_name),
              updated_at=NOW()
        """, (toilet_uid, memo, member_uid, member_name))

        conn.commit()
        return jsonify({"ok": True})
    except Exception as e:
        conn.rollback()
        print("[SAVE EXT MEMO ERROR]", e)
        return jsonify({"ok": False, "error": "db error"}), 500
    finally:
        try: cur.close()
        except: pass
        try: conn.close()
        except: pass

###지금부터 School

def geocode_address(address: str):
    """
    주소 문자열을 받아서 (lat, lon) 튜플로 반환.
    실패하면 (None, None) 반환.
    """
    if not address:
        return None, None

    try:
        params = {
            "address": address,
            "key": GOOGLE_GEOCODE_API_KEY,
            "language": "ko",
            "region": "KR",
        }
        r = requests.get(GOOGLE_GEOCODE_URL, params=params, timeout=5)

        if r.status_code != 200:
            print("🚨 구글 지오코딩 HTTP 에러:", r.status_code, r.text)
            return None, None

        data = r.json()
        status = data.get("status")
        if status != "OK":
            print("🚨 구글 지오코딩 status 에러:", status, data.get("error_message"))
            return None, None

        result = data["results"][0]
        loc = result["geometry"]["location"]
        lat = float(loc["lat"])
        lon = float(loc["lng"])
        print(f"[구글 지오코딩 성공] {address} → ({lat}, {lon})")
        return lat, lon

    except Exception as e:
        print("구글 지오코딩 예외:", e)
        return None, None


# 미세먼지 API에서 사용하는 sidoName 매핑
SIDONAME_MAP = {
    "서울특별시": "서울",
    "서울": "서울",
    "부산광역시": "부산",
    "부산": "부산",
    "대구광역시": "대구",
    "대구": "대구",
    "인천광역시": "인천",
    "인천": "인천",
    "광주광역시": "광주",
    "광주": "광주",
    "대전광역시": "대전",
    "대전": "대전",
    "울산광역시": "울산",
    "울산": "울산",
    "세종특별자치시": "세종",
    "세종": "세종",
    "경기도": "경기",
    "경기": "경기",
    "강원도": "강원",
    "강원특별자치도": "강원",
    "강원": "강원",
    "충청북도": "충북",
    "충북": "충북",
    "충청남도": "충남",
    "충남": "충남",
    "전라북도": "전북",
    "전북": "전북",
    "전라남도": "전남",
    "전남": "전남",
    "경상북도": "경북",
    "경북": "경북",
    "경상남도": "경남",
    "경남": "경남",
    "제주특별자치도": "제주",
    "제주": "제주",
}

# =========================
# 1. 메인 페이지 라우트 (/myschool)
# =========================
@app.route("/myschool")
def myschool():
    """
    https://mycute80.gabia.io/myschool
    에서 열릴 메인 페이지.
    templates/myschool.html 을 렌더링한다.
    """
    return render_template("myschool.html")


# =========================
# 2. NEIS 학교 검색 API 연동
# =========================
NEIS_API_KEY = "95d80c8d75ee42689ea9474122f2138a"
NEIS_BASE_URL = "https://open.neis.go.kr/hub"


def map_school_level(kind_name: str) -> str:
    """
    SCHUL_KND_SC_NM(초등학교/중학교/고등학교) 기준으로
    프론트에서 쓰는 레벨 값으로 매핑한다.
    - 초등학교 → "elementary"
    - 그 외(중/고) → 일단 "high" 로 묶음
    """
    if not kind_name:
        return "high"
    if "초등" in kind_name:
        return "elementary"
    # 중학교도 일단 high로 묶기
    return "high"


@app.route("/myschool/api/schools")
def search_schools():
    """
    학교명으로 NEIS 학교기본정보(schoolInfo) 조회해서
    프론트에서 쓰기 좋은 JSON으로 내려준다.

    프론트 예시:
    GET /myschool/api/schools?q=가락
    """
    # 그냥 strip 한 번이면 충분
    keyword = (request.args.get("q", "") or "").strip()

    if not keyword:
        return jsonify({"ok": False, "error": "NO_KEYWORD"}), 400

    params = {
        "KEY": NEIS_API_KEY,
        "Type": "json",
        "pIndex": 1,
        "pSize": 20,
        "SCHUL_NM": keyword,
    }

    try:
        res = requests.get(f"{NEIS_BASE_URL}/schoolInfo", params=params, timeout=5)
        res.raise_for_status()
    except Exception as e:
        print("NEIS 호출 오류:", e)
        return jsonify({"ok": False, "error": "NEIS_ERROR"}), 502

    try:
        data = res.json()
    except Exception as e:
        print("JSON 디코딩 오류:", e)
        return jsonify({"ok": False, "error": "INVALID_JSON"}), 500

    # NEIS 응답 형태:
    # {
    #   "schoolInfo": [
    #     { "head": ... },
    #     { "row": [ {...}, {...} ] }
    #   ]
    # }
    school_list = []
    try:
        info = data.get("schoolInfo", [])
        if len(info) >= 2 and "row" in info[1]:
            rows = info[1]["row"]
        else:
            rows = []

        for row in rows:
            name = row.get("SCHUL_NM")
            region = row.get("LCTN_SC_NM")            # 시/도 이름
            addr = row.get("ORG_RDNMA")               # 도로명 주소
            kind = row.get("SCHUL_KND_SC_NM")         # 초등학교/중학교/고등학교
            atpt_code = row.get("ATPT_OFCDC_SC_CODE") # 시도교육청 코드
            schul_code = row.get("SD_SCHUL_CODE")     # 표준학교코드

            school_list.append({
                "name": name,
                "region": region,
                "address": addr,
                "kind": kind,
                "eduOfficeCode": atpt_code,
                "schoolCode": schul_code,
                "level": map_school_level(kind),
            })

    except Exception as e:
        print("NEIS 응답 파싱 오류:", e)
        return jsonify({"ok": False, "error": "PARSE_ERROR"}), 500

    return jsonify({"ok": True, "results": school_list})


@app.route("/myschool/api/timetable")
def todays_timetable():
    """
    저장된 학교/학년/반 기준으로 특정 날짜의 시간표 조회.
    쿼리 파라미터:
      - edu   : ATPT_OFCDC_SC_CODE
      - code  : SD_SCHUL_CODE
      - grade : 학년
      - class : 반
      - level : "elementary" | "high"
      - date  : YYYYMMDD (옵션, 없으면 오늘)
    """
    edu = request.args.get("edu")
    code = request.args.get("code")
    grade = request.args.get("grade")
    klass = request.args.get("class")
    level = request.args.get("level", "high")

    if not (edu and code and grade and klass):
        return jsonify({"ok": False, "error": "MISSING_PARAM"}), 400

    # 오늘 날짜 기본값 (YYYYMMDD)
    today_str = datetime.now().strftime("%Y%m%d")
    query_date = request.args.get("date") or today_str

    # elementary 는 무조건 초등 시간표
    if level == "elementary":
        api_candidates = ["elsTimetable"]
    else:
        # high 레벨(중/고)일 때는 고등 → 안 나오면 중등으로 한 번 더 시도
        api_candidates = ["hisTimetable", "misTimetable"]

    timetable = []

    for api_name in api_candidates:
        params = {
            "KEY": NEIS_API_KEY,
            "Type": "json",
            "pIndex": 1,
            "pSize": 20,
            "ATPT_OFCDC_SC_CODE": edu,
            "SD_SCHUL_CODE": code,
            "ALL_TI_YMD": query_date,   # 🔹 여기! 오늘이 아니라 요청 날짜 사용
            "GRADE": grade,
            "CLASS_NM": klass,
        }

        try:
            r = requests.get(f"{NEIS_BASE_URL}/{api_name}", params=params, timeout=4)
            r.raise_for_status()
            data = r.json()
        except Exception as e:
            print(f"시간표 API 오류({api_name}):", e)
            continue

        rows = []
        try:
            info = data.get(api_name, [])
            if len(info) >= 2 and "row" in info[1]:
                rows = info[1]["row"]
        except Exception as e:
            print(f"시간표 응답 파싱 오류({api_name}):", e)
            continue

        for row in rows:
            period = row.get("PERIO")          # 교시
            subject = row.get("ITRT_CNTNT")    # 과목명
            if period and subject:
                try:
                    timetable.append({
                        "period": int(period),
                        "subject": subject
                    })
                except ValueError:
                    continue

        if timetable:
            # 한 API에서라도 데이터 나오면 더 이상 다른 후보 호출 안 함
            break

    timetable.sort(key=lambda x: x["period"])

    return jsonify({"ok": True, "timetable": timetable})

#급식api
@app.route("/myschool/api/meal")
def todays_meal():
    """
    저장된 학교 기준으로 특정 날짜의 급식 조회.
    쿼리 파라미터:
      - edu  : ATPT_OFCDC_SC_CODE
      - code : SD_SCHUL_CODE
      - date : YYYYMMDD (옵션, 없으면 오늘)
    """
    edu = request.args.get("edu")
    code = request.args.get("code")

    if not (edu and code):
        return jsonify({"ok": False, "error": "MISSING_PARAM"}), 400

    # 오늘 날짜 기본값 (YYYYMMDD)
    today_str = datetime.now().strftime("%Y%m%d")
    query_date = request.args.get("date") or today_str

    # 급식 API 엔드포인트: mealServiceDietInfo
    params = {
        "KEY": NEIS_API_KEY,
        "Type": "json",
        "pIndex": 1,
        "pSize": 100,
        "ATPT_OFCDC_SC_CODE": edu,
        "SD_SCHUL_CODE": code,
        "MLSV_YMD": query_date,   # 급식일자
        "MMEAL_SC_CODE": "2",     # 1=조식, 2=중식, 3=석식 (일단 중식 고정)
    }

    try:
        r = requests.get(f"{NEIS_BASE_URL}/mealServiceDietInfo", params=params, timeout=4)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        print("급식 API 오류:", e)
        return jsonify({"ok": False, "error": "NEIS_ERROR"}), 502

    rows = []
    try:
        info = data.get("mealServiceDietInfo", [])
        if len(info) >= 2 and "row" in info[1]:
            rows = info[1]["row"]
    except Exception as e:
        print("급식 응답 파싱 오류:", e)
        return jsonify({"ok": False, "error": "PARSE_ERROR"}), 500

    # NEIS는 날짜별/식사별로 한 row만 오는 경우가 대부분이지만
    # 혹시 여러 row가 올 수도 있으니 합쳐서 처리
    meals = []
    meal_name = None
    calorie = None
    nutrients = None

    for row in rows:
        dish_raw = row.get("DDISH_NM") or ""
        # DDISH_NM은 "메뉴1<br/>메뉴2<br/>..." 형태라 줄바꿈 기준으로 쪼갬
        # (html 태그 제거)
        dish_clean = (
            dish_raw.replace("<br/>", "\n")
            .replace("<br />", "\n")
            .replace("<br>", "\n")
        )
        parts = [p.strip() for p in dish_clean.split("\n") if p.strip()]
        meals.extend(parts)

        meal_name = meal_name or row.get("MMEAL_SC_NM")
        calorie = calorie or row.get("CAL_INFO")
        nutrients = nutrients or row.get("NTR_INFO")

    return jsonify({
        "ok": True,
        "date": query_date,
        "mealName": meal_name,
        "meals": meals,        # 🔹 프론트에서 쓸 메인 배열
        "calorie": calorie,
        "nutrients": nutrients,
    })

#날씨

# ---- 기상청 격자 변환 ----
def latlon_to_kma_grid(lat, lon):
    RE = 6371.00877
    GRID = 5.0
    SLAT1 = 30.0
    SLAT2 = 60.0
    OLON = 126.0
    OLAT = 38.0
    XO = 43
    YO = 136
    DEGRAD = math.pi / 180.0
    re = RE / GRID
    slat1 = SLAT1 * DEGRAD
    slat2 = SLAT2 * DEGRAD
    olon = OLON * DEGRAD
    olat = OLAT * DEGRAD
    sn = math.tan(math.pi * 0.25 + slat2 * 0.5) / math.tan(math.pi * 0.25 + slat1 * 0.5)
    sn = math.log(math.cos(slat1) / math.cos(slat2)) / math.log(sn)
    sf = math.tan(math.pi * 0.25 + slat1 * 0.5)
    sf = (sf ** sn) * math.cos(slat1) / sn
    ro = math.tan(math.pi * 0.25 + olat * 0.5)
    ro = re * sf / (ro ** sn)
    ra = math.tan(math.pi * 0.25 + lat * DEGRAD * 0.5)
    ra = re * sf / (ra ** sn)
    theta = lon * DEGRAD - olon
    if theta > math.pi: theta -= 2.0 * math.pi
    if theta < -math.pi: theta += 2.0 * math.pi
    theta *= sn
    x = ra * math.sin(theta) + XO
    y = ro - ra * math.cos(theta) + YO
    return int(x + 0.5), int(y + 0.5)

def summarize_weather(items):
    by_cat = {it.get("category"): it.get("obsrValue") for it in items}
    temp = by_cat.get("T1H")
    pty = by_cat.get("PTY")
    rn1 = by_cat.get("RN1")
    summary = "날씨 정보 없음"
    try: pty_i = int(float(pty)) if pty not in (None, "") else 0
    except: pty_i = 0
    try: rn1_f = float(rn1) if rn1 not in (None, "", "-") else 0.0
    except: rn1_f = 0.0

    if pty_i == 0:
        summary = "맑아요" if rn1_f == 0 else "약한 비가 와요"
    elif pty_i in (1, 4): summary = "비가 와요"
    elif pty_i in (2, 3, 5, 6): summary = "눈 또는 비/눈이 와요"

    return summary, temp


def summarize_dust(pm10_grade):
    mapping = {"1": "좋음", "2": "보통", "3": "나쁨", "4": "매우 나쁨"}
    return mapping.get(str(pm10_grade), "정보 없음")


@app.route("/myschool/api/weather")
def school_weather():

    region = (request.args.get("region") or "").strip()
    address = (request.args.get("addr") or "").strip()
    lat = request.args.get("lat", type=float)
    lon = request.args.get("lon", type=float)
    print("[/weather] req region=", region, "addr=", address, "lat/lon=", lat, lon)

    # ---- A) 주소 기반 지오코딩 ----
    if (lat is None or lon is None) and address:
        lat, lon = geocode_address(address)

    # ---- B) fallback ----
    if lat is None or lon is None:
        lat, lon = 37.5665, 126.9780  # 서울 시청
        print("[fallback 좌표] 서울 시청")

    nx, ny = latlon_to_kma_grid(lat, lon)

    # 선택 날짜 (YYYYMMDD)
    query_date = (request.args.get("date") or "").strip()
    today_str = datetime.now().strftime("%Y%m%d")

    # ----- 날짜 모드 판단 -----
    #  - TODAY  : 오늘 또는 date 미지정
    #  - FUTURE : 오늘 이후
    #  - PAST   : 오늘 이전
    mode = "TODAY"
    if query_date:
        if query_date > today_str:
            mode = "FUTURE"
        elif query_date < today_str:
            mode = "PAST"
        else:
            mode = "TODAY"
    else:
        query_date = today_str

    weather_summary = None
    temperature = None     # 숫자(현재 기온)
    temperature_text = None  # 문자열(예보용 최저~최고)
    weather_raw = None

    # =========================
    # 1) 오늘: 초단기실황
    # =========================
    if mode == "TODAY":
        now = datetime.now()
        base = now - timedelta(hours=1)
        base_date = base.strftime("%Y%m%d")
        base_time = base.strftime("%H") + "30"

        try:
            w_params = {
                "serviceKey": WEATHER_SERVICE_KEY,
                "pageNo": 1,
                "numOfRows": 60,
                "dataType": "JSON",
                "base_date": base_date,
                "base_time": base_time,
                "nx": nx,
                "ny": ny,
            }
            wr = requests.get(KMA_ULTRA_NCST_URL, params=w_params, timeout=5)
            wr.raise_for_status()
            wjson = wr.json()
            weather_raw = wjson
            items = (
                wjson.get("response", {}).get("body", {}).get("items", {}).get("item", [])
            )
            weather_summary, temperature = summarize_weather(items)
        except Exception as e:
            print("날씨 API 오류(초단기실황):", e)
            base_date = base.strftime("%Y%m%d")
            base_time = base.strftime("%H") + "30"

    # =========================
    # 2) 미래 날짜: 단기예보(getVilageFcst)
    # =========================
    elif mode == "FUTURE":
        now = datetime.now()
        base_date, base_time = get_kma_fcst_base(now)

        try:
            params = {
                "serviceKey": WEATHER_SERVICE_KEY,
                "pageNo": 1,
                "numOfRows": 1000,
                "dataType": "JSON",
                "base_date": base_date,
                "base_time": base_time,
                "nx": nx,
                "ny": ny,
            }
            resp = requests.get(KMA_VILAGE_FCST_URL, params=params, timeout=5)
            resp.raise_for_status()
            wjson = resp.json()
            weather_raw = wjson
            items = (
                wjson.get("response", {}).get("body", {}).get("items", {}).get("item", [])
            )

            summary, temp_text, extra = summarize_vilage_forecast_daily(items, query_date)
            weather_summary = summary
            temperature_text = temp_text

        except Exception as e:
            print("날씨 API 오류(단기예보):", e)
            base_date = base_date
            base_time = base_time

    # =========================
    # 3) 과거 날짜: 일단 안내 문구 + 구조만
    #    (나중에 별도 과거날씨 API 붙일 때 여기 확장)
    # =========================
    elif mode == "PAST":
        weather_summary = "과거 날짜의 상세 날씨는 아직 준비 중이에요. 추후 업데이트 예정입니다."
        temperature = None
        temperature_text = None
        base_date = query_date
        base_time = "0000"

    # ---- 미세먼지 (좌표 기반 측정소 + 시/도 평균 fallback) ----
    dust_summary = None
    dust_raw = None
    station_name = None

    # 1) 위경도 → 근접 측정소 → 측정소별 미세먼지
    try:
        if lat is not None and lon is not None:
            station_name, station_sido = get_nearby_airkorea_station(lat, lon)

        if station_name:
            grade, dust_raw = get_airkorea_dust_by_station(station_name)
            if grade is not None:
                dust_summary = summarize_dust(grade)
                print(f"[미세먼지] 측정소 기준 {station_name} grade={grade}")
    except Exception as e:
        print("미세먼지(측정소) 처리 오류:", e)

    # 2) 측정소 기반이 실패했을 때만, 기존 '시/도 평균'으로 fallback
    if dust_summary is None and region:
        try:
            sido = SIDONAME_MAP.get(region, region)
            d_params = {
                "serviceKey": WEATHER_SERVICE_KEY,
                "returnType": "json",
                "numOfRows": 100,
                "pageNo": 1,
                "sidoName": sido,
                "ver": "1.3",
            }
            print("▶ 미세먼지 시/도 평균 호출:", AIRKOREA_SIDO_DUST_URL, d_params)
            dr = requests.get(AIRKOREA_SIDO_DUST_URL, params=d_params, timeout=5)
            dr.raise_for_status()
            djson = dr.json()
            dust_raw = dust_raw or djson
            items = djson.get("response", {}).get("body", {}).get("items", [])
            if items:
                first = items[0]
                grade = first.get("pm10Grade") or first.get("pm10Grade1h")
                dust_summary = summarize_dust(grade)
        except Exception as e:
            print("미세먼지(시/도) API 오류:", e)

    return jsonify({
        "ok": True,
        "mode": mode,  # TODAY / FUTURE / PAST
        "weatherSummary": weather_summary or "날씨 정보를 가져오지 못했어요.",
        "temperature": float(temperature) if temperature not in (None, "") else None,
        "temperatureText": temperature_text,
        "dustSummary": dust_summary or "미세먼지 정보를 가져오지 못했어요.",
        "debug": {
            "lat": lat,
            "lon": lon,
            "base_date": base_date,
            "base_time": base_time,
            "weatherRaw": weather_raw,
            "dustRaw": dust_raw,
            "stationName": station_name,
            "date": query_date,
        }
    })


# ---- 위도/경도 → TM 좌표 (에어코리아용) ----
# WGS84(4326) → 중부원점 TM(2097)
_airkorea_transformer = Transformer.from_crs(
    "epsg:4326", "epsg:2097", always_xy=True
)

def get_nearby_airkorea_station(lat, lon):
    try:
        tm_x, tm_y = _airkorea_transformer.transform(lon, lat)
    except Exception as e:
        print("TM 좌표 변환 오류:", e)
        return None, None

    params = {
        "serviceKey": WEATHER_SERVICE_KEY,
        "returnType": "json",
        "tmX": tm_x,
        "tmY": tm_y,
        "ver": "1.1",
    }

    try:
        res = requests.get(AIRKOREA_NEARBY_STATION_URL, params=params, timeout=5)

        print("📡 [근접측정소 호출]", res.url)
        print("📡 status:", res.status_code)

        if res.status_code != 200:
            print("📡 raw text:", res.text)
            res.raise_for_status()

        try:
            data = res.json()
        except Exception as e:
            print("📡 JSON parse error:", e, " | raw:", res.text)
            return None, None

        items = data.get("response", {}).get("body", {}).get("items", [])
        if not items:
            print("📡 근접측정소 결과 없음:", data)
            return None, None

        items = sorted(items, key=lambda x: float(x.get("tm", 0)))
        first = items[0]
        station_name = first.get("stationName")
        sido_name = first.get("sidoName")
        print(f"[근접 측정소] {station_name} ({sido_name}), tm={first.get('tm')}")
        return station_name, sido_name

    except Exception as e:
        print("근접 측정소 API 오류:", type(e).__name__, e)
        return None, None



def get_airkorea_dust_by_station(station_name):
    """
    측정소 이름 기준으로 미세먼지 등급/원본 데이터를 가져온다.
    grade, raw_json 반환. 실패 시 (None, None).
    """
    params = {
        "serviceKey": WEATHER_SERVICE_KEY,
        "returnType": "json",
        "stationName": station_name,
        "dataTerm": "DAILY",
        "ver": "1.3",
    }

    try:
        res = requests.get(AIRKOREA_STATION_DUST_URL, params=params, timeout=5)
        res.raise_for_status()
        data = res.json()
        items = data.get("response", {}).get("body", {}).get("items", [])
        if not items:
            return None, None

        # 가장 최근 시간 데이터 하나만 사용
        latest = sorted(items, key=lambda x: x.get("dataTime", ""), reverse=True)[0]
        grade = latest.get("pm10Grade") or latest.get("pm10Grade1h")
        return grade, latest

    except Exception as e:
        print("측정소 미세먼지 API 오류:", e)
        return None, None

@app.route("/myschool/api/geocode")
def api_geocode():
    """
    주소 문자열을 받아서 위도/경도를 반환하는 간단한 API.
    GET /myschool/api/geocode?addr=서울시+송파구+...
    """
    addr = (request.args.get("addr") or "").strip()
    if not addr:
        return jsonify({"ok": False, "error": "NO_ADDRESS"}), 400

    lat, lon = geocode_address(addr)
    if lat is None or lon is None:
        return jsonify({"ok": False, "error": "GEOCODE_FAIL"}), 502

    return jsonify({"ok": True, "lat": lat, "lon": lon})

def get_kma_fcst_base(now: datetime):
    """
    단기예보(getVilageFcst)용 base_date/base_time 계산.
    기상청 권장 시간대에 맞춰 직전 발표 시간을 사용.
    """
    hour = now.hour
    base_date = now.date()

    # 기상청 단기예보 발표 시각: 02, 05, 08, 11, 14, 17, 20, 23
    if hour < 2:
        base_date = (now - timedelta(days=1)).date()
        base_time = "2300"
    elif hour < 5:
        base_time = "0200"
    elif hour < 8:
        base_time = "0500"
    elif hour < 11:
        base_time = "0800"
    elif hour < 14:
        base_time = "1100"
    elif hour < 17:
        base_time = "1400"
    elif hour < 20:
        base_time = "1700"
    elif hour < 23:
        base_time = "2000"
    else:
        base_time = "2300"

    base_date_str = base_date.strftime("%Y%m%d")
    return base_date_str, base_time


def summarize_vilage_forecast_daily(items, target_date: str):
    """
    getVilageFcst 응답 items 에서
    특정 날짜(target_date=YYYYMMDD) 기준으로
    - 하루 최저/최고기온
    - 대표적인 하늘 상태/강수 상태
    를 뽑아서 (summary_str, temp_text, extra_info_dict) 반환.
    """
    # 해당 날짜만 필터링
    day_items = [it for it in items if it.get("fcstDate") == target_date]

    if not day_items:
        return "해당 날짜의 예보를 찾지 못했어요.", None, {}

    # 3시간 기온(TMP)을 기반으로 min/max 계산
    temps = []
    for it in day_items:
        if it.get("category") == "TMP":
            try:
                temps.append(float(it.get("fcstValue")))
            except:
                pass

    tmin = min(temps) if temps else None
    tmax = max(temps) if temps else None

    # 대표 시간대는 12시(정오) 우선
    target_time = "1200"
    sky_mid = None
    pty_mid = None

    for it in day_items:
        if it.get("fcstTime") == target_time:
            if it.get("category") == "SKY":
                sky_mid = it.get("fcstValue")
            elif it.get("category") == "PTY":
                pty_mid = it.get("fcstValue")

    # 정오 값이 없다면 첫번째 SKY/PTY 사용
    if sky_mid is None:
        for it in day_items:
            if it.get("category") == "SKY":
                sky_mid = it.get("fcstValue")
                break
    if pty_mid is None:
        for it in day_items:
            if it.get("category") == "PTY":
                pty_mid = it.get("fcstValue")
                break

    # 코드 → 한글 설명
    def sky_text(code):
        code = str(code) if code is not None else ""
        if code == "1":
            return "맑을 예정이에요"
        elif code == "3":
            return "구름이 많은 날이에요"
        elif code == "4":
            return "흐린 날이에요"
        return "하늘 상태 정보가 부족해요"

    def pty_text(code):
        code = str(code) if code is not None else "0"
        if code == "0":
            return None
        elif code in ("1", "4"):
            return "비가 올 예정이에요"
        elif code in ("2", "3", "5", "6", "7"):
            return "눈 또는 비/눈이 올 예정이에요"
        return "강수 정보가 부족해요"

    sky_desc = sky_text(sky_mid)
    pty_desc = pty_text(pty_mid)

    # 요약 문장 조합
    if pty_desc:
        main_summary = pty_desc
    else:
        main_summary = sky_desc

    # 온도 문장
    if tmin is not None and tmax is not None:
        temp_text = f"{tmin:.1f}~{tmax:.1f}℃"
        temp_sentence = f"기온은 약 {temp_text} 정도예요."
    elif tmax is not None:
        temp_text = f"{tmax:.1f}℃"
        temp_sentence = f"기온은 약 {temp_text} 정도예요."
    else:
        temp_text = None
        temp_sentence = "기온 정보가 충분하지 않아요."

    summary = main_summary

    extra = {
        "minTemp": tmin,
        "maxTemp": tmax,
        "skyCode": sky_mid,
        "ptyCode": pty_mid,
    }
    return summary, temp_text, extra

#odsay대중교통 길찾기

def summarize_odsay_path(path: dict):
    """
    ODsay 대중교통 길찾기 결과의 path 하나를 받아서
    (총 소요시간(분), "도보 → 3317번 버스 → 지하철 3호선" 같은 요약문) 반환.
    """
    info = path.get("info", {})
    total_time = info.get("totalTime")  # 분 단위

    legs = []
    for sp in path.get("subPath", []):
        t = sp.get("trafficType")  # 1:지하철, 2:버스, 3:도보 :contentReference[oaicite:2]{index=2}

        # 도보
        if t == 3:
            legs.append("도보")

        # 버스
        elif t == 2:
            lanes = sp.get("lane") or []
            label = "버스"
            if lanes:
                # busNo: 버스 번호 필드 :contentReference[oaicite:3]{index=3}
                bus_no = lanes[0].get("busNo") or lanes[0].get("busNoStr")
                if bus_no:
                    label = f"{bus_no}번 버스"
            legs.append(label)

        # 지하철
        elif t == 1:
            lanes = sp.get("lane") or []
            label = "지하철"
            if lanes:
                # name: 노선 이름 (예: 3호선, 분당선 등)
                name = lanes[0].get("name") or lanes[0].get("subwayName")
                if name:
                    label = f"지하철 {name}"
            legs.append(label)

    summary = " → ".join(legs) if legs else None
    return total_time, summary

@app.route("/myschool/api/transit")
def api_transit():
    """
    현재 위치(ulat, ulon) → 학교 위치(slat, slon)까지
    ODsay 대중교통 길찾기 API로 가장 빠른 경로를 찾고,
    요약된 정보(총 소요시간, 경로 텍스트)를 반환.

    GET /myschool/api/transit?ulat=37.5&ulon=127.0&slat=37.4&slon=127.1
    """
    try:
        ulat = float(request.args.get("ulat", ""))
        ulon = float(request.args.get("ulon", ""))
        slat = float(request.args.get("slat", ""))
        slon = float(request.args.get("slon", ""))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "BAD_PARAMS"}), 400

    # 좌표가 0,0 이런 이상한 값이면 방어
    if not (-90 <= ulat <= 90 and -180 <= ulon <= 180 and
            -90 <= slat <= 90 and -180 <= slon <= 180):
        return jsonify({"ok": False, "error": "INVALID_COORDS"}), 400

    try:
        params = {
            "apiKey": ODSAY_API_KEY,
            "SX": ulon,   # ODsay는 X = 경도, Y = 위도 :contentReference[oaicite:4]{index=4}
            "SY": ulat,
            "EX": slon,
            "EY": slat,
            "OPT": 0,        # 0: 최단 (기본값)
            "SearchType": 0  # 0: 도시내 이동
        }
        r = requests.get(ODSAY_SEARCH_PATH_URL, params=params, timeout=5)
        r.raise_for_status()
        data = r.json()

        # 에러 포맷 처리
        if "error" in data:
            err = data.get("error") or {}
            print("ODsay API error:", err)

            code_str = str(err.get("code"))
            # 출·도착지가 700m 이내인 경우: 도보가 가장 빠른 상황
            if code_str == "-98":
                # 우리 쪽 좌표(ulat, ulon, slat, slon)는 이미 위에서 파싱되어 있음
                dist_km = haversine_km(ulat, ulon, slat, slon)
                dist_m = dist_km * 1000.0

                # 분당 80m(시속 약 4.8km) 걷는다고 가정
                if dist_m <= 0:
                    walk_min = 1
                else:
                    walk_speed = 50.0   # 초등 저학년 분당 50m
                    walk_min = int(round(dist_m / walk_speed))

                    # 최소 안전 보정 + 신호 대기 패널티
                    walk_min += 5       # 신호/횡단/학교 진입 대기

                    if walk_min < 7:
                        walk_min = 7

                    return jsonify({
                        "ok": True,
                        "totalTime": walk_min,
                        "summary": "걸어가는게 가장 빨라요."
                    })

            # 그 외 에러는 그대로 에러 처리
            return jsonify({"ok": False, "error": "ODSAY_ERROR"}), 502

        result = data.get("result") or {}
        paths = result.get("path") or []
        if not paths:
            return jsonify({"ok": False, "error": "NO_ROUTE"}), 200

        best = paths[0]  # ODsay가 기본 정렬해주는 최상위 경로
        total_time, summary = summarize_odsay_path(best)

        return jsonify({
            "ok": True,
            "totalTime": total_time,
            "summary": summary,
        })

    except Exception as e:
        print("ODsay 대중교통 길찾기 API 오류:", e)
        return jsonify({"ok": False, "error": "SERVER_ERROR"}), 500
    
def haversine_km(lat1, lon1, lat2, lon2):
    """
    두 좌표(위도/경도) 사이의 대략적인 거리(km)를 반환.
    """
    R = 6371.0  # 지구 반지름 (km)
    rad = math.radians

    dlat = rad(lat2 - lat1)
    dlon = rad(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2 +
         math.cos(rad(lat1)) * math.cos(rad(lat2)) * math.sin(dlon / 2) ** 2)
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c


# ======================
# RSS FEEDS
# ======================
NEWS_FEEDS = [
    # ==== 동아일보 (기존 그대로 사용) ====
    {"source": "donga", "topic": "science",       "url": "https://rss.donga.com/science.xml"},
    {"source": "donga", "topic": "culture",       "url": "https://rss.donga.com/culture.xml"},
    {"source": "donga", "topic": "sports",        "url": "https://rss.donga.com/sports.xml"},
    {"source": "donga", "topic": "life",          "url": "https://rss.donga.com/lifeinfo.xml"},
    {"source": "donga", "topic": "travel",        "url": "https://rss.donga.com/travel.xml"},
    {"source": "donga", "topic": "economy",       "url": "https://rss.donga.com/economy.xml"},
    {"source": "donga", "topic": "society",       "url": "https://rss.donga.com/national.xml"},
    {"source": "donga", "topic": "politics",      "url": "https://rss.donga.com/politics.xml"},
    {"source": "donga", "topic": "international", "url": "https://rss.donga.com/international.xml"},

    # ==== 한국경제 (새 feed 주소) ====
    {"source": "hankyung", "topic": "economy",       "url": "https://www.hankyung.com/feed/economy"},
    {"source": "hankyung", "topic": "it",           "url": "https://www.hankyung.com/feed/it"},
    {"source": "hankyung", "topic": "international","url": "https://www.hankyung.com/feed/international"},
    {"source": "hankyung", "topic": "society",      "url": "https://www.hankyung.com/feed/society"},
    {"source": "hankyung", "topic": "life",         "url": "https://www.hankyung.com/feed/life"},

    # ==== 연합뉴스 (새 주소) ====
    {"source": "yonhap", "topic": "politics",  "url": "http://www.yonhapnewstv.co.kr/category/news/politics/feed/"},
    {"source": "yonhap", "topic": "economy",   "url": "http://www.yonhapnewstv.co.kr/category/news/economy/feed/"},
    {"source": "yonhap", "topic": "society",   "url": "http://www.yonhapnewstv.co.kr/category/news/society/feed/"},
    {"source": "yonhap", "topic": "world",     "url": "http://www.yonhapnewstv.co.kr/category/news/international/feed/"},
    {"source": "yonhap", "topic": "culture",   "url": "http://www.yonhapnewstv.co.kr/category/news/culture/feed/"},
    {"source": "yonhap", "topic": "sports",    "url": "http://www.yonhapnewstv.co.kr/category/news/sports/feed/"},
    {"source": "yonhap", "topic": "weather",   "url": "http://www.yonhapnewstv.co.kr/category/news/weather/feed/"},

    # ==== 조선일보 / 조선Biz ====
    {"source": "chosun", "topic": "society",       "url": "https://www.chosun.com/arc/outboundfeeds/rss/?outputType=xml"},
    {"source": "chosunbiz", "topic": "economy", "url": "https://biz.chosun.com/arc/outboundfeeds/rss/?outputType=xml"},
]

# ======================
# TOPIC GROUP
# ======================
SOFT_TOPICS = {
    "science","it","culture","sports","life","travel","health","education",
}

HARD_TOPICS = {
    "politics","economy","society","international","business","policy",
}

# ======================
# KEYWORDS
# ======================
ELEMENTARY_POSITIVE = [
    "동물","강아지","고양이","판다","곰","코끼리","새","물고기",
    "공룡","숲","바다","환경","지구",
    "우주","행성","별","로켓","우주선","로봇","발명","실험",
    "과학자","연구원",
    "초등학생","초등학교","어린이","아이들","학생","학교","교실",
    "선생님","체험학습","수학여행","캠프",
    "게임","만화","애니메이션","영화","그림","공연",
    "축구","야구","농구","배구","올림픽","월드컵",
    "안전","교통안전","건강","운동","간식","음식","요리",
]

ELEMENTARY_NEGATIVE = [
    "살인","살해","사망","시신","사체",
    "성폭력","성폭행","성범죄","강간",
    "테러","총격","총기","폭발",
    "전쟁","참사","붕괴",
]

HIGH_POSITIVE = [
    "정책","법안","개정","개편","복지","노동","환경","기후변화",
    "경제","금리","물가","실업","채용","취업","진로","직업",
    "직무","스타트업","창업","창업가",
    "대학","입시","수능","학과","전공","장학금",
    "인공지능","AI","반도체","우주","위성","로켓","신기술",
    "에너지","원자력","태양광","풍력",
    "선거","대선","총선","외교","협정","분쟁","난민",
]

HIGH_NEGATIVE = [
    "성폭력","성폭행","강간","아동 성범죄",
    "시신","사체",
]

# ======================
# SCORING LOGIC
# ======================
def score_elementary(a):
    text = (a["title"] + " " + a.get("summary",""))
    topic = a["topic"]
    score = 0

    if topic in SOFT_TOPICS:
        score += 3
    elif topic in HARD_TOPICS:
        score -= 2

    for kw in ELEMENTARY_POSITIVE:
        if kw in text:
            score += 2

    for kw in ELEMENTARY_NEGATIVE:
        if kw in text:
            return -999

    return score


def score_high(a):
    text = (a["title"] + " " + a.get("summary",""))
    topic = a["topic"]
    score = 0

    if topic in HARD_TOPICS:
        score += 3
    elif topic in SOFT_TOPICS:
        score += 2

    for kw in HIGH_POSITIVE:
        if kw in text:
            score += 2

    for kw in HIGH_NEGATIVE:
        if kw in text:
            return -999

    return score

# ======================
# LINK 기반 topic 보정
# ======================
def classify_topic_from_link(source: str, default_topic: str, link: str) -> str:
    """
    chosun / chosunbiz 기사에 대해서는 link 경로를 보고
    topic을 좀 더 세분화해서 지정한다.
    그 외 source는 기본 topic 그대로 사용.
    """
    try:
        path = urlparse(link).path  # 예: "/culture-life/culture_general/2026/01/11/..."
    except Exception:
        return default_topic

    # 조선일보
    if source == "chosun":
        if "/culture-life/" in path or "/entertainments/" in path:
            return "culture"
        if "/sports/" in path:
            return "sports"
        if "/science/" in path or "/it-science/" in path:
            return "science"
        if "/international/" in path or "/world/" in path:
            return "international"
        if "/economy/" in path or "/money/" in path:
            return "economy"
        if "/life/" in path or "/living/" in path:
            return "life"
        # 그 외는 사회/시사로 취급
        return "society"

    # 조선Biz
    if source == "chosunbiz":
        if "/industry/" in path or "/company/" in path:
            return "business"
        if "/stock/" in path or "/market/" in path or "/finance/" in path:
            return "economy"
        return "economy"

    # 다른 언론사는 feed에 지정된 topic 사용
    return default_topic

# ======================
# RSS PARSER
# ======================
def parse_rss(feed, timeout=4):
    url = feed["url"]
    source = feed["source"]
    default_topic = feed["topic"]

    print(f"[NEWS] RSS 요청 시작: source={source}, topic={default_topic}, url={url}")

    # 1) HTTP 요청 단계
    try:
        r = requests.get(url, timeout=timeout)
    except Exception as e:
        print(f"[NEWS][ERROR] RSS 요청 실패 (네트워크/타임아웃): {url} - {repr(e)}")
        return []

    # 2) 상태코드 체크
    if not r.ok:
        print(f"[NEWS][ERROR] RSS 응답 상태코드 오류: {url} - status={r.status_code}")
        return []

    # 3) XML 파싱 단계
    try:
        root = ET.fromstring(r.content)
    except Exception as e:
        print(f"[NEWS][ERROR] RSS XML 파싱 실패: {url} - {repr(e)}")
        preview = r.text[:200].replace("\n", " ")
        print(f"[NEWS][DEBUG] 응답 앞부분: {preview}")
        return []

    items = root.findall(".//item")
    print(f"[NEWS] RSS 파싱 성공: source={source}, topic={default_topic}, url={url}, item_count={len(items)}")

    out = []
    for it in items:
        t = (it.findtext("title") or "").strip()
        d = (it.findtext("description") or "").strip()
        l = (it.findtext("link") or "").strip()
        p = it.findtext("pubDate")

        dt = None
        if p:
            try:
                dt = datetime.strptime(p[:25], "%a, %d %b %Y %H:%M:%S")
            except Exception:
                dt = None

        if not t or not l:
            continue

        # 🔹 기사별 topic 재분류 (chosun / chosunbiz에 대해서만 의미 있음)
        article_topic = classify_topic_from_link(source, default_topic, l)

        out.append({
            "title": t,
            "summary": d,
            "link": l,
            "source": source,
            "topic": article_topic,
            "pub_date": dt,
        })

    return out


# ======================
# FILTER & SORT
# ======================
def debug_count_by_source(articles):
    counts = {}
    for a in articles:
        src = a.get("source", "unknown")
        counts[src] = counts.get(src, 0) + 1
    print("[NEWS] source별 기사 수:", counts)

def debug_count_by_topic(articles):
    counts = {}
    for a in articles:
        tp = a.get("topic", "unknown")
        counts[tp] = counts.get(tp, 0) + 1
    print("[NEWS] topic별 기사 수:", counts)
    
def debug_count_by_source_topic(articles):
    table = {}
    for a in articles:
        src = a.get("source", "unknown")
        tp  = a.get("topic", "unknown")

        if src not in table:
            table[src] = {}

        table[src][tp] = table[src].get(tp, 0) + 1

    print("[NEWS] 언론별 topic 분포:")
    for src, mp in table.items():
        print(f"  {src}: {mp}")


def filter_rank(level, limit=20, fresh_days=3):
    now = datetime.now()
    min_date = now - timedelta(days=fresh_days)

    arts = []
    for feed in NEWS_FEEDS:
        arts.extend(parse_rss(feed))

    debug_count_by_source(arts)
    debug_count_by_topic(arts)
    debug_count_by_source_topic(arts)

    scored = []
    for a in arts:
        pd = a["pub_date"]
        if pd and pd < min_date:
            continue

        if level == "elementary":
            s = score_elementary(a)
            # 정치/국제는 점수가 꽤 높지 않으면 제외
            if a["topic"] in {"politics", "international"} and s < 5:
                continue
            if s <= 0:
                continue
        else:
            s = score_high(a)
            if s <= 0:
                continue

        scored.append((s, a))

    # 🔹 topic(카테고리)별로 최고 점수 기사만 남기기
    best_by_topic = {}
    for s, a in scored:
        tp = a["topic"]
        # 아직 없거나, 이번 기사가 더 높은 점수면 교체
        prev = best_by_topic.get(tp)
        if prev is None:
            best_by_topic[tp] = (s, a)
        else:
            prev_s, prev_a = prev
            # 점수 우선, 점수 같으면 pub_date 최신 기준
            prev_date = prev_a["pub_date"] or datetime.min
            cur_date = a["pub_date"] or datetime.min
            if (s > prev_s) or (s == prev_s and cur_date > prev_date):
                best_by_topic[tp] = (s, a)

    # 🔹 topic별 1등들 리스트에서 다시 상위 limit개만 선택
    winners = sorted(
        best_by_topic.values(),
        key=lambda x: (x[0], x[1]["pub_date"] or datetime.min),
        reverse=True
    )

    return [a for s, a in winners[:limit]]

# ======================
# ROUTE
# ======================
@app.route("/myschool/api/news")
def api_news():
    level = request.args.get("level","").lower()
    if level not in {"elementary","high"}:
        return jsonify({"ok":False,"error":"INVALID_LEVEL"}), 400

    try:
        limit = int(request.args.get("limit","20"))
    except:
        limit = 20
    limit = max(1, min(limit, 50))

    try:
        days = int(request.args.get("days","3"))
    except:
        days = 3
    days = max(1, min(days, 14))

    selected = filter_rank(level, limit=limit, fresh_days=days)

    def ser(a):
        return {
            "title": a["title"],
            "summary": a["summary"],
            "link": a["link"],
            "source": a["source"],
            "topic": a["topic"],
            "pub_date": a["pub_date"].isoformat() if a["pub_date"] else None,
        }

    return jsonify({
        "ok": True,
        "level": level,
        "count": len(selected),
        "articles": [ser(x) for x in selected]
    })

# 학사일정 API
@app.route("/myschool/api/schedule")
def school_schedule():
    """
    저장된 학교 기준으로 특정 기간의 학사일정 조회.
    쿼리 파라미터:
      - edu  : ATPT_OFCDC_SC_CODE
      - code : SD_SCHUL_CODE
      - from : YYYYMMDD (옵션, 없으면 오늘)
      - to   : YYYYMMDD (옵션, 없으면 from ~ +30일)
    """
    edu = request.args.get("edu")
    code = request.args.get("code")

    if not (edu and code):
        return jsonify({"ok": False, "error": "MISSING_PARAM"}), 400

    # 오늘 기준 기본값
    today = datetime.now().date()

    def parse_ymd(s):
        if not s:
            return None
        try:
            return datetime.strptime(s, "%Y%m%d").date()
        except Exception:
            return None

    start = parse_ymd(request.args.get("from")) or today
    end = parse_ymd(request.args.get("to"))
    if not end:
        end = start + timedelta(days=30)
    if end < start:
        end = start

    params = {
        "KEY": NEIS_API_KEY,
        "Type": "json",
        "pIndex": 1,
        "pSize": 365,
        "ATPT_OFCDC_SC_CODE": edu,
        "SD_SCHUL_CODE": code,
        "AA_FROM_YMD": start.strftime("%Y%m%d"),
        "AA_TO_YMD": end.strftime("%Y%m%d"),
    }

    try:
        r = requests.get(f"{NEIS_BASE_URL}/SchoolSchedule", params=params, timeout=5)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        print("학사일정 API 오류:", e)
        return jsonify({"ok": False, "error": "NEIS_ERROR"}), 502

    events = []
    try:
        info = data.get("SchoolSchedule", [])
        rows = []
        if len(info) >= 2 and "row" in info[1]:
            rows = info[1]["row"]

        for row in rows:
            date = row.get("AA_YMD")
            name = row.get("EVENT_NM")
            # EVENT_CNTNT 없으면 EVENT_CN도 한 번 더 보면서 fallback
            detail = (row.get("EVENT_CNTNT") or row.get("EVENT_CN") or "").strip()
            target = (row.get("GRADE") or "").strip()

            if not (date and name):
                continue

            events.append(
                {
                    "date": date,      # YYYYMMDD
                    "name": name,      # 행사명
                    "detail": detail,  # 행사 내용(있으면)
                    "target": target,  # 대상 학년 등(있으면)
                }
            )
    except Exception as e:
        print("학사일정 응답 파싱 오류:", e)
        return jsonify({"ok": False, "error": "PARSE_ERROR"}), 500

    events.sort(key=lambda x: x["date"])

    return jsonify(
        {
            "ok": True,
            "from": start.strftime("%Y%m%d"),
            "to": end.strftime("%Y%m%d"),
            "events": events,
        }
    )


if __name__ == "__main__":
    # TFY 운영에서는 기본 OFF (원할 때만 ON)
    if os.getenv("ENABLE_UPLOAD_TMP_CLEANUP") == "1":
        cleanup_thread = threading.Thread(target=cleanup_upload_tmp, daemon=False)
        cleanup_thread.start()

    app.run(host="0.0.0.0", port=8080)

