import os
import math
import uuid
import asyncio
import requests
from flask import Flask, request, jsonify, send_from_directory
import edge_tts

try:
    import speech_recognition as sr
    STT_AVAILABLE = True
except Exception:
    STT_AVAILABLE = False

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AUDIO_DIR = os.path.join(BASE_DIR, "audio_replies")
UPLOADS_DIR = os.path.join(BASE_DIR, "voice_uploads")
os.makedirs(AUDIO_DIR, exist_ok=True)
os.makedirs(UPLOADS_DIR, exist_ok=True)

VOICE = "ar-EG-SalmaNeural"
USER_AGENT = "SmartCaneAssistant/1.0 (Egypt Navigation)"

# إعدادات WhatsApp Cloud API الرسمية من Meta (بدل CallMeBot)
WA_PHONE_NUMBER_ID = os.environ.get("WA_PHONE_NUMBER_ID", "").strip()
WA_ACCESS_TOKEN = os.environ.get("WA_ACCESS_TOKEN", "").strip()

METRO_STATIONS = [
    {"name": "محطة مترو الشهداء (رمسيس)", "line": "الخط الأول والثاني", "lat": 30.0617, "lon": 31.2463},
    {"name": "محطة مترو العتبة", "line": "الخط الثاني والثالث", "lat": 30.0525, "lon": 31.2468},
    {"name": "محطة مترو السادات (التحرير)", "line": "الخط الأول والثاني", "lat": 30.0444, "lon": 31.2357},
    {"name": "محطة مترو العباسية", "line": "الخط الثالث", "lat": 30.0724, "lon": 31.2815},
    {"name": "محطة مترو عدلي منصور", "line": "الخط الثالث والقطار الكهربائي LRT", "lat": 30.1456, "lon": 31.4215},
    {"name": "محطة مترو جامعة القاهرة", "line": "الخط الثاني", "lat": 30.0261, "lon": 31.2011},
    {"name": "محطة مترو حلوان", "line": "الخط الأول", "lat": 29.8489, "lon": 31.3342},
]


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 2)


def compass_direction(lat1, lon1, lat2, lon2):
    dlon = math.radians(lon2 - lon1)
    y = math.sin(dlon) * math.cos(math.radians(lat2))
    x = (
        math.cos(math.radians(lat1)) * math.sin(math.radians(lat2))
        - math.sin(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.cos(dlon)
    )
    bearing = (math.degrees(math.atan2(y, x)) + 360) % 360
    dirs = [
        "الشمال", "الشمال الشرقي", "الشرق", "الجنوب الشرقي",
        "الجنوب", "الجنوب الغربي", "الغرب", "الشمال الغربي"
    ]
    return dirs[int((bearing + 22.5) // 45) % 8]


def geocode_place_in_egypt(destination):
    query = f"{destination}, مصر"
    url = "https://nominatim.openstreetmap.org/search"
    params = {
        "q": query,
        "format": "json",
        "limit": 1,
        "countrycodes": "eg",
        "accept-language": "ar",
    }
    headers = {"User-Agent": USER_AGENT}
    resp = requests.get(url, params=params, headers=headers, timeout=10)
    resp.raise_for_status()
    results = resp.json()
    if not results:
        return None
    item = results[0]
    return {
        "display_name": item.get("display_name", destination),
        "lat": float(item["lat"]),
        "lon": float(item["lon"]),
    }


def get_osrm_route(lat1, lon1, lat2, lon2):
    url = f"http://router.project-osrm.org/route/v1/driving/{lon1},{lat1};{lon2},{lat2}"
    params = {"overview": "false"}
    headers = {"User-Agent": USER_AGENT}
    resp = requests.get(url, params=params, headers=headers, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    routes = data.get("routes") or []
    if not routes:
        return None
    dist_km = round(routes[0]["distance"] / 1000.0, 1)
    duration_min = max(1, round(routes[0]["duration"] / 60.0))
    return {"distance_km": dist_km, "duration_min": duration_min}


def nearest_metro(lat, lon):
    best = None
    best_dist = 999999.0
    for st in METRO_STATIONS:
        d = haversine_km(lat, lon, st["lat"], st["lon"])
        if d < best_dist:
            best_dist = d
            best = dict(st, distance_km=d)
    return best


def suggest_transportation(origin_lat, origin_lon, dest_lat, dest_lon, distance_km):
    near_origin = nearest_metro(origin_lat, origin_lon)
    near_dest = nearest_metro(dest_lat, dest_lon)

    suggestions = []
    if distance_km <= 1.2:
        suggestions.append(
            f"المسافة قريبة حوالي {distance_km} كيلومتر، ويمكن التحرك مشيًا بحذر عبر الممرات الآمنة أو استخدام وسيلة نقل قريبة."
        )
    else:
        suggestions.append(
            f"المسافة تبعد حوالي {distance_km} كيلومتر في اتجاه {compass_direction(origin_lat, origin_lon, dest_lat, dest_lon)}."
        )
        if near_origin and near_origin["distance_km"] <= 6.0:
            line_hint = f" ({near_dest['line']})" if near_dest and near_dest["distance_km"] <= 6.0 else ""
            dest_station_hint = (
                f" والنزول قرب {near_dest['name']}"
                if near_dest and near_dest["distance_km"] <= 6.0
                else ""
            )
            suggestions.append(
                f"يمكنك التوجه لأقرب محطة مترو وهي {near_origin['name']}{line_hint}{dest_station_hint}، ثم إكمال باقي المسافة بميكروباص أو أتوبيس أو سيارة."
            )
        suggestions.append(
            "كما تتوفر الميكروباصات وأتوبيسات النقل العام المتجهة نحو المنطقة حسب المحاور الرئيسية المؤدية للوجهة."
        )

    return " ".join(suggestions)


def build_full_navigation_guidance(lat, lon, destination):
    clean_dest = (destination or "").strip()
    origin_maps = f"https://maps.google.com/?q={lat},{lon}"

    try:
        place = geocode_place_in_egypt(clean_dest)
    except Exception:
        place = None

    if not place:
        text = (
            f"أنت الآن عند إحداثيات خط عرض {lat} وخط طول {lon}. "
            f"حاولت تحديد مكان {clean_dest} داخل مصر، ولم أتمكن من العثور على إحداثيات دقيقة له الآن. "
            f"يرجى توضيح اسم المنطقة أو المحافظة في مصر بشكل أوضح، ويمكنك مشاركة موقعك الحالي عبر الرابط {origin_maps}."
        )
        return text, {"destination": clean_dest, "found": False}

    dest_lat = place["lat"]
    dest_lon = place["lon"]
    dest_full_name = place["display_name"]
    dest_maps = f"https://maps.google.com/?q={dest_lat},{dest_lon}"

    straight_km = haversine_km(lat, lon, dest_lat, dest_lon)
    direction = compass_direction(lat, lon, dest_lat, dest_lon)

    try:
        route_info = get_osrm_route(lat, lon, dest_lat, dest_lon)
    except Exception:
        route_info = None

    dist_km = route_info["distance_km"] if route_info else straight_km
    duration_min = route_info["duration_min"] if route_info else max(1, round((dist_km / 30.0) * 60))

    transport_advice = suggest_transportation(lat, lon, dest_lat, dest_lon, dist_km)

    guidance_text = (
        f"الوجهة المطلوبة هي {clean_dest} في مصر. "
        f"موقع المكان على الخريطة: {dest_full_name}. "
        f"أنت الآن عند خط عرض {lat} وخط طول {lon}، والمكان يقع في اتجاه {direction} على بُعد حوالي {dist_km} كيلومتر، "
        f"وزمن الوصول التقديري بالسيارة أو المواصلات حوالي {duration_min} دقيقة. "
        f"المواصلات المقترحة: {transport_advice} "
        f"خلي بالك من الطريق واتبع الإرشادات الصوتية والآمنة أثناء الحركة."
    )

    meta = {
        "destination": clean_dest,
        "found": True,
        "place_name": dest_full_name,
        "dest_lat": dest_lat,
        "dest_lon": dest_lon,
        "distance_km": dist_km,
        "direction": direction,
        "estimated_minutes": duration_min,
        "origin_maps_link": origin_maps,
        "destination_maps_link": dest_maps,
    }
    return guidance_text, meta


async def _save_edge_audio(text, filepath, voice=VOICE):
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    communicate = edge_tts.Communicate(text=text, voice=voice, proxy=proxy)
    await communicate.save(filepath)


def text_to_arabic_audio(text, voice=VOICE):
    filename = f"{uuid.uuid4().hex}.mp3"
    filepath = os.path.join(AUDIO_DIR, filename)
    asyncio.run(_save_edge_audio(text, filepath, voice=voice))
    return filename


def speech_file_to_arabic_text(audio_path):
    if not STT_AVAILABLE:
        raise RuntimeError("SpeechRecognition library is not installed on the server.")
    recognizer = sr.Recognizer()
    with sr.AudioFile(audio_path) as source:
        audio_data = recognizer.record(source)
    return recognizer.recognize_google(audio_data, language="ar-EG")


def send_whatsapp_cloud_api(to_phone, message_text):
    clean_phone = (to_phone or "").replace("+", "").replace(" ", "").strip()
    if not clean_phone:
        return {"sent": False, "provider": "meta_whatsapp_cloud", "reason": "missing_family_contact"}
    if not (WA_PHONE_NUMBER_ID and WA_ACCESS_TOKEN):
        return {
            "sent": False,
            "provider": "meta_whatsapp_cloud",
            "reason": "set_WA_PHONE_NUMBER_ID_and_WA_ACCESS_TOKEN",
        }

    url = f"https://graph.facebook.com/v20.0/{WA_PHONE_NUMBER_ID}/messages"
    headers = {
        "Authorization": f"Bearer {WA_ACCESS_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "messaging_product": "whatsapp",
        "to": clean_phone,
        "type": "text",
        "text": {"body": message_text},
    }
    resp = requests.post(url, json=payload, headers=headers, timeout=15)
    return {
        "sent": resp.status_code in (200, 201),
        "provider": "meta_whatsapp_cloud",
        "status_code": resp.status_code,
        "response": resp.text[:250],
    }


@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "status": "running",
        "service": "Smart Cane Full Backend (GPS + Egypt Routing + Transport + WhatsApp Alert + STT + Edge TTS)",
        "voice": VOICE,
        "stt_ready": STT_AVAILABLE,
        "whatsapp_cloud_configured": bool(WA_PHONE_NUMBER_ID and WA_ACCESS_TOKEN),
    })


@app.route("/navigate", methods=["POST"])
def navigate():
    data = request.get_json(force=True) or {}
    lat = data.get("lat")
    lon = data.get("lon")
    destination = (data.get("destination") or "").strip()

    if lat is None or lon is None or not destination:
        return jsonify({"error": "lat, lon, and destination are required"}), 400

    try:
        lat_f = float(lat)
        lon_f = float(lon)
        guidance_text, meta = build_full_navigation_guidance(lat_f, lon_f, destination)
        audio_file = text_to_arabic_audio(guidance_text)
        audio_url = request.host_url.rstrip("/") + f"/audio/{audio_file}"

        return jsonify({
            "instructions": guidance_text,
            "audio_url": audio_url,
            "details": meta,
        })
    except Exception as e:
        return jsonify({"error": f"Navigation error: {str(e)}"}), 500


@app.route("/voice-navigate", methods=["POST"])
def voice_navigate():
    lat = request.form.get("lat")
    lon = request.form.get("lon")
    audio_file = request.files.get("audio")

    if lat is None or lon is None or audio_file is None:
        return jsonify({"error": "lat, lon, and audio file are required"}), 400

    temp_name = f"{uuid.uuid4().hex}_{audio_file.filename or 'input.wav'}"
    temp_path = os.path.join(UPLOADS_DIR, temp_name)
    audio_file.save(temp_path)

    try:
        spoken_text = speech_file_to_arabic_text(temp_path)
        destination = spoken_text
        for prefix in ["عايز أروح", "عاوز أروح", "أريد الذهاب إلى", "وديني", "روح بيا على", "روح بيا إلى"]:
            if prefix in spoken_text:
                destination = spoken_text.split(prefix, 1)[1].strip()
                break

        guidance_text, meta = build_full_navigation_guidance(float(lat), float(lon), destination)
        reply_audio_file = text_to_arabic_audio(guidance_text)
        reply_audio_url = request.host_url.rstrip("/") + f"/audio/{reply_audio_file}"

        return jsonify({
            "recognized_speech": spoken_text,
            "extracted_destination": destination,
            "instructions": guidance_text,
            "audio_url": reply_audio_url,
            "details": meta,
        })
    except Exception as e:
        return jsonify({"error": f"Voice navigation error: {str(e)}"}), 500
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


@app.route("/alert-family", methods=["POST"])
def alert_family():
    data = request.get_json(force=True) or {}
    lat = data.get("lat")
    lon = data.get("lon")
    contact = (data.get("family_contact") or "").strip()
    reason = (data.get("reason") or "location_update").strip()

    if lat is None or lon is None:
        return jsonify({"error": "lat and lon are required"}), 400

    maps_url = f"https://maps.google.com/?q={lat},{lon}"
    if reason in ("fall", "fall_detected", "cane_fell"):
        alert_msg = (
            f"تنبيه عاجل: تم رصد وقوع العصاية الذكية!\n"
            f"الموقع الحالي: ({lat}, {lon})\n"
            f"رابط الخريطة: {maps_url}"
        )
    else:
        alert_msg = (
            f"تنبيه من العصاية الذكية ({reason}):\n"
            f"الموقع الحالي: ({lat}, {lon})\n"
            f"رابط الخريطة: {maps_url}"
        )

    print("WHATSAPP ALERT ->", contact, "|", alert_msg)

    try:
        wa_result = send_whatsapp_cloud_api(contact, alert_msg)
    except Exception as e:
        wa_result = {"sent": False, "provider": "meta_whatsapp_cloud", "error": str(e)}

    return jsonify({
        "status": "sent" if wa_result.get("sent") else "not_sent",
        "contact": contact,
        "message": alert_msg,
        "maps_link": maps_url,
        "whatsapp_delivery": wa_result,
    })


@app.route("/audio/<filename>", methods=["GET"])
def get_audio(filename):
    safe_name = os.path.basename(filename)
    file_path = os.path.join(AUDIO_DIR, safe_name)
    if not os.path.exists(file_path):
        return jsonify({"error": "Audio file not found", "path": file_path}), 404
    return send_from_directory(AUDIO_DIR, safe_name, mimetype="audio/mpeg")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)


import os
import math
import uuid
import asyncio
import requests
import subprocess
import re
import sys
import json
import heapq
import time
from flask import Flask, request, jsonify, send_from_directory
import edge_tts

try:
    import speech_recognition as sr
    STT_AVAILABLE = True
except Exception:
    STT_AVAILABLE = False

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AUDIO_DIR = os.path.join(BASE_DIR, "audio_replies")
UPLOADS_DIR = os.path.join(BASE_DIR, "voice_uploads")
os.makedirs(AUDIO_DIR, exist_ok=True)
os.makedirs(UPLOADS_DIR, exist_ok=True)

VOICE = "ar-EG-SalmaNeural"
USER_AGENT = "SmartCaneAssistant/1.0 (Egypt Navigation)"

# إعدادات WhatsApp Cloud API الرسمية من Meta (بدل CallMeBot)
WA_PHONE_NUMBER_ID = os.environ.get("WA_PHONE_NUMBER_ID", "").strip()
WA_ACCESS_TOKEN = os.environ.get("WA_ACCESS_TOKEN", "").strip()
FAMILY_PHONE = os.environ.get("FAMILY_PHONE", "").strip()  # رقم أهلك (مصري 01xxxxxxxxx أو دولي)
WA_API_VERSION = os.environ.get("WA_API_VERSION", "v23.0").strip()
WA_TEMPLATE_NAME = os.environ.get("WA_TEMPLATE_NAME", "").strip()  # قالب معتمد (اختياري، بيشتغل برة نافذة 24 ساعة)
WA_TEMPLATE_LANG = os.environ.get("WA_TEMPLATE_LANG", "ar").strip()

# Telegram: التنبيه الأساسي (رسالة + لوكيشن حقيقي يتفتح على الخريطة)
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "9242709051:AAGymMvQgPBudb-QCu3djlrJJ4P2DdKVJLI").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "6101166242").strip()  # شات أهلك أو جروب فيه البوت

