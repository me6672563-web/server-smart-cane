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
    communicate = edge_tts.Communicate(text=text, voice=voice)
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