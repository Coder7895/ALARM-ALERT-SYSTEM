import base64
import http.server
import json
import os
import queue
import re
import socket
import socketserver
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import winsound
    HAS_WINSOUND = True
except Exception:
    HAS_WINSOUND = False

PORT = int(os.environ.get("PORT", 8765))
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.join(os.path.dirname(BACKEND_DIR), "frontend")
if os.path.exists(os.path.join(FRONTEND_DIR, "index.html")):
    ROOT_DIR = FRONTEND_DIR
elif os.path.exists(os.path.join(BACKEND_DIR, "frontend", "index.html")):
    ROOT_DIR = os.path.join(BACKEND_DIR, "frontend")
else:
    ROOT_DIR = BACKEND_DIR

state_lock = threading.Lock()
fire_state = {
    "active": False,
    "id": None,
    "x": -6.8,
    "z": 4.8,
    "originLabel": "House No. 1",
    "houseKey": "house-1",
    "cause": "",
    "time": "",
    "notifiedHouses": [],
    "updatedAt": time.time(),
}

hospital_state = {
    "active": False,
    "id": None,
    "x": -3.8,
    "z": 3.2,
    "houseKey": "house-13",
    "houseName": "House No. 13",
    "villageName": "District 4 · South-West House Zone",
    "exactAddress": "House No. 13, Plot #13, Lane 1, District 4 · South-West House Zone",
    "gps": "17.4126° N, 78.4391° E",
    "injuryType": "Severe Injury / Trauma",
    "reporter": "Resident — House No. 13",
    "acknowledgedBy": None,
    "time": "",
    "updatedAt": time.time(),
}

# deviceId -> { deviceId, houseKey, houseName, audioArmed, ringing, lastSeen, ip }
connected_mobiles = {}

speaker_state = {
    "active": False,
    "id": None,
    "seq": 0,
    "message": "",
    "lang": "en",
    "repeat": 1,
    "rate": 0.96,
    "chime": True,
    "targetScope": "All 32 Houses (District 4 Public Speaker)",
    "author": "Municipality Command",
    "time": "",
    "updatedAt": time.time(),
}

# deviceId -> { deviceId, speakerName, audioArmed, speaking, lastSeen }
connected_speakers = {}

# Persistent Citizen Complaints Registry (Saved to complaints.json)
COMPLAINTS_FILE = os.path.join(BACKEND_DIR if 'BACKEND_DIR' in locals() else os.path.dirname(os.path.abspath(__file__)), "complaints.json")
complaints_list = []