SESSIONS_DIR = os.path.join(BASE_DIR, "nav_sessions")
os.makedirs(SESSIONS_DIR, exist_ok=True)
OSRM_FOOT_URL = "https://routing.openstreetmap.de/routed-foot/route/v1/foot"

METRO_STATIONS = [
    {"name": "محطة مترو الشهداء (رمسيس)", "line": "الخط الأول والثاني", "lat": 30.0617, "lon": 31.2463},
    {"name": "محطة مترو العتبة", "line": "الخط الثاني والثالث", "lat": 30.0525, "lon": 31.2468},
    {"name": "محطة مترو السادات (التحرير)", "line": "الخط الأول والثاني", "lat": 30.0444, "lon": 31.2357},
    {"name": "محطة مترو العباسية", "line": "الخط الثالث", "lat": 30.0724, "lon": 31.2815},
    {"name": "محطة مترو عدلي منصور", "line": "الخط الثالث والقطار الكهربائي LRT", "lat": 30.1456, "lon": 31.4215},
    {"name": "محطة مترو جامعة القاهرة", "line": "الخط الثاني", "lat": 30.0261, "lon": 31.2011},
    {"name": "محطة مترو حلوان", "line": "الخط الأول", "lat": 29.8489, "lon": 31.3342},
]


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 2)


