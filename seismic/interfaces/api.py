"""Interfaz HTTP de eventos sísmicos enviados por el ESP32."""
from flask import Blueprint, current_app, jsonify, request

from iam.application.service import authenticate
from seismic.application.service import receive
from seismic.domain.event import SeismicEventError

blueprint = Blueprint("seismic", __name__)


@blueprint.post("/api/v1/seismic-events")
def ingest_event():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Se requiere un objeto JSON"), 400
    settings = current_app.config["EDGE_SETTINGS"]
    device_id = data.get("device_id")
    if not isinstance(device_id, str) or not authenticate(
            device_id, request.headers.get("X-API-Key", ""), settings["DEVICE_ID"]):
        return jsonify(error="Credenciales inválidas"), 401
    try:
        status, result = receive(
            data, device_id, settings["SEISMIC"],
            (settings.get("SENSOR_COMPONENT_IDS") or {}).get("Accelerometer"),
        )
    except SeismicEventError as exc:
        return jsonify(error=str(exc)), 400
    return jsonify(result), status