def load_complaints_from_disk():
    global complaints_list
    if os.path.exists(COMPLAINTS_FILE):
        try:
            with open(COMPLAINTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    complaints_list = data
                    print(f"📁 Loaded {len(complaints_list)} persistent complaints from {COMPLAINTS_FILE}")
        except Exception as e:
            print(f"Warning: could not load {COMPLAINTS_FILE}: {e}")

def save_complaints_to_disk():
    try:
        with open(COMPLAINTS_FILE, "w", encoding="utf-8") as f:
            json.dump(complaints_list, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"Warning: could not save {COMPLAINTS_FILE}: {e}")

load_complaints_from_disk()

# ==============================================================================
# 32 Fixed House Accounts Database Whitelist
# ==============================================================================
HOUSE_ACCOUNTS_FILE = os.path.join(BACKEND_DIR if 'BACKEND_DIR' in locals() else os.path.dirname(os.path.abspath(__file__)), "house_accounts.json")
house_accounts_list = []
house_accounts_by_email = {}
house_accounts_by_identity = {}

def normalize_identity(s):
    if not s:
        return ""
    return " ".join(str(s).strip().lower().split())

def load_house_accounts_database():
    global house_accounts_list, house_accounts_by_email, house_accounts_by_identity
    if os.path.exists(HOUSE_ACCOUNTS_FILE):
        try:
            with open(HOUSE_ACCOUNTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    house_accounts_list = data
                    house_accounts_by_email = {}
                    house_accounts_by_identity = {}
                    for acc in data:
                        em = acc.get("email", "").strip().lower()
                        if em:
                            house_accounts_by_email[em] = acc
                            house_accounts_by_identity[em] = acc
                        for alias in acc.get("aliasEmails", []):
                            al = alias.strip().lower()
                            if al:
                                house_accounts_by_email[al] = acc
                                house_accounts_by_identity[al] = acc

                        u_name = acc.get("username", "")
                        if u_name:
                            house_accounts_by_identity[normalize_identity(u_name)] = acc

                        r_name = acc.get("residentName", "")
                        if r_name:
                            house_accounts_by_identity[normalize_identity(r_name)] = acc

                        for u_alias in acc.get("aliasUsernames", []):
                            if u_alias:
                                house_accounts_by_identity[normalize_identity(u_alias)] = acc

                        h_num = acc.get("houseNumber")
                        if h_num:
                            house_accounts_by_identity[f"house {h_num}"] = acc
                            house_accounts_by_identity[f"house{h_num}"] = acc
                            house_accounts_by_identity[f"house-{h_num}"] = acc
                            house_accounts_by_identity[f"h{h_num}"] = acc

                    # Add department and admin accounts (with dedicated Gmail and username IDs)
                    admin_accounts = [
                        {
                            "username": "admin",
                            "aliasUsernames": [
                                "admin",
                                "administrator",
                                "municipality",
                                "municipal administrator",
                                "admin.emerrr@gmail.com",
                                "admin@gmail.com",
                                "admin@emerrr.gov.in"
                            ],
                            "email": "admin.emerrr@gmail.com",
                            "aliasEmails": [
                                "admin@gmail.com",
                                "admin@emerrr.gov.in",
                                "officer@emerrr.gov.in"
                            ],
                            "password": "1111",
                            "altPasswords": ["water123", "waterrrr2026", "emerrr2026", "admin123"],
                            "role": "municipality",
                            "residentName": "Municipal Administrator",
                            "systemId": "MUN-ADMIN-001",
                            "dept": "District 4 Emergency & Public Safety Command",
                            "houseName": "Municipality Fire Command"
                        },
                        {
                            "username": "hospital",
                            "aliasUsernames": [
                                "hospital",
                                "hospital command",
                                "civil hospital",
                                "district civil hospital",
                                "district hospital",
                                "hospital.emerrr@gmail.com",
                                "hospital@gmail.com",
                                "hospital@emerrr.gov.in"
                            ],
                            "email": "hospital.emerrr@gmail.com",
                            "aliasEmails": [
                                "hospital@gmail.com",
                                "hospital@emerrr.gov.in"
                            ],
                            "password": "1111",
                            "altPasswords": ["hosp123", "emerrr2026", "hospital123"],
                            "role": "hospital",
                            "residentName": "District Civil Hospital Command",
                            "systemId": "HOSP-CMD-001",
                            "facility": "District Civil Hospital",
                            "houseName": "District Civil Hospital"
                        }
                    ]
                    for adm in admin_accounts:
                        house_accounts_by_email[adm["email"].lower()] = adm
                        house_accounts_by_identity[adm["email"].lower()] = adm
                        for al in adm.get("aliasEmails", []):
                            house_accounts_by_email[al.lower()] = adm
                            house_accounts_by_identity[al.lower()] = adm
                        if adm.get("username"):
                            house_accounts_by_identity[normalize_identity(adm["username"])] = adm
                        for u_al in adm.get("aliasUsernames", []):
                            house_accounts_by_identity[normalize_identity(u_al)] = adm

                    print(f"🔐 Loaded {len(house_accounts_list)} fixed house accounts ({len(house_accounts_by_identity)} username/credential aliases) from {HOUSE_ACCOUNTS_FILE}")
        except Exception as e:
            print(f"Warning: could not load {HOUSE_ACCOUNTS_FILE}: {e}")

load_house_accounts_database()

# Active SSE and Long-Poll Subscriber Queues
notification_subscribers = []
subscribers_lock = threading.Lock()


def broadcast_notification_event(event_type, payload):
    """Pushes an emergency notification event to all connected mobile & PC clients."""
    with subscribers_lock:
        stale = []
        for q in notification_subscribers:
            try:
                q.put_nowait({"type": event_type, "data": payload, "ts": time.time()})
            except Exception:
                stale.append(q)
        for q in stale:
            if q in notification_subscribers:
                notification_subscribers.remove(q)


def play_system_siren_audio():
    """Sounds an emergency audio alert on the PC using winsound."""
    if not HAS_WINSOUND:
        return

    def _audio_loop():
        try:
            for _ in range(4):
                winsound.Beep(880, 200)
                winsound.Beep(1175, 250)
                winsound.Beep(1480, 200)
                time.sleep(0.05)
        except Exception:
            pass

    threading.Thread(target=_audio_loop, daemon=True).start()


def show_native_windows_toast(title, body):
    """Fires a native Windows 10/11 system toast notification on desktop with emergency audio."""
    def _run_toast():
        try:
            clean_title = str(title).replace("'", "''").replace("\n", " ")
            clean_body = str(body).replace("'", "''").replace("\n", " ")
            ps_cmd = (
                '[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; '
                '[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null; '
                f'$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; '
                f'$xml.LoadXml(\'<toast duration="long"><visual><binding template="ToastGeneric"><text>{clean_title}</text><text>{clean_body}</text></binding></visual><audio src="ms-winsoundevent:Notification.Looping.Alarm" loop="true" /></toast>\'); '
                '$toast = [Windows.UI.Notifications.ToastNotification]::new($xml); '
                '$toast.Tag = "emerrr-alarm"; '
                '$toast.Group = "emerrr"; '
                '[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("Emerrr Emergency Platform").Show($toast)'
            )
            subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, timeout=8)
        except Exception as e:
            print(f"[Windows Toast Error]: {e}")

    threading.Thread(target=_run_toast, daemon=True).start()


def get_primary_lan_ip():
    """Detect the active Wi-Fi / LAN IPv4 address reachable by mobile devices on the same network."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except Exception:
        pass

    return "127.0.0.1"


def get_all_lan_ips():
    ips = []
    primary = get_primary_lan_ip()
    if primary and primary not in ips:
        ips.append(primary)
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    if not ips:
        ips.append("127.0.0.1")
    return ips


def prune_stale_mobiles(now_ts):
    # Generous 120-second timeout so background phones are not prematurely dropped
    stale = [did for did, info in connected_mobiles.items() if (now_ts - info["lastSeen"]) > 120.0]
    for did in stale:
        del connected_mobiles[did]


def prune_stale_speakers(now_ts):
    stale = [did for did, info in connected_speakers.items() if (now_ts - info["lastSeen"]) > 120.0]
    for did in stale:
        del connected_speakers[did]


# ==============================================================================
# Shared Helpers for Local HTTP Server & Vercel Serverless WSGI Runtime
# ==============================================================================
RELAY_ROOM_RE = re.compile(r"^waterrrr-(local-demo|live-[a-z0-9]{1,22})$")
ALLOWED_RELAY_TYPES = {"fire_state", "hospital_state", "speaker_state"}
MAX_RELAY_BYTES = 4000

STATIC_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".webmanifest": "application/manifest+json; charset=utf-8",
}


def _is_safe_public_supabase_key(key):
    """Reject empty/placeholder keys and refuse service_role/secret keys."""
    if not key or "YOUR_" in key or key.startswith("sb_secret_"):
        return False
    parts = key.split(".")
    if len(parts) == 3:
        try:
            padded = parts[1] + "=" * ((4 - len(parts[1]) % 4) % 4)
            claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
            if str(claims.get("role", "")).lower() == "service_role":
                return False
        except Exception:
            pass
    return True


def build_supabase_config_js():
    """Serve /supabase-config.js from Vercel env vars without storing secrets in Git."""
    url = (os.environ.get("SUPABASE_URL") or os.environ.get("NEXT_PUBLIC_SUPABASE_URL") or "").strip()
    anon_key = (os.environ.get("SUPABASE_ANON_KEY") or os.environ.get("NEXT_PUBLIC_SUPABASE_ANON_KEY") or "").strip()

    if url and "YOUR_" not in url and url.startswith("https://") and _is_safe_public_supabase_key(anon_key):
        js = (
            "/* Dynamically generated from environment variables */\n"
            "window.SUPABASE_CONFIG = {\n"
            f"  url: {json.dumps(url)},\n"
            f"  anonKey: {json.dumps(anon_key)}\n"
            "};\n"
        )
        return js.encode("utf-8")

    cfg_path = os.path.join(ROOT_DIR, "supabase-config.js")
    if os.path.isfile(cfg_path):
        with open(cfg_path, "rb") as f:
            return f.read()

    return (
        b"window.SUPABASE_CONFIG = {\n"
        b"  url: 'https://YOUR_SUPABASE_PROJECT_ID.supabase.co',\n"
        b"  anonKey: 'YOUR_SUPABASE_ANON_KEY_HERE'\n"
        b"};\n"
    )


def relay_publish_to_ntfy(body):
    """Server-side relay to ntfy.sh so browsers avoid 403 cross-origin POST blocks."""
    room = str(body.get("room") or body.get("topic") or "").strip()
    msg_type = str(body.get("type") or "").strip()
    payload = body.get("payload")

    if not RELAY_ROOM_RE.match(room):
        return 400, {"ok": False, "error": "INVALID_ROOM", "message": "Invalid relay room identifier."}
    if msg_type not in ALLOWED_RELAY_TYPES:
        return 400, {"ok": False, "error": "INVALID_TYPE", "message": "Unsupported relay event type."}
    if not isinstance(payload, dict):
        return 400, {"ok": False, "error": "INVALID_PAYLOAD", "message": "Payload must be a JSON object."}

    envelope = {
        "type": msg_type,
        "ts": int(body.get("ts") or (time.time() * 1000)),
        "payload": payload,
    }
    raw = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(raw) > MAX_RELAY_BYTES:
        return 413, {"ok": False, "error": "PAYLOAD_TOO_LARGE", "message": "Relay payload exceeds 4000 bytes."}

    req = urllib.request.Request(
        f"https://ntfy.sh/{urllib.parse.quote(room, safe='')}",
        data=raw,
        method="POST",
        headers={
            "Content-Type": "text/plain; charset=utf-8",
            "User-Agent": "Emerrr-Emergency-Relay/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200, {"ok": True, "room": room, "type": msg_type, "upstreamStatus": resp.status}
    except urllib.error.HTTPError as e:
        err_status = e.code if 400 <= e.code < 600 else 502
        return err_status, {"ok": False, "error": "UPSTREAM_HTTP_ERROR", "upstreamStatus": e.code}
    except Exception as e:
        return 502, {"ok": False, "error": "RELAY_UNAVAILABLE", "message": str(e)}


def _json_response(payload, status=200):
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return status, "application/json; charset=utf-8", raw


def _build_mobiles_snapshot(now_ts):
    prune_stale_mobiles(now_ts)
    return [
        {
            "deviceId": m["deviceId"],
            "houseKey": m["houseKey"],
            "houseName": m["houseName"],
            "residentName": m.get("residentName", "Resident"),
            "audioArmed": m["audioArmed"],
            "ringing": m["ringing"],
            "lastSeenSec": round(now_ts - m["lastSeen"], 1),
            "ip": m.get("ip", ""),
        }
        for m in connected_mobiles.values()
    ]


def _build_speakers_snapshot(now_ts):
    prune_stale_speakers(now_ts)
    return [
        {
            "deviceId": s["deviceId"],
            "speakerName": s["speakerName"],
            "audioArmed": s["audioArmed"],
            "speaking": s["speaking"],
            "lastSeenSec": round(now_ts - s["lastSeen"], 1),
        }
        for s in connected_speakers.values()
    ]


def _get_init_snapshot():
    with state_lock:
        return {
            "fireAlert": dict(fire_state),
            "hospitalAlert": dict(hospital_state),
            "speakerAlert": dict(speaker_state),
            "complaints": [dict(c) for c in complaints_list],
        }


def handle_api_get(path, qs, client_ip="local"):
    """Shared GET API handler for both SociothonHandler and WSGI app."""
    if path == "/api/server-info":
        lan_ip = get_primary_lan_ip()
        all_ips = get_all_lan_ips()
        return _json_response(
            {
                "ip": lan_ip,
                "allIps": all_ips,
                "port": PORT,
                "mobileBaseUrl": f"http://{lan_ip}:{PORT}/mobile.html",
                "dashboardUrl": f"http://{lan_ip}:{PORT}/index.html",
                "activeSubscribers": len(notification_subscribers),
                "connectedMobilesCount": len(connected_mobiles),
            }
        )

    if path == "/api/auth/database":
        acc_copy = [dict(a) for a in house_accounts_list]
        return _json_response({"ok": True, "total": len(acc_copy), "accounts": acc_copy})

    if path in ["/api/fire-state", "/api/fire/status"]:
        now_ts = time.time()
        device_id = (qs.get("deviceId") or [""])[0].strip()
        house_key = (qs.get("houseKey") or [""])[0].strip()
        house_name = (qs.get("houseName") or [""])[0].strip()
        resident_name = (qs.get("residentName") or [""])[0].strip()
        audio_armed = (qs.get("audioArmed") or ["0"])[0] == "1"
        ringing = (qs.get("ringing") or ["0"])[0] == "1"

        with state_lock:
            if device_id and house_key:
                is_new = device_id not in connected_mobiles
                connected_mobiles[device_id] = {
                    "deviceId": device_id,
                    "houseKey": house_key,
                    "houseName": house_name or house_key,
                    "residentName": resident_name or "Resident",
                    "audioArmed": audio_armed,
                    "ringing": ringing,
                    "lastSeen": now_ts,
                    "ip": client_ip,
                }
                if is_new:
                    print(f"📱 [NEW MOBILE PAIRED]: {house_name} ({resident_name}) from IP {client_ip}")

            mobiles_list = _build_mobiles_snapshot(now_ts)
            snapshot = dict(fire_state)

        return _json_response(
            {
                "serverTime": now_ts,
                "fireAlert": snapshot,
                "connectedMobiles": mobiles_list,
            }
        )

    if path in ["/api/hospital-state", "/api/hospital/status"]:
        now_ts = time.time()
        with state_lock:
            snapshot = dict(hospital_state)
        return _json_response({"serverTime": now_ts, "hospitalAlert": snapshot})

    if path == "/api/speaker-state":
        now_ts = time.time()
        device_id = (qs.get("deviceId") or [""])[0].strip()
        speaker_name = (qs.get("speakerName") or [""])[0].strip()
        audio_armed = (qs.get("audioArmed") or ["0"])[0] == "1"
        speaking = (qs.get("speaking") or ["0"])[0] == "1"
        with state_lock:
            if device_id:
                connected_speakers[device_id] = {
                    "deviceId": device_id,
                    "speakerName": speaker_name or "Mobile Speaker",
                    "audioArmed": audio_armed,
                    "speaking": speaking,
                    "lastSeen": now_ts,
                }
            speakers_list = _build_speakers_snapshot(now_ts)
            snapshot = dict(speaker_state)
        return _json_response({"serverTime": now_ts, "speakerAlert": snapshot, "connectedSpeakers": speakers_list})

    if path == "/api/complaints":
        with state_lock:
            list_copy = [dict(c) for c in complaints_list]
        return _json_response({"ok": True, "complaints": list_copy, "total": len(list_copy)})

    if path == "/api/mobiles":
        now_ts = time.time()
        with state_lock:
            mobiles_list = _build_mobiles_snapshot(now_ts)
        return _json_response({"ok": True, "mobiles": mobiles_list})

    return _json_response({"ok": False, "error": "Not found"}, status=404)


def handle_api_post(path, body, allow_desktop_alerts=True):
    """Shared POST API handler for both SociothonHandler and WSGI app."""
    if path == "/api/auth/verify":
        ident = str(body.get("username") or body.get("email") or body.get("id") or "").strip()
        norm = normalize_identity(ident)
        pw = str(body.get("password") or "")
        if not norm:
            return _json_response({"ok": False, "error": "MISSING_USERNAME", "message": "Username is required."}, status=400)
        acc = house_accounts_by_identity.get(norm) or house_accounts_by_email.get(norm)
        if not acc:
            print(f"⛔ [AUTH DENIED] Unregistered identity/username attempt: {ident}")
            return _json_response(
                {
                    "ok": False,
                    "error": "ACCESS_DENIED",
                    "message": f"Access Denied: '{ident}' is not among the authorized accounts. Nobody other than them can enter.",
                },
                status=403,
            )
        valid_passwords = [str(acc.get("password", ""))] + [str(p) for p in acc.get("altPasswords", [])]
        if pw and pw not in valid_passwords:
            print(f"⛔ [AUTH DENIED] Invalid password for: {ident}")
            return _json_response(
                {
                    "ok": False,
                    "error": "INVALID_PASSWORD",
                    "message": f"Incorrect password for '{ident}'.",
                },
                status=401,
            )
        u_disp = acc.get("username") or acc.get("email") or ident
        print(f"✓ [AUTH SUCCESS] Authorized login: {u_disp} ({acc.get('houseName', acc.get('role'))})")
        user_data = dict(acc)
        user_data.pop("password", None)
        user_data.pop("altPasswords", None)
        return _json_response({"ok": True, "user": user_data})

    if path == "/api/relay-publish":
        status_code, resp_data = relay_publish_to_ntfy(body)
        return _json_response(resp_data, status=status_code)

    if path == "/api/trigger-test-notification":
        msg = body.get("message") or "Test Emergency Notification successfully triggered from Python Backend!"
        if allow_desktop_alerts:
            show_native_windows_toast("🔔 EMERRR NOTIFICATION TEST", msg)
            play_system_siren_audio()
        broadcast_notification_event("test_alert", {"title": "Test Alert", "message": msg, "time": time.strftime("%H:%M:%S")})
        return _json_response({"ok": True, "message": "Notification dispatched to desktop and mobile subscribers."})

    if path == "/api/fire-trigger":
        now_ts = time.time()
        with state_lock:
            fire_state["active"] = True
            fire_state["id"] = body.get("id") or f"FIRE-{int(now_ts) % 10000}"
            fire_state["x"] = float(body.get("x", -6.8))
            fire_state["z"] = float(body.get("z", 4.8))
            fire_state["originLabel"] = body.get("originLabel") or "House No. 1"
            fire_state["houseKey"] = body.get("houseKey")
            fire_state["cause"] = body.get("cause") or "Fire Emergency"
            fire_state["time"] = body.get("time") or time.strftime("%H:%M:%S")
            fire_state["notifiedHouses"] = body.get("notifiedHouses") or []
            fire_state["updatedAt"] = now_ts
            snapshot = dict(fire_state)

        origin = snapshot.get("originLabel", "House No. 1")
        reach = len(snapshot.get("notifiedHouses", []))

        if allow_desktop_alerts:
            show_native_windows_toast(
                "🚨 EMERRR FIRE EMERGENCY ALARM!",
                f"Fire erupted at {origin}! 500m evacuation active across {reach} houses. Emergency siren sounding.",
            )
            play_system_siren_audio()

        broadcast_notification_event("fire_alert", snapshot)
        print(f"\n🔥 [FIRE ALERT TRIGGERED]: {origin} ({snapshot['cause']}) at {snapshot['time']}")
        return _json_response({"ok": True, "fireAlert": snapshot})

    if path in ["/api/fire-clear", "/api/fire-reset", "/api/fire/reset"]:
        now_ts = time.time()
        with state_lock:
            fire_state["active"] = False
            fire_state["id"] = body.get("id")
            fire_state["updatedAt"] = now_ts
            snapshot = dict(fire_state)

        broadcast_notification_event("fire_clear", snapshot)
        print(f"\n✓ [FIRE ALERT RESOLVED] at {time.strftime('%H:%M:%S')}")
        return _json_response({"ok": True, "fireAlert": snapshot})

    if path == "/api/hospital-trigger":
        now_ts = time.time()
        with state_lock:
            hospital_state["active"] = True
            hospital_state["id"] = body.get("id") or f"HOSP-{int(now_ts) % 10000}"
            hospital_state["x"] = float(body.get("x", -3.8))
            hospital_state["z"] = float(body.get("z", 3.2))
            hospital_state["houseKey"] = body.get("houseKey") or "house-13"
            hospital_state["houseName"] = body.get("houseName") or "House No. 13"
            hospital_state["villageName"] = body.get("villageName") or "District 4 · South-West House Zone"
            hospital_state["exactAddress"] = body.get("exactAddress") or "House No. 13, Plot #13, Lane 1, District 4 · South-West House Zone"
            hospital_state["gps"] = body.get("gps") or "17.4126° N, 78.4391° E"
            hospital_state["injuryType"] = body.get("injuryType") or "Severe Injury / Emergency"
            hospital_state["reporter"] = body.get("reporter") or "Resident Emergency Button"
            hospital_state["acknowledgedBy"] = body.get("acknowledgedBy")
            hospital_state["time"] = body.get("time") or time.strftime("%H:%M:%S")
            hospital_state["updatedAt"] = now_ts
            snapshot = dict(hospital_state)

        h_name = snapshot.get("houseName", "House No. 13")
        inj = snapshot.get("injuryType", "Medical Emergency")
        addr = snapshot.get("exactAddress", "")

        if allow_desktop_alerts:
            show_native_windows_toast(
                "🏥 HOSPITAL EMERGENCY BUZZER ACTIVE!",
                f"Injury SOS from {h_name}: {inj}! Location: {addr}",
            )
            play_system_siren_audio()

        broadcast_notification_event("hospital_alert", snapshot)
        print(f"\n🏥 [HOSPITAL BUZZER TRIGGERED]: {h_name} ({inj}) at {snapshot['time']}")
        return _json_response({"ok": True, "hospitalAlert": snapshot})

    if path == "/api/hospital-ack":
        now_ts = time.time()
        with state_lock:
            hospital_state["acknowledgedBy"] = body.get("hospitalName") or body.get("acknowledgedBy") or "District Civil Hospital"
            hospital_state["updatedAt"] = now_ts
            snapshot = dict(hospital_state)

        broadcast_notification_event("hospital_ack", snapshot)
        print(f"\n✓ [HOSPITAL DISPATCH ACKNOWLEDGED]: by {snapshot['acknowledgedBy']}")
        return _json_response({"ok": True, "hospitalAlert": snapshot})

    if path in ["/api/hospital-clear", "/api/hospital-reset", "/api/hospital/reset"]:
        now_ts = time.time()
        with state_lock:
            hospital_state["active"] = False
            hospital_state["acknowledgedBy"] = None
            hospital_state["updatedAt"] = now_ts
            snapshot = dict(hospital_state)

        broadcast_notification_event("hospital_clear", snapshot)
        print(f"\n✓ [HOSPITAL ALERT CLEARED] at {time.strftime('%H:%M:%S')}")
        return _json_response({"ok": True, "hospitalAlert": snapshot})

    if path == "/api/speaker-trigger":
        now_ts = time.time()
        with state_lock:
            speaker_state["active"] = True
            speaker_state["seq"] = int(speaker_state.get("seq", 0)) + 1
            speaker_state["id"] = body.get("id") or f"SPK-{int(now_ts) % 10000}-{speaker_state['seq']}"
            speaker_state["message"] = str(body.get("message") or "").strip()
            speaker_state["lang"] = body.get("lang") or "en"
            try:
                speaker_state["repeat"] = max(1, min(3, int(body.get("repeat", 1))))
            except Exception:
                speaker_state["repeat"] = 1
            try:
                speaker_state["rate"] = max(0.7, min(1.3, float(body.get("rate", 0.96))))
            except Exception:
                speaker_state["rate"] = 0.96
            speaker_state["chime"] = bool(body.get("chime", True))
            speaker_state["targetScope"] = body.get("targetScope") or "All 32 Houses (District 4 Public Speaker)"
            speaker_state["author"] = body.get("author") or "Municipality Command"
            speaker_state["time"] = body.get("time") or time.strftime("%H:%M:%S")
            speaker_state["updatedAt"] = now_ts
            snapshot = dict(speaker_state)

        broadcast_notification_event("speaker_alert", snapshot)
        print(f"\n📢 [SPEAKER BROADCAST]: {snapshot['message']} ({snapshot['targetScope']})")
        return _json_response({"ok": True, "speakerAlert": snapshot})

    if path == "/api/speaker-clear":
        now_ts = time.time()
        with state_lock:
            speaker_state["active"] = False
            speaker_state["updatedAt"] = now_ts
            snapshot = dict(speaker_state)

        broadcast_notification_event("speaker_clear", snapshot)
        return _json_response({"ok": True, "speakerAlert": snapshot})

    if path == "/api/complaints":
        now_ts = time.time()
        cat = body.get("category") or body.get("type") or "Broken Road / Infrastructure Damage"
        cat_key = body.get("categoryKey") or "broken_road"
        h_key = body.get("houseKey") or "house-1"
        h_name = body.get("houseName") or "House No. 1"
        loc = body.get("location") or f"{h_name} · Access Road"
        urg = body.get("urgency") or "high"
        urg_label = "Critical Hazard" if urg == "critical" else ("High Priority" if urg == "high" else "Standard Maintenance")
        rep_name = body.get("reporterName") or "Resident"
        rep_phone = body.get("reporterPhone") or "Unlisted"
        desc = body.get("description") or "Infrastructure damage reported by citizen."
        photo = body.get("photo") or "/assets/broken_road.svg"

        cid = f"CMP-{int(now_ts * 1000) % 90000 + 10000}"
        new_complaint = {
            "id": cid,
            "category": cat,
            "categoryKey": cat_key,
            "houseKey": h_key,
            "houseName": h_name,
            "location": loc,
            "urgency": urg,
            "urgencyLabel": urg_label,
            "reporterName": rep_name,
            "reporterPhone": rep_phone,
            "description": desc,
            "photo": photo,
            "status": "pending",
            "statusLabel": "PENDING INSPECTION",
            "time": "Just now",
            "createdAt": now_ts,
        }

        with state_lock:
            complaints_list.insert(0, new_complaint)
            save_complaints_to_disk()

        if allow_desktop_alerts:
            show_native_windows_toast(
                f"🚨 CITIZEN COMPLAINT: {cat}",
                f"{h_name}: {desc[:100]}... [Photo Evidence Received]",
            )
        broadcast_notification_event("new_complaint", new_complaint)
        print(f"\n📸 [NEW CITIZEN COMPLAINT FILED]: {cid} | {cat} at {h_name} by {rep_name}")
        return _json_response({"ok": True, "complaint": new_complaint})

    if path == "/api/complaints/update":
        cid = body.get("id")
        new_status = body.get("status") or "pending"
        updated = None
        with state_lock:
            for c in complaints_list:
                if c["id"] == cid:
                    c["status"] = new_status
                    if new_status == "dispatched":
                        c["statusLabel"] = "CREW DISPATCHED"
                    elif new_status == "resolved":
                        c["statusLabel"] = "RESOLVED & SAFE"
                    else:
                        c["statusLabel"] = "PENDING INSPECTION"
                    updated = dict(c)
                    break
        if updated:
            with state_lock:
                save_complaints_to_disk()
            broadcast_notification_event("complaint_updated", updated)
            print(f"🔧 [COMPLAINT STATUS UPDATED]: {cid} -> {new_status.upper()}")
            return _json_response({"ok": True, "complaint": updated})
        return _json_response({"ok": False, "error": "Complaint not found"}, status=404)

    return _json_response({"ok": False, "error": "Not found"}, status=404)


def _resolve_static_file(path):
    """Safely resolve a requested path inside ROOT_DIR (blocks path traversal)."""
    if path in ("", "/"):
        rel = "index.html"
    elif path in ("/mobile", "/mobile/"):
        rel = "mobile.html"
    else:
        rel = urllib.parse.unquote(path).lstrip("/")

    root_real = os.path.realpath(ROOT_DIR)
    candidate = os.path.realpath(os.path.join(root_real, rel))
    if candidate != root_real and not candidate.startswith(root_real + os.sep):
        return None
    if os.path.isfile(candidate):
        return candidate
    return None


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class SociothonHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT_DIR, **kwargs)

    def log_message(self, format, *args):
        msg = format % args
        # Log all API and stream requests visibly to the terminal
        if any(keyword in msg for keyword in ["/api/", "POST", "stream", "poll"]):
            client_ip = self.client_address[0] if self.client_address else "local"
            print(f"[{time.strftime('%H:%M:%S')}] ({client_ip}) {msg}")

    def _send_json(self, payload, status=200):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(raw)

    def end_headers(self):
        if hasattr(self, "path") and (
            self.path == "/" or self.path.split("?")[0].endswith((".html", ".js"))
        ):
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        if hasattr(self, "path") and self.path.split("?")[0].endswith("sw.js"):
            self.send_header("Service-Worker-Allowed", "/")
            self.send_header("Content-Type", "application/javascript")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Cache-Control")
        self.end_headers()

    def _send_raw(self, raw, content_type, status=200, extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Access-Control-Allow-Origin", "*")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/supabase-config.js":
            self._send_raw(build_supabase_config_js(), "application/javascript; charset=utf-8")
            return

        if path in ("/mobile", "/mobile/"):
            target = _resolve_static_file("/mobile.html")
            if target:
                with open(target, "rb") as f:
                    self._send_raw(f.read(), "text/html; charset=utf-8")
                return

        # ================= SERVER-SENT EVENTS (SSE) NOTIFICATION STREAM =================
        if path == "/api/notifications/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "keep-alive")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()

            q = queue.Queue(maxsize=100)
            with subscribers_lock:
                notification_subscribers.append(q)

            client_ip = self.client_address[0] if self.client_address else "client"
            print(f"📡 [SSE SUBSCRIBER CONNECTED]: {client_ip} (Total active: {len(notification_subscribers)})")

            init_data = _get_init_snapshot()
            try:
                self.wfile.write(f"event: init\ndata: {json.dumps(init_data)}\n\n".encode("utf-8"))
                self.wfile.flush()
            except Exception:
                with subscribers_lock:
                    if q in notification_subscribers:
                        notification_subscribers.remove(q)
                return

            try:
                while True:
                    try:
                        item = q.get(timeout=12.0)
                        msg = f"event: {item['type']}\ndata: {json.dumps(item['data'])}\n\n".encode("utf-8")
                        self.wfile.write(msg)
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": heartbeat\n\n")
                        self.wfile.flush()
            except Exception:
                pass
            finally:
                with subscribers_lock:
                    if q in notification_subscribers:
                        notification_subscribers.remove(q)
                print(f"📡 [SSE SUBSCRIBER DISCONNECTED]: {client_ip} (Remaining: {len(notification_subscribers)})")
            return

        # ================= LONG-POLLING NOTIFICATION ENDPOINT =================
        if path == "/api/notifications/poll":
            since = float((qs.get("since") or ["0"])[0] or 0)
            wait_sec = min(25.0, float((qs.get("wait") or ["20"])[0] or 20))
            deadline = time.time() + wait_sec

            with state_lock:
                if fire_state["active"] and fire_state["updatedAt"] > since:
                    self._send_json({"type": "fire_alert", "data": dict(fire_state)})
                    return
                if hospital_state["active"] and hospital_state["updatedAt"] > since:
                    self._send_json({"type": "hospital_alert", "data": dict(hospital_state)})
                    return

            q = queue.Queue(maxsize=10)
            with subscribers_lock:
                notification_subscribers.append(q)

            try:
                remaining = max(0.5, deadline - time.time())
                item = q.get(timeout=remaining)
                self._send_json({"type": item["type"], "data": item["data"]})
                return
            except queue.Empty:
                self._send_json({"type": "timeout", "serverTime": time.time()})
                return
            finally:
                with subscribers_lock:
                    if q in notification_subscribers:
                        notification_subscribers.remove(q)

        if path.startswith("/api/"):
            client_ip = self.client_address[0] if self.client_address else "local"
            status, ctype, raw = handle_api_get(path, qs, client_ip=client_ip)
            self._send_raw(raw, ctype, status=status)
            return

        return super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except Exception:
            body = {}

        if not isinstance(body, dict):
            body = {}

        status, ctype, raw = handle_api_post(path, body, allow_desktop_alerts=True)
        self._send_raw(raw, ctype, status=status)


# Top-level exports for Vercel / serverless runtime entrypoints
class handler(SociothonHandler):
    pass


Handler = handler


def app(environ, start_response):
    """WSGI application callable for Vercel / Cloud Functions with full API parity."""
    path = environ.get("PATH_INFO", "/") or "/"
    method = (environ.get("REQUEST_METHOD") or "GET").upper()
    query_string = environ.get("QUERY_STRING", "") or ""
    qs = urllib.parse.parse_qs(query_string)
    client_ip = environ.get("REMOTE_ADDR") or "remote"

    base_headers = [
        ("Access-Control-Allow-Origin", "*"),
        ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"),
        ("Access-Control-Allow-Headers", "Content-Type, Cache-Control, Authorization"),
    ]

    def respond(status_code, content_type, raw_bytes, extra_headers=None):
        reason_map = {
            200: "OK",
            204: "No Content",
            400: "Bad Request",
            401: "Unauthorized",
            403: "Forbidden",
            404: "Not Found",
            405: "Method Not Allowed",
            413: "Payload Too Large",
            429: "Too Many Requests",
            502: "Bad Gateway",
        }
        reason = reason_map.get(status_code, "Error")
        hdrs = list(base_headers)
        if content_type:
            hdrs.append(("Content-Type", content_type))
        hdrs.append(("Content-Length", str(len(raw_bytes))))
        if extra_headers:
            hdrs.extend(extra_headers)
        start_response(f"{status_code} {reason}", hdrs)
        return [raw_bytes]

    if method == "OPTIONS":
        return respond(204, None, b"")

    # Dynamic Supabase config injected from Vercel env vars (keeps GitHub 100% secret-free)
    if path == "/supabase-config.js" and method == "GET":
        return respond(
            200,
            "application/javascript; charset=utf-8",
            build_supabase_config_js(),
            [("Cache-Control", "no-store, no-cache, must-revalidate")],
        )

    # Serverless-safe SSE response (sends init event & closes immediately instead of hanging)
    if path == "/api/notifications/stream" and method == "GET":
        init_raw = json.dumps(_get_init_snapshot(), ensure_ascii=False)
        sse_body = f"retry: 5000\nevent: init\ndata: {init_raw}\n\n".encode("utf-8")
        return respond(
            200,
            "text/event-stream; charset=utf-8",
            sse_body,
            [("Cache-Control", "no-cache, no-transform")],
        )

    # Non-blocking poll response on stateless serverless runtime
    if path == "/api/notifications/poll" and method == "GET":
        try:
            since = float((qs.get("since") or ["0"])[0] or 0)
        except Exception:
            since = 0.0
        with state_lock:
            if fire_state["active"] and fire_state["updatedAt"] > since:
                st, ct, raw = _json_response({"type": "fire_alert", "data": dict(fire_state)})
                return respond(st, ct, raw, [("Cache-Control", "no-store, no-cache, must-revalidate")])
            if hospital_state["active"] and hospital_state["updatedAt"] > since:
                st, ct, raw = _json_response({"type": "hospital_alert", "data": dict(hospital_state)})
                return respond(st, ct, raw, [("Cache-Control", "no-store, no-cache, must-revalidate")])
        st, ct, raw = _json_response({"type": "timeout", "serverTime": time.time()})
        return respond(st, ct, raw, [("Cache-Control", "no-store, no-cache, must-revalidate")])

    if path.startswith("/api/"):
        if method == "POST":
            body = {}
            try:
                content_length = int(environ.get("CONTENT_LENGTH") or 0)
                if content_length > 0 and environ.get("wsgi.input"):
                    raw_body = environ["wsgi.input"].read(content_length)
                    parsed = json.loads(raw_body.decode("utf-8"))
                    if isinstance(parsed, dict):
                        body = parsed
            except Exception:
                body = {}
            st, ct, raw = handle_api_post(path, body, allow_desktop_alerts=False)
            return respond(st, ct, raw, [("Cache-Control", "no-store, no-cache, must-revalidate")])

        st, ct, raw = handle_api_get(path, qs, client_ip=client_ip)
        return respond(st, ct, raw, [("Cache-Control", "no-store, no-cache, must-revalidate")])

    # Static file delivery with strict path-traversal containment
    file_path = _resolve_static_file(path)
    if file_path:
        ext = os.path.splitext(file_path)[1].lower()
        content_type = STATIC_MIME_TYPES.get(ext, "application/octet-stream")
        extra = []
        if ext in (".html", ".js", ".mjs"):
            extra.append(("Cache-Control", "no-store, no-cache, must-revalidate"))
        if os.path.basename(file_path) == "sw.js":
            extra.append(("Service-Worker-Allowed", "/"))
        with open(file_path, "rb") as f:
            return respond(200, content_type, f.read(), extra)

    # SPA fallback for non-API client routes without file extensions
    if "." not in os.path.basename(path):
        index_file = _resolve_static_file("/index.html")
        if index_file:
            with open(index_file, "rb") as f:
                return respond(
                    200,
                    "text/html; charset=utf-8",
                    f.read(),
                    [("Cache-Control", "no-store, no-cache, must-revalidate")],
                )

    return respond(404, "text/plain; charset=utf-8", b"Not Found")


application = app


if __name__ == "__main__":
    lan_ip = get_primary_lan_ip()
    all_ips = get_all_lan_ips()
    print("=" * 72)
    print("  🚨 EMERRR PUBLIC SAFETY & EMERGENCY RELAY SERVER")
    print(f"  Listening on: http://0.0.0.0:{PORT}")
    print("=" * 72)
    print(f"  💻 PC Portal     : http://127.0.0.1:{PORT}/index.html")
    print(f"  📱 Mobile Alarm  : http://{lan_ip}:{PORT}/mobile.html")
    print("  🔗 All Available LAN IPs for Mobile Pairing:")
    for ip in all_ips:
        print(f"     -> http://{ip}:{PORT}/mobile.html")
    print("=" * 72)
    print("  🔔 NOTIFICATION ENGINE: ACTIVE")
    print("     ✓ Native Windows Toast Notifications: ENABLED")
    print("     ✓ System Audio Siren (winsound)   : ENABLED")
    print("     ✓ Server-Sent Events (SSE) Stream : /api/notifications/stream")
    print("     ✓ Long-Polling Push Endpoint      : /api/notifications/poll")
    print("=" * 72)

    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), SociothonHandler)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.server_close()