def compass_direction(lat1, lon1, lat2, lon2):
    dlon = math.radians(lon2 - lon1)
    y = math.sin(dlon) * math.cos(math.radians(lat2))
    x = (
        math.cos(math.radians(lat1)) * math.sin(math.radians(lat2))
        - math.sin(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.cos(dlon)
    )
    bearing = (math.degrees(math.atan2(y, x)) + 360) % 360
    dirs = [
        "الشمال", "الشمال الشرقي", "الشرق", "الجنوب الشرقي",
        "الجنوب", "الجنوب الغربي", "الغرب", "الشمال الغربي"
    ]
    return dirs[int((bearing + 22.5) // 45) % 8]


def geocode_place_in_egypt(destination):
    query = f"{destination}, مصر"
    url = "https://nominatim.openstreetmap.org/search"
    params = {
        "q": query,
        "format": "json",
        "limit": 1,
        "countrycodes": "eg",
        "accept-language": "ar",
    }
    headers = {"User-Agent": USER_AGENT}
    resp = requests.get(url, params=params, headers=headers, timeout=10)
    resp.raise_for_status()
    results = resp.json()
    if not results:
        return None
    item = results[0]
    return {
        "display_name": item.get("display_name", destination),
        "lat": float(item["lat"]),
        "lon": float(item["lon"]),
    }


def get_osrm_route(lat1, lon1, lat2, lon2):
    url = f"http://router.project-osrm.org/route/v1/driving/{lon1},{lat1};{lon2},{lat2}"
    params = {"overview": "false"}
    headers = {"User-Agent": USER_AGENT}
    resp = requests.get(url, params=params, headers=headers, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    routes = data.get("routes") or []
    if not routes:
        return None
    dist_km = round(routes[0]["distance"] / 1000.0, 1)
    duration_min = max(1, round(routes[0]["duration"] / 60.0))
    return {"distance_km": dist_km, "duration_min": duration_min}


def nearest_metro(lat, lon):
    best = None
    best_dist = 999999.0
    for st in METRO_STATIONS:
        d = haversine_km(lat, lon, st["lat"], st["lon"])
        if d < best_dist:
            best_dist = d
            best = dict(st, distance_km=d)
    return best


TRANSIT_CACHE = os.path.join(BASE_DIR, "transit_cache.json")
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
_transit = {"loaded": False, "lines": [], "states": [], "index": {}, "xfer": {}}


def _line_label(tags):
    ref = (tags.get("ref") or "").strip()
    prefix = {"subway": "مترو", "light_rail": "قطار", "monorail": "مونوريل", "tram": "ترام"}.get(tags.get("route", ""), "")
    if ref.isdigit():
        return f"{prefix} الخط {ref}".strip()
    name = tags.get("name:ar") or tags.get("name") or ref or "خط"
    return f"{prefix} {name}".strip()


def build_transit_cache():
    """بيسحب كل خطوط المترو/المونوريل/الترام (القاهرة والإسكندرية) من OpenStreetMap ويحفظها في transit_cache.json.
    شغّليه مرة واحدة من كونسول PythonAnywhere:  python server.py --build-transit"""
    query = """[out:json][timeout:180];
(
  rel["route"~"^(subway|light_rail|monorail)$"](29.75,31.0,30.35,31.95);
  rel["route"="tram"](31.05,29.75,31.4,30.2);
)->.r;
(.r; node(r.r););
out body;"""
    resp = requests.post(OVERPASS_URL, data={"data": query}, headers={"User-Agent": USER_AGENT}, timeout=240)
    resp.raise_for_status()
    elements = resp.json().get("elements", [])
    nodes = {e["id"]: e for e in elements if e.get("type") == "node"}
    lines = []
    for e in elements:
        if e.get("type") != "relation":
            continue
        tags = e.get("tags", {})
        members = [m for m in e.get("members", []) if m.get("type") == "node" and m.get("ref") in nodes]
        stops = [m for m in members if (m.get("role") or "").startswith("stop")]
        if not stops:
            stops = [m for m in members if nodes[m["ref"]].get("tags", {}).get("name")]
        stations = []
        for m in stops:
            n = nodes[m["ref"]]
            nt = n.get("tags", {})
            name = nt.get("name:ar") or nt.get("name") or nt.get("name:en")
            if not name or "lat" not in n:
                continue
            if stations and stations[-1]["name"] == name:
                continue
            stations.append({"name": name, "lat": n["lat"], "lon": n["lon"]})
        if len(stations) >= 2:
            lines.append({"label": _line_label(tags), "mode": tags.get("route"), "stations": stations})
    if not lines:
        raise RuntimeError("لم يتم العثور على خطوط مواصلات من OpenStreetMap")
    with open(TRANSIT_CACHE, "w", encoding="utf-8") as f:
        json.dump(lines, f, ensure_ascii=False)
    return lines


def load_transit():
    if _transit["loaded"]:
        return _transit["lines"]
    _transit["loaded"] = True
    try:
        with open(TRANSIT_CACHE, encoding="utf-8") as f:
            lines = json.load(f)
    except Exception:
        lines = []
    states, index = [], {}
    for li, ln in enumerate(lines):
        for si, st in enumerate(ln["stations"]):
            index[(li, si)] = len(states)
            states.append((li, si, st["lat"], st["lon"]))
    xfer = {i: [] for i in range(len(states))}
    for i in range(len(states)):
        for j in range(i + 1, len(states)):
            if abs(states[i][2] - states[j][2]) < 0.004 and abs(states[i][3] - states[j][3]) < 0.004:
                if haversine_km(states[i][2], states[i][3], states[j][2], states[j][3]) < 0.3:
                    xfer[i].append(j)
                    xfer[j].append(i)
    _transit.update({"lines": lines, "states": states, "index": index, "xfer": xfer})
    return lines


def plan_transit(olat, olon, dlat, dlon, max_walk_km=3.0):
    lines = load_transit()
    states = _transit["states"]
    if not states:
        return None
    walk_cost, transfer_cost, inf = 4.0, 6.0, 1e9
    dist = [inf] * len(states)
    prev = [None] * len(states)
    pq = []
    for i, (_, _, lat, lon) in enumerate(states):
        d = haversine_km(olat, olon, lat, lon)
        if d <= max_walk_km:
            dist[i] = d * walk_cost
            heapq.heappush(pq, (dist[i], i))
    while pq:
        c, i = heapq.heappop(pq)
        if c > dist[i]:
            continue
        li, si, _, _ = states[i]
        nbrs = []
        nxt = _transit["index"].get((li, si + 1))
        if nxt is not None:
            nbrs.append((nxt, 1.0, "ride"))
        for j in _transit["xfer"][i]:
            nbrs.append((j, transfer_cost, "xfer"))
        for j, w, kind in nbrs:
            if c + w < dist[j]:
                dist[j] = c + w
                prev[j] = (i, kind)
                heapq.heappush(pq, (dist[j], j))
    best, best_cost = None, inf
    for i, (_, _, lat, lon) in enumerate(states):
        if dist[i] >= inf:
            continue
        d = haversine_km(dlat, dlon, lat, lon)
        if d <= max_walk_km and dist[i] + d * walk_cost < best_cost:
            best, best_cost = i, dist[i] + d * walk_cost
    if best is None:
        return None
    path, cur = [], best
    while cur is not None:
        p = prev[cur]
        path.append((cur, p[1] if p else None))
        cur = p[0] if p else None
    path.reverse()
    segs = []
    for idx, kind in path:
        li, si, _, _ = states[idx]
        if not segs or kind == "xfer":
            segs.append({"li": li, "s0": si, "s1": si})
        else:
            segs[-1]["s1"] = si
    out = []
    for sg in segs:
        if sg["s1"] == sg["s0"]:
            continue
        sts = lines[sg["li"]]["stations"]
        out.append({
            "label": lines[sg["li"]]["label"],
            "from": sts[sg["s0"]]["name"],
            "to": sts[sg["s1"]]["name"],
            "stops": sg["s1"] - sg["s0"],
            "toward": sts[-1]["name"],
        })
    if not out:
        return None
    first, last = states[path[0][0]], states[best]
    walk_start = haversine_km(olat, olon, first[2], first[3])
    walk_end = haversine_km(dlat, dlon, last[2], last[3])
    if walk_start + walk_end >= 0.8 * haversine_km(olat, olon, dlat, dlon):
        return None  # المترو مش هيوفر حاجة
    return {
        "start": lines[first[0]]["stations"][first[1]]["name"],
        "end": lines[last[0]]["stations"][last[1]]["name"],
        "start_lat": first[2], "start_lon": first[3],
        "end_lat": last[2], "end_lon": last[3],
        "walk_start": walk_start,
        "walk_end": walk_end,
        "segments": out,
    }


def _stops_ar(n):
    if n == 1:
        return "محطة واحدة"
    if n == 2:
        return "محطتين"
    return f"{n} محطات" if n <= 10 else f"{n} محطة"


def describe_transit_plan(plan):
    parts = [f"أقرب محطة ليك هي {plan['start']} على بعد حوالي {plan['walk_start']} كيلومتر."]
    for i, sg in enumerate(plan["segments"]):
        verb = "اركب" if i == 0 else "بعدين غيّر واركب"
        parts.append(
            f"{verb} {sg['label']} اتجاه {sg['toward']} من محطة {sg['from']}، وانزل في محطة {sg['to']} بعد {_stops_ar(sg['stops'])}."
        )
    parts.append(
        f"ومن محطة {plan['end']} المكان على بعد حوالي {plan['walk_end']} كيلومتر، تكمل بالمشي أو تاكسي أو ميكروباص."
    )
    return " ".join(parts)


def find_surface_routes(olat, olon, dlat, dlon, radius=600):
    """أتوبيسات/ميكروباصات مسجلة في OpenStreetMap وبتعدي قريب من نقطة البداية والوجهة. التغطية ممكن تبقى ناقصة."""
    types = "^(bus|minibus|share_taxi|trolleybus)$"
    query = f"""[out:json][timeout:12];
rel["route"~"{types}"](around:{radius},{olat},{olon})->.a;
rel["route"~"{types}"](around:{radius},{dlat},{dlon})->.b;
rel.a.b;
out tags 8;"""
    resp = requests.post(OVERPASS_URL, data={"data": query}, headers={"User-Agent": USER_AGENT}, timeout=15)
    resp.raise_for_status()
    routes, seen = [], set()
    for e in resp.json().get("elements", []):
        t = e.get("tags", {})
        kind = "أتوبيس" if t.get("route") in ("bus", "trolleybus") else "ميكروباص"
        label = (t.get("ref") or "").strip()
        name = (t.get("name:ar") or t.get("name") or "").strip()
        if t.get("from") and t.get("to"):
            name = name or f"{t['from']} - {t['to']}"
        text = f"{kind} {label} {name}".strip() if (label or name) else None
        if text and text not in seen:
            seen.add(text)
            routes.append(text)
        if len(routes) >= 3:
            break
    return routes


def suggest_transportation(origin_lat, origin_lon, dest_lat, dest_lon, distance_km):
    direction = compass_direction(origin_lat, origin_lon, dest_lat, dest_lon)
    if distance_km <= 1.2:
        return (
            f"المسافة قريبة حوالي {distance_km} كيلومتر في اتجاه {direction}، "
            f"وتقدر تمشي بحذر عبر الممرات الآمنة أو تستخدم وسيلة نقل قريبة."
        )
    parts = [f"المسافة حوالي {distance_km} كيلومتر في اتجاه {direction}."]

    metro_text = None
    try:
        plan = plan_transit(origin_lat, origin_lon, dest_lat, dest_lon)
        if plan:
            metro_text = describe_transit_plan(plan)
    except Exception as e:
        print("transit plan error:", e)
    if metro_text:
        parts.append(metro_text)
    else:
        near_origin = nearest_metro(origin_lat, origin_lon)
        near_dest = nearest_metro(dest_lat, dest_lon)
        if near_origin and near_origin["distance_km"] <= 6.0:
            tail = f" والنزول قرب {near_dest['name']}" if near_dest and near_dest["distance_km"] <= 6.0 else ""
            parts.append(f"أقرب محطة مترو ليك هي {near_origin['name']}{tail}، وبعدها كمل بميكروباص أو أتوبيس أو تاكسي.")

    try:
        routes = find_surface_routes(origin_lat, origin_lon, dest_lat, dest_lon)
    except Exception as e:
        print("surface routes error:", e)
        routes = []
    if routes:
        parts.append(
            "مواصلات مسجلة على الخريطة بتعدي قريب منك ومن وجهتك: " + "، ".join(routes)
            + ". اتأكد من الوجهة مع السواق قبل ما تركب."
        )
    else:
        parts.append(
            "وفي ميكروباصات وأتوبيسات ناحية المنطقة، اسأل السواق أو الكمسري على اسم المنطقة قبل ما تركب، أو استخدم تاكسي أو أوبر."
        )
    return " ".join(parts)


def build_full_navigation_guidance(lat, lon, destination):
    clean_dest = (destination or "").strip()
    origin_maps = f"https://maps.google.com/?q={lat},{lon}"

    try:
        place = geocode_place_in_egypt(clean_dest)
    except Exception:
        place = None

    if not place:
        text = (
            f"أنت الآن عند إحداثيات خط عرض {lat} وخط طول {lon}. "
            f"حاولت تحديد مكان {clean_dest} داخل مصر، ولم أتمكن من العثور على إحداثيات دقيقة له الآن. "
            f"يرجى توضيح اسم المنطقة أو المحافظة في مصر بشكل أوضح، ويمكنك مشاركة موقعك الحالي عبر الرابط {origin_maps}."
        )
        return text, {"destination": clean_dest, "found": False}

    dest_lat = place["lat"]
    dest_lon = place["lon"]
    dest_full_name = place["display_name"]
    dest_maps = f"https://maps.google.com/?q={dest_lat},{dest_lon}"

    straight_km = haversine_km(lat, lon, dest_lat, dest_lon)
    direction = compass_direction(lat, lon, dest_lat, dest_lon)

    try:
        route_info = get_osrm_route(lat, lon, dest_lat, dest_lon)
    except Exception:
        route_info = None

    dist_km = route_info["distance_km"] if route_info else straight_km
    duration_min = route_info["duration_min"] if route_info else max(1, round((dist_km / 30.0) * 60))

    transport_advice = suggest_transportation(lat, lon, dest_lat, dest_lon, dist_km)

    guidance_text = (
        f"الوجهة المطلوبة هي {clean_dest} في مصر. "
        f"موقع المكان على الخريطة: {dest_full_name}. "
        f"أنت الآن عند خط عرض {lat} وخط طول {lon}، والمكان يقع في اتجاه {direction} على بُعد حوالي {dist_km} كيلومتر، "
        f"وزمن الوصول التقديري بالسيارة أو المواصلات حوالي {duration_min} دقيقة. "
        f"المواصلات المقترحة: {transport_advice} "
        f"خلي بالك من الطريق واتبع الإرشادات الصوتية والآمنة أثناء الحركة."
    )

    meta = {
        "destination": clean_dest,
        "found": True,
        "place_name": dest_full_name,
        "dest_lat": dest_lat,
        "dest_lon": dest_lon,
        "distance_km": dist_km,
        "direction": direction,
        "estimated_minutes": duration_min,
        "origin_maps_link": origin_maps,
        "destination_maps_link": dest_maps,
    }
    return guidance_text, meta


async def _save_edge_audio(text, filepath, voice=VOICE):
    communicate = edge_tts.Communicate(text=text, voice=voice)
    await communicate.save(filepath)


def cleanup_old_audio(max_age_sec=3600):
    import time
    now = time.time()
    for name in os.listdir(AUDIO_DIR):
        path = os.path.join(AUDIO_DIR, name)
        try:
            if now - os.path.getmtime(path) > max_age_sec:
                os.remove(path)
        except OSError:
            pass


def text_to_arabic_audio(text, voice=VOICE, fmt="mp3"):
    cleanup_old_audio()
    base = uuid.uuid4().hex
    mp3_path = os.path.join(AUDIO_DIR, f"{base}.mp3")
    asyncio.run(_save_edge_audio(text, mp3_path, voice=voice))
    if fmt != "wav":
        return f"{base}.mp3"
    # WAV 16kHz mono 16-bit عشان الـ Pico يشغله مباشرة على السماعة
    wav_name = f"{base}.wav"
    wav_path = os.path.join(AUDIO_DIR, wav_name)
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-i", mp3_path, "-ac", "1", "-ar", "16000",
             "-sample_fmt", "s16", "-map_metadata", "-1", "-bitexact", wav_path],
            check=True, capture_output=True, timeout=60,
        )
        os.remove(mp3_path)
        return wav_name
    except Exception as e:
        print("ffmpeg conversion failed:", e)
        return f"{base}.mp3"


def speech_file_to_arabic_text(audio_path):
    if not STT_AVAILABLE:
        raise RuntimeError("SpeechRecognition library is not installed on the server.")
    recognizer = sr.Recognizer()
    with sr.AudioFile(audio_path) as source:
        audio_data = recognizer.record(source)
    return recognizer.recognize_google(audio_data, language="ar-EG")


def normalize_phone(phone):
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("00"):
        digits = digits[2:]
    if digits.startswith("0") and len(digits) == 11:  # رقم مصري محلي زي 01001234567
        digits = "20" + digits[1:]
    return digits


def _template_text(value):
    return re.sub(r"\s+", " ", str(value)).strip()[:900] or "-"


def send_whatsapp_cloud_api(to_phone, message_text, template_params=None):
    """"sent": True معناها إن Meta قبلت الطلب، مش إن الرسالة وصلت فعلًا لموبايل أهلك."""
    phone = normalize_phone(to_phone)
    if not phone:
        return {"sent": False, "provider": "meta_whatsapp_cloud", "reason": "missing_family_contact"}
    if not (WA_PHONE_NUMBER_ID and WA_ACCESS_TOKEN):
        return {
            "sent": False,
            "provider": "meta_whatsapp_cloud",
            "reason": "set_WA_PHONE_NUMBER_ID_and_WA_ACCESS_TOKEN",
        }

    url = f"https://graph.facebook.com/{WA_API_VERSION}/{WA_PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {WA_ACCESS_TOKEN}", "Content-Type": "application/json"}
    if WA_TEMPLATE_NAME and template_params:
        mode = "template"
        payload = {
            "messaging_product": "whatsapp",
            "to": phone,
            "type": "template",
            "template": {
                "name": WA_TEMPLATE_NAME,
                "language": {"code": WA_TEMPLATE_LANG},
                "components": [{
                    "type": "body",
                    "parameters": [{"type": "text", "text": _template_text(p)} for p in template_params],
                }],
            },
        }
    else:
        mode = "text"
        payload = {
            "messaging_product": "whatsapp",
            "to": phone,
            "type": "text",
            "text": {"body": message_text},
        }
    resp = requests.post(url, json=payload, headers=headers, timeout=15)
    return {
        "sent": resp.status_code in (200, 201),
        "provider": "meta_whatsapp_cloud",
        "mode": mode,
        "status_code": resp.status_code,
        "response": resp.text[:250],
    }


def telegram_configured():
    return bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)


