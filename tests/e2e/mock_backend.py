"""Backend SafeCore simulado (solo para la prueba E2E del Edge, sin Internet).

Replica las validaciones de los contratos que consume el Edge:
- POST /api/iam/auth/device-token        -> DeviceTokenRequest
- POST /api/SensorReadings               -> SensorReadingDto (201)
- POST /api/devices/{id}/health          -> 204
- POST /api/edge/events                  -> EdgeEventDto (201 nuevo / 200 duplicado)
No reproduce la lógica de destinatarios del backend .NET (esa parte requiere
el backend real con MySQL).
"""
import argparse
import json
import re
import threading
from datetime import datetime, timedelta, timezone

from flask import Flask, jsonify, request

app = Flask(__name__)
STATE = {"outage": False, "events": {}, "event_calls": [], "readings": [], "health": 0,
         "order": [], "lock": threading.Lock()}
DEVICE = None
SECRET = None
TOKEN = "jwt-de-prueba"


def _auth_ok():
    return request.headers.get("Authorization") == "Bearer " + TOKEN


def _iso(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.utcoffset() is not None else None


@app.before_request
def outage():
    if STATE["outage"] and not request.path.startswith("/__control"):
        return jsonify(title="Service Unavailable"), 503


@app.post("/__control/outage/<mode>")
def control(mode):
    STATE["outage"] = mode == "on"
    return jsonify(outage=STATE["outage"])


@app.get("/__control/state")
def state():
    with STATE["lock"]:
        return jsonify(events=list(STATE["events"].values()), event_calls=STATE["event_calls"],
                       readings=len(STATE["readings"]), health=STATE["health"], order=STATE["order"])


@app.post("/api/iam/auth/device-token")
def device_token():
    body = request.get_json(silent=True) or {}
    if body.get("deviceId") != DEVICE or body.get("secret") != SECRET:
        return jsonify(title="Invalid device credentials."), 401
    return jsonify(accessToken=TOKEN, tokenType="Bearer", expiresInSeconds=900)


@app.post("/api/SensorReadings")
def readings():
    if not _auth_ok():
        return "", 401
    b = request.get_json(silent=True) or {}
    errors = []
    if b.get("deviceId") != DEVICE:
        errors.append("deviceId")
    if b.get("sensorType") not in ("Accelerometer", "Gas", "Temperature"):
        errors.append("sensorType")
    if not isinstance(b.get("unit"), str):
        errors.append("unit")
    if _iso(b.get("capturedAt")) is None:
        errors.append("capturedAt")
    if errors:
        return jsonify(errors=errors), 400
    with STATE["lock"]:
        STATE["readings"].append(b)
        STATE["order"].append("reading")
    return jsonify(id="r"), 201


@app.post("/api/devices/<device_id>/health")
def health(device_id):
    if not _auth_ok():
        return "", 401
    STATE["health"] += 1
    return "", 204


@app.post("/api/edge/events")
def edge_event():
    if not _auth_ok():
        return "", 401
    b = request.get_json(silent=True) or {}
    errors = {}
    if b.get("deviceId") != DEVICE:
        errors["DeviceId"] = "mismatch"
    event_id = b.get("eventId")
    if not isinstance(event_id, str) or not re.fullmatch(r"[\x21-\x7E]{1,128}", event_id):
        errors["EventId"] = "invalid"
    if b.get("eventType") != "Earthquake":
        errors["EventType"] = "invalid"
    if b.get("level") not in ("Light", "Strong"):
        errors["Level"] = "invalid"
    expected = "Critical" if b.get("level") == "Strong" else "High"
    if b.get("severity") not in (None, expected):
        errors["Severity"] = "mismatch"
    detected = _iso(b.get("detectedAt"))
    if detected is None or detected > datetime.now(timezone.utc) + timedelta(minutes=5):
        errors["DetectedAt"] = "invalid"
    for key, low, high in (("rmsAcceleration", 0, 100), ("peakAcceleration", 0, 100)):
        v = b.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not low <= v <= high:
            errors[key] = "range"
    if not errors and b["peakAcceleration"] + 1e-6 < b["rmsAcceleration"]:
        errors["PeakAcceleration"] = "lower than rms"
    if not isinstance(b.get("durationMs"), int) or not 0 <= b["durationMs"] <= 600000:
        errors["DurationMs"] = "range"
    if not isinstance(b.get("sampleCount"), int) or not 1 <= b["sampleCount"] <= 100000:
        errors["SampleCount"] = "range"
    if errors:
        return jsonify(errors=errors), 400
    with STATE["lock"]:
        STATE["event_calls"].append(event_id)
        STATE["order"].append("event")
        if event_id in STATE["events"]:
            return jsonify(alertId=event_id, duplicate=True, merged=False, escalated=False, notifiedUsers=0), 200
        STATE["events"][event_id] = b
    return jsonify(alertId=event_id, duplicate=False, merged=False, escalated=False, notifiedUsers=2), 201


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--device", required=True)
    parser.add_argument("--secret", required=True)
    args = parser.parse_args()
    DEVICE, SECRET = args.device, args.secret
    app.run(host="127.0.0.1", port=args.port, ssl_context=(args.cert, args.key), threaded=True)