def _telegram_call(method, payload):
    """بيحاول مرتين (الإنترنت على العصاية ممكن يقطع). بيرجع True لو Telegram قبل الطلب."""
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}"
    for _ in range(2):
        try:
            r = requests.post(url, json=payload, timeout=10)
            if r.status_code == 200 and r.json().get("ok"):
                return True
        except Exception as e:
            print("telegram error:", e)
    return False


@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "status": "running",
        "service": "Smart Cane Full Backend (GPS + Egypt Routing + Step-by-step Guidance + Telegram Alert + STT + Edge TTS)",
        "voice": VOICE,
        "stt_ready": STT_AVAILABLE,
        "telegram_configured": telegram_configured(),
        "whatsapp_cloud_configured": bool(WA_PHONE_NUMBER_ID and WA_ACCESS_TOKEN),
    })


@app.route("/navigate", methods=["POST"])
def navigate():
    data = request.get_json(force=True) or {}
    lat = data.get("lat")
    lon = data.get("lon")
    destination = (data.get("destination") or "").strip()

    if lat is None or lon is None or not destination:
        return jsonify({"error": "lat, lon, and destination are required"}), 400

    try:
        lat_f = float(lat)
        lon_f = float(lon)
        guidance_text, meta = build_full_navigation_guidance(lat_f, lon_f, destination)
        audio_file = text_to_arabic_audio(guidance_text, fmt=request.args.get("fmt", "mp3"))
        audio_url = request.host_url.rstrip("/") + f"/audio/{audio_file}"

        return jsonify({
            "instructions": guidance_text,
            "audio_url": audio_url,
            "details": meta,
        })
    except Exception as e:
        return jsonify({"error": f"Navigation error: {str(e)}"}), 500


AR_DIACRITICS = re.compile("[\u064B-\u065F\u0670\u0640]")
_NORM_MAP = str.maketrans("أإآٱةىؤئ", "ااااهيوي")  # 1:1 عشان الأطوال تفضل ثابتة

WAKE_WORDS = ["عصايه", "عصايا", "عصايتي", "عصابه", "عصابا"]
WHERE_AM_I = ["مكاني", "انا فين", "احنا فين", "فين انا"]
ALERT_WORDS = ["نبه اهلي", "نبهي اهلي", "ابعت لاهلي", "ابعتي لاهلي", "كلم اهلي",
               "كلمي اهلي", "اتصل باهلي", "النجده", "استغاثه", "ساعدوني", "طوارئ", "طواريء"]
DEST_PREFIXES = ["عايزه اروح", "عايز اروح", "عاوزه اروح", "عاوز اروح", "عايزه اوصل",
                 "عايز اوصل", "عاوزه اوصل", "عاوز اوصل", "اريد الذهاب الي", "روح بيا",
                 "وديني", "ودني", "روحني", "وصلني", "خديني", "اروح"]
DEST_SKIP_WORDS = {"علي", "الي", "ع"}


def clean_ar(text):
    return AR_DIACRITICS.sub("", text or "")


def norm_ar(text):
    return text.translate(_NORM_MAP)


# نوحّد الهمزات والتاء المربوطة في قوائم الكلمات زي ما بنعمل في الكلام المسموع
WAKE_WORDS = [norm_ar(w) for w in WAKE_WORDS]
WHERE_AM_I = [norm_ar(w) for w in WHERE_AM_I]
ALERT_WORDS = [norm_ar(w) for w in ALERT_WORDS]
DEST_PREFIXES = [norm_ar(w) for w in DEST_PREFIXES]
DEST_SKIP_WORDS = {norm_ar(w) for w in DEST_SKIP_WORDS}

# أوامر المتابعة خطوة بخطوة
NEXT_WORDS = [norm_ar(w) for w in ["كمل", "التالي", "التاليه", "بعد كده", "بعدها", "الخطوه الجايه", "الي بعدها",
                                   "خلصت", "وصلت", "نزلت", "ركبت", "طلعت", "تمام"]]
REPEAT_WORDS = [norm_ar(w) for w in ["كرر", "اعد", "قول تاني", "قوليها تاني", "عيد", "مسمعتش", "مفهمتش", "الخطوه دي"]]
CANCEL_WORDS = [norm_ar(w) for w in ["الغي", "كفايه", "خلاص", "وقف الارشاد", "وقف التوجيه", "مش عايز اروح"]]
WALK_WORDS = {norm_ar(w) for w in ["مشي", "مشيا", "ماشي", "علي رجلي"]}
TRANSIT_WORDS = {norm_ar(w) for w in ["هركب", "مواصلات", "بمواصلات", "اركب"]}

MOD_AR = {
    "left": "لف شمالك", "right": "لف يمينك",
    "slight left": "خد ميلة خفيفة ناحية شمالك", "slight right": "خد ميلة خفيفة ناحية يمينك",
    "sharp left": "لف شمالك لفة حادة", "sharp right": "لف يمينك لفة حادة",
    "straight": "كمل دوغري", "uturn": "لف وارجع من الاتجاه العكسي",
}
_DIRS8 = ["الشمال", "الشمال الشرقي", "الشرق", "الجنوب الشرقي", "الجنوب", "الجنوب الغربي", "الغرب", "الشمال الغربي"]


def walking_steps(olat, olon, dlat, dlon):
    """خطوات مشي تفصيلية (OSRM foot). بترجع list نصوص أو None لو فشل."""
    resp = requests.get(
        f"{OSRM_FOOT_URL}/{olon},{olat};{dlon},{dlat}",
        params={"overview": "false", "steps": "true"},
        headers={"User-Agent": USER_AGENT}, timeout=10,
    )
    resp.raise_for_status()
    routes = resp.json().get("routes") or []
    if not routes:
        return None
    out = []
    for st in routes[0]["legs"][0]["steps"]:
        m = st.get("maneuver", {})
        typ, mod = m.get("type"), m.get("modifier", "")
        if typ == "arrive":
            continue
        name = (st.get("name") or "").strip()
        on = f" على {name}" if name else ""
        meters = int(round(st.get("distance", 0) / 10.0) * 10)
        if typ == "depart":
            head = _DIRS8[int((m.get("bearing_after", 0) + 22.5) // 45) % 8]
            lead = f"ابدأ امشي ناحية {head}{on}"
        elif typ in ("roundabout", "rotary") and m.get("exit"):
            lead = f"عند الدوران خد المخرج رقم {m['exit']}{on}"
        else:
            lead = f"{MOD_AR.get(mod, 'كمل دوغري')}{on}"
        out.append(lead + (f"، وبعدها كمل حوالي {meters} متر" if meters >= 10 else ""))
    return out or None


def _walk_leg(olat, olon, dlat, dlon):
    """خطوات مشي من نقطة لنقطة؛ لو الخدمة وقعت بنقول اتجاه عام وبنعيد الحساب بعدها من موقعك."""
    try:
        ws = walking_steps(olat, olon, dlat, dlon)
    except Exception as e:
        print("walking steps error:", e)
        ws = None
    if ws:
        return [{"text": t} for t in ws]
    meters = int(haversine_km(olat, olon, dlat, dlon) * 1000)
    return [{"text": f"امشي ناحية {compass_direction(olat, olon, dlat, dlon)} حوالي {meters} متر، وقولي كمل وأنا أظبطلك الاتجاه",
             "replan_after": True}]


def build_step_plan(lat, lon, destination, mode=None):
    """بترجع (intro, steps, meta) أو None لو المكان مش متلاقي."""
    try:
        place = geocode_place_in_egypt(destination)
    except Exception:
        place = None
    if not place:
        return None
    dlat, dlon = place["lat"], place["lon"]
    straight = haversine_km(lat, lon, dlat, dlon)
    try:
        route_info = get_osrm_route(lat, lon, dlat, dlon)
    except Exception:
        route_info = None
    dist_km = route_info["distance_km"] if route_info else straight
    drive_min = route_info["duration_min"] if route_info else max(1, round(dist_km / 30.0 * 60))

    walk = mode == "walk" or (mode != "transit" and straight <= 1.2) or straight <= 0.4
    steps = []
    if walk:
        steps = _walk_leg(lat, lon, dlat, dlon)
        minutes = max(1, round(straight * 1.3 / 4.5 * 60))
        how = "مشي"
    else:
        minutes = drive_min
        how = "مواصلات"
        plan = None
        try:
            plan = plan_transit(lat, lon, dlat, dlon)
        except Exception as e:
            print("transit plan error:", e)
        if plan:
            steps += _walk_leg(lat, lon, plan["start_lat"], plan["start_lon"])
            steps[-1].pop("replan_after", None)
            steps.append({"text": f"ادخل محطة {plan['start']}، واعدي بوابات التذاكر واسأل الموظف لو محتاج مساعدة"})
            for i, sg in enumerate(plan["segments"]):
                verb = "اركب" if i == 0 else "غيّر واركب"
                steps.append({"text": f"{verb} {sg['label']} اتجاه {sg['toward']} من محطة {sg['from']}"})
                steps.append({"text": f"انزل في محطة {sg['to']} بعد {_stops_ar(sg['stops'])}"})
            steps[-1]["text"] += f". اطلع من محطة {plan['end']} وقولي كمل وأنا أكمل معاك مشي لحد المكان"
            steps[-1]["replan_after"] = True
        else:
            try:
                routes = find_surface_routes(lat, lon, dlat, dlon)
            except Exception as e:
                print("surface routes error:", e)
                routes = []
            steps.append({"text": "اطلع على أقرب شارع رئيسي أو موقف مواصلات، واسأل أي حد قدامك لو محتاج"})
            if routes:
                steps.append({"text": "اركب واحد من دول: " + "، ".join(routes) + f". واتأكد من السواق إنه رايح ناحية {destination}"})
            else:
                steps.append({"text": f"اركب ميكروباص أو أتوبيس ناحية {destination}، واسأل السواق قبل ما تركب. أو اطلب تاكسي أو أوبر"})
            steps.append({"text": f"قول للسواق أو الكمسري ينزلك قرب {destination}. المشوار حوالي {dist_km} كيلومتر. "
                                  "لما تنزل قولي كمل وأنا أكمل معاك مشي",
                          "replan_after": True})
    intro = (f"تمام، رايحين {destination}، حوالي {dist_km} كيلومتر بـ{how} وتقريبًا {minutes} دقيقة. "
             "هكون معاك خطوة بخطوة، قول كمل لما تخلص كل خطوة، أو كرر لو عايزني أعيد. خلي بالك من الطريق.")
    meta = {"destination": destination, "found": True, "place_name": place["display_name"],
            "dest_lat": dlat, "dest_lon": dlon, "distance_km": dist_km, "mode": how,
            "estimated_minutes": minutes, "steps_count": len(steps)}
    return intro, steps, meta


def _sess_path(key):
    return os.path.join(SESSIONS_DIR, re.sub(r"[^A-Za-z0-9_.-]", "_", key or "default")[:60] + ".json")


def load_session(key):
    try:
        with open(_sess_path(key), encoding="utf-8") as f:
            s = json.load(f)
        if time.time() - s.get("ts", 0) < 3 * 3600:
            return s
    except Exception:
        pass
    return None


def save_session(key, s):
    s["ts"] = time.time()
    with open(_sess_path(key), "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False)


def clear_session(key):
    try:
        os.remove(_sess_path(key))
    except OSError:
        pass


def speak_step(s):
    i, n = s["i"], len(s["steps"])
    st = s["steps"][i]
    last = (i == n - 1) and not st.get("replan_after")
    tail = " وده آخر خطوة، وبعدها تكون وصلت." if last else ""
    return f"الخطوة {i + 1} من {n}: {st['text']}.{tail}"


def advance_session(key, s, lat, lon):
    """بينقل للخطوة اللي بعدها. بيرجع (نص، لسه_في_رحلة)."""
    cur = s["steps"][s["i"]]
    if cur.get("replan_after"):
        if lat is None:
            return "لسه مش قادرة أحدد موقعك، استنى ثواني لحد ما الجي بي إس يمسك وقولي كمل تاني.", True
        if haversine_km(lat, lon, s["dlat"], s["dlon"]) < 0.03:
            clear_session(key)
            return f"وصلت {s['dest']}. الحمد لله على السلامة.", False
        s["steps"] = s["steps"][: s["i"] + 1] + _walk_leg(lat, lon, s["dlat"], s["dlon"])
    s["i"] += 1
    if s["i"] >= len(s["steps"]):
        clear_session(key)
        return f"وصلت {s['dest']}. الحمد لله على السلامة.", False
    save_session(key, s)
    return speak_step(s), True


def reverse_geocode(lat, lon):
    resp = requests.get(
        "https://nominatim.openstreetmap.org/reverse",
        params={"lat": lat, "lon": lon, "format": "json", "zoom": 17, "accept-language": "ar"},
        headers={"User-Agent": USER_AGENT},
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json().get("display_name")


def extract_destination(command):
    cnorm = norm_ar(command)
    best = None
    for pre in DEST_PREFIXES:
        i = cnorm.find(pre)
        if i != -1 and (best is None or i < best[0]):
            best = (i, i + len(pre))
    dest = command[best[1]:] if best else command
    words = dest.strip().split()
    if len(words) > 1 and norm_ar(words[0]) in DEST_SKIP_WORDS:
        words = words[1:]
    words = [w for w in words if norm_ar(w) not in WALK_WORDS | TRANSIT_WORDS] or words
    return " ".join(words).strip(" ،,.؟?!")


def build_alert_texts(lat, lon, reason="help", age_s=0):
    if reason in ("fall", "fall_detected", "cane_fell"):
        title = "تنبيه عاجل: العصاية الذكية وقعت! ممكن صاحبها يكون وقع."
    elif reason in ("near_ground", "cane_on_ground", "low_height"):
        title = "تنبيه عاجل: العصاية الذكية قريبة من الأرض ومش بتتحرك، ممكن صاحبها يكون في خطر."
    elif reason in ("danger", "person_down"):
        title = "تنبيه عاجل: صاحب العصاية الذكية في خطر!"
    else:
        title = "تنبيه من العصاية الذكية: صاحبها طلب مساعدة."
    if lat is None or lon is None:
        place, maps_url = "غير متاح حاليًا (الجي بي إس لسه مسك)", "غير متاح"
    else:
        maps_url = f"https://maps.google.com/?q={lat},{lon}"
        try:
            place = reverse_geocode(lat, lon)
        except Exception:
            place = None
        place = place or f"إحداثيات ({lat}, {lon})"
        if age_s and age_s >= 120:
            place += f" (آخر موقع معروف من {int(age_s // 60)} دقيقة)"
    text = f"{title}\nالمكان: {place}\nرابط الخريطة: {maps_url}"
    return text, [place, maps_url], maps_url


def send_family_alert(contact, lat, lon, reason="help", age_s=0):
    """Telegram الأول: اللوكيشن يتبعت فورًا (قبل ما نجيب اسم المكان) وبعدها الرسالة. لو Telegram مش مظبوط نرجع لـ WhatsApp."""
    if telegram_configured():
        loc_ok = None
        if lat is not None and lon is not None:
            loc_ok = _telegram_call("sendLocation", {"chat_id": TELEGRAM_CHAT_ID, "latitude": lat, "longitude": lon})
        text, _, maps_url = build_alert_texts(lat, lon, reason, age_s)
        msg_ok = _telegram_call("sendMessage", {"chat_id": TELEGRAM_CHAT_ID, "text": text})
        res = {"sent": bool(msg_ok or loc_ok), "provider": "telegram", "message_sent": msg_ok, "location_sent": loc_ok}
        print("TELEGRAM ALERT |", text.replace("\n", " | "), "|", res)
        return res, text, maps_url
    text, params, maps_url = build_alert_texts(lat, lon, reason, age_s)
    try:
        res = send_whatsapp_cloud_api(contact, text, params)
    except Exception as e:
        res = {"sent": False, "provider": "meta_whatsapp_cloud", "error": str(e)}
    print("WHATSAPP ALERT ->", contact, "|", text.replace("\n", " | "), "|", res)
    return res, text, maps_url


@app.route("/voice-navigate", methods=["POST"])
def voice_navigate():
    audio_file = request.files.get("audio")
    if audio_file is None:
        return jsonify({"error": "audio file is required"}), 400

    followup = request.form.get("followup") == "1"
    try:
        lat = float(request.form.get("lat"))
        lon = float(request.form.get("lon"))
    except (TypeError, ValueError):
        lat = lon = None
    try:
        fix_age = float(request.form.get("fix_age") or 0)
    except ValueError:
        fix_age = 0.0
    fmt = request.args.get("fmt", "mp3")
    sess_key = request.form.get("device_id") or request.remote_addr or "default"
    no_gps = "لسه مش قادرة أحدد موقعك، استنى ثواني لحد ما الجي بي إس يمسك وكرر الطلب."

    temp_path = os.path.join(UPLOADS_DIR, f"{uuid.uuid4().hex}.wav")
    audio_file.save(temp_path)
    spoken = ""

    def reply(text, **extra):
        name = text_to_arabic_audio(text, fmt=fmt)
        payload = {
            "recognized_speech": spoken,
            "instructions": text,
            "audio_url": request.host_url.rstrip("/") + f"/audio/{name}",
        }
        payload.update(extra)
        return jsonify(payload)

    try:
        try:
            spoken = speech_file_to_arabic_text(temp_path)
        except Exception as e:
            if e.__class__.__name__ == "UnknownValueError":
                return jsonify({"heard": False})
            raise

        clean = clean_ar(spoken)
        command = clean
        if not followup:
            norm = norm_ar(clean)
            hit = None
            for w in WAKE_WORDS:
                i = norm.find(w)
                if i != -1 and (hit is None or i < hit[0]):
                    hit = (i, i + len(w))
            if hit is None:
                return jsonify({"wake": False, "recognized_speech": spoken})
            command = clean[hit[1]:]

        command = command.strip(" ،,.؟?!")
        cnorm = norm_ar(command)

        if not cnorm:
            return reply("أيوه، أنا سامعاك. تحب أوديك فين؟", followup=True)

        if any(w in cnorm for w in ALERT_WORDS):
            contact = (request.form.get("family_contact") or FAMILY_PHONE).strip()
            if not contact and not telegram_configured():
                return reply("بيانات التواصل مع أهلك مش متسجلة على السيرفر.")
            res, _, _ = send_family_alert(contact, lat, lon, "help", fix_age)
            if not res.get("sent"):
                return reply("حاولت أبعت لأهلك ومعرفتش. جرب تاني.")
            if lat is None:
                return reply("بعتّ تنبيه لأهلك، بس موقعك لسه مش متحدد.")
            return reply("تم إرسال تنبيه لأهلك بموقعك الحالي.")

        if any(w in cnorm for w in WHERE_AM_I):
            if lat is None:
                return reply(no_gps)
            try:
                place = reverse_geocode(lat, lon)
            except Exception:
                place = None
            note = f" (ده آخر موقع معروف من {int(fix_age // 60)} دقيقة)" if fix_age >= 120 else ""
            if place:
                return reply(f"أنت دلوقتي في {place}.{note}")
            return reply(f"أنت عند خط عرض {lat} وخط طول {lon}.{note}")

        # متابعة رحلة شغالة (كمل / كرر / الغي)
        sess = load_session(sess_key)
        if sess and not any(p in cnorm for p in DEST_PREFIXES):
            if any(w in cnorm for w in CANCEL_WORDS):
                clear_session(sess_key)
                return reply("تمام، وقفت الإرشاد. ناديني لو احتجتني.")
            if any(w in cnorm for w in REPEAT_WORDS):
                return reply(speak_step(sess), followup=True)
            if any(w in cnorm for w in NEXT_WORDS):
                text, active = advance_session(sess_key, sess, lat, lon)
                return reply(text, followup=active)

        destination = extract_destination(command)
        if lat is None or fix_age > 180:
            return reply(no_gps)
        words = set(cnorm.split())
        mode = "walk" if words & WALK_WORDS else ("transit" if words & TRANSIT_WORDS else None)
        built = build_step_plan(lat, lon, destination, mode)
        if built is None:
            return reply(f"معرفتش ألاقي مكان اسمه {destination} في مصر. قولي اسم المنطقة أو المحافظة معاه.", followup=True)
        intro, steps, meta = built
        place = {"dest": destination, "dlat": meta["dest_lat"], "dlon": meta["dest_lon"], "steps": steps, "i": 0}
        save_session(sess_key, place)
        return reply(f"{intro} {speak_step(place)}", followup=True, extracted_destination=destination, details=meta)
    except Exception as e:
        return jsonify({"error": f"Voice navigation error: {str(e)}"}), 500
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


@app.route("/alert-family", methods=["POST"])
def alert_family():
    data = request.get_json(force=True) or {}
    contact = (data.get("family_contact") or FAMILY_PHONE or "").strip()
    reason = (data.get("reason") or "location_update").strip()
    try:
        lat = float(data.get("lat"))
        lon = float(data.get("lon"))
    except (TypeError, ValueError):
        lat = lon = None  # التنبيه لازم يتبعت حتى لو الجي بي إس مسكش
    try:
        fix_age = float(data.get("fix_age") or 0)
    except (TypeError, ValueError):
        fix_age = 0.0

    res, text, maps_url = send_family_alert(contact, lat, lon, reason, fix_age)
    return jsonify({
        "status": "sent" if res.get("sent") else "not_sent",
        "contact": contact,
        "message": text,
        "maps_link": maps_url,
        "whatsapp_delivery": res,
    })


# ---------- سؤال "انت كويس؟" بعد الوقوع ----------
FALL_QUESTION = "إنت كويس؟ لو كويس قول أنا كويس، ولو محتاج مساعدة قول الحقوني."
HELP_PHRASES = [norm_ar(w) for w in ["مش كويس", "مش تمام", "الحقوني", "الحقني", "ساعدوني", "ساعدني",
                                     "اسعاف", "النجده", "وقعت", "تعبان", "تعبانه", "بيوجعني", "بتوجعني"]]
HELP_WORDS = {norm_ar(w) for w in ["لا", "لاء", "لأ", "الحق"]}
OK_PHRASES = [norm_ar(w) for w in ["انا كويس", "انا تمام", "انا بخير", "كويس", "تمام", "بخير",
                                   "الحمد لله", "مفيش حاجه", "ماشي"]]


def classify_fall_answer(spoken):
    t = norm_ar(clean_ar(spoken)).strip()
    if not t:
        return "unclear"
    # الأمان الأول: أي كلمة استغاثة أو نفي بتتغلب على كلمة "كويس/تمام"
    if any(p in t for p in HELP_PHRASES) or (set(t.split()) & HELP_WORDS):
        return "help"
    if any(p in t for p in OK_PHRASES):
        return "ok"
    return "unclear"


@app.route("/fall-question", methods=["GET"])
def fall_question():
    try:
        name = text_to_arabic_audio(FALL_QUESTION, fmt=request.args.get("fmt", "mp3"))
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    return jsonify({"text": FALL_QUESTION, "audio_url": request.host_url.rstrip("/") + f"/audio/{name}"})


@app.route("/fall-answer", methods=["POST"])
def fall_answer():
    """بيرجع status: ok (كويس) / help (محتاج مساعدة) / unclear (صمت أو كلام مش مفهوم). أي خطأ = unclear عشان التنبيه يتبعت."""
    audio_file = request.files.get("audio")
    if audio_file is None:
        return jsonify({"error": "audio file is required"}), 400
    temp_path = os.path.join(UPLOADS_DIR, f"{uuid.uuid4().hex}.wav")
    audio_file.save(temp_path)
    try:
        try:
            spoken = speech_file_to_arabic_text(temp_path)
        except Exception as e:
            if e.__class__.__name__ != "UnknownValueError":
                print("fall-answer STT error:", e)
            return jsonify({"status": "unclear", "recognized_speech": ""})
        return jsonify({"status": classify_fall_answer(spoken), "recognized_speech": spoken})
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


@app.route("/audio/<filename>", methods=["GET"])
def get_audio(filename):
    safe_name = os.path.basename(filename)
    file_path = os.path.join(AUDIO_DIR, safe_name)
    if not os.path.exists(file_path):
        return jsonify({"error": "Audio file not found", "path": file_path}), 404
    mime = "audio/wav" if safe_name.endswith(".wav") else "audio/mpeg"
    return send_from_directory(AUDIO_DIR, safe_name, mimetype=mime)


if __name__ == "__main__":
    if "--build-transit" in sys.argv:
        built = build_transit_cache()
        print(f"تم حفظ {len(built)} مسار، منهم:")
        for ln in built:
            print("-", ln["label"], "|", ln["stations"][0]["name"], "->", ln["stations"][-1]["name"], f"({len(ln['stations'])} محطة)")
    else:
        app.run(host="0.0.0.0", port=5000, debug=False)