"""Reglas de dominio de los eventos sísmicos detectados por el ESP32.

El firmware SafeCore v3.0 calcula el RMS de la aceleración dinámica
(diferencia respecto a la posición calibrada, en m/s²) sobre una ventana de
20 muestras tomadas cada 50 ms y confirma el movimiento durante 200 ms. El
Edge vuelve a clasificar cada evento con sus propios umbrales configurables
para que un cambio de criterio no exija reprogramar la placa.
"""
import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

LEVEL_LIGHT = "Light"
LEVEL_STRONG = "Strong"

# Severidad que entiende el backend (RiskSituation.Severity).
BACKEND_SEVERITY = {LEVEL_LIGHT: "High", LEVEL_STRONG: "Critical"}

# Con el acelerómetro en ±2 g la aceleración dinámica no puede superar unos
# 70 m/s²; se deja margen y se rechaza todo lo que esté fuera de rango físico.
MAX_ACCELERATION_MS2 = 100.0
MAX_DURATION_MS = 600_000
MAX_AGE_MS = 7 * 24 * 3600 * 1000


class SeismicEventError(ValueError):
    pass


@dataclass(frozen=True)
class SeismicMeasurement:
    event_id: str
    rms_ms2: float
    peak_ms2: float
    duration_ms: int
    sample_count: int
    local_level: int | None
    detected_at: datetime
    fingerprint: str


def _number(raw: dict, name: str, minimum: float, maximum: float) -> float:
    value = raw.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise SeismicEventError(f"{name} debe ser un número finito")
    if not minimum <= value <= maximum:
        raise SeismicEventError(f"{name} debe estar entre {minimum} y {maximum}")
    return float(value)


def _integer(raw: dict, name: str, minimum: int, maximum: int, required: bool = True) -> int | None:
    if name not in raw or raw.get(name) is None:
        if required:
            raise SeismicEventError(f"{name} es obligatorio")
        return None
    value = _number(raw, name, minimum, maximum)
    if int(value) != value:
        raise SeismicEventError(f"{name} debe ser entero")
    return int(value)


def parse(raw: dict, expected_device: str, now: datetime | None = None) -> SeismicMeasurement:
    """Valida el cuerpo enviado por el ESP32 y calcula la hora del evento."""
    current = now or datetime.now(timezone.utc)
    if not isinstance(raw, dict):
        raise SeismicEventError("Se requiere un objeto JSON")
    if raw.get("device_id") != expected_device:
        raise SeismicEventError("device_id no coincide con el dispositivo configurado")
    try:
        UUID(expected_device)
    except (ValueError, AttributeError) as exc:
        raise SeismicEventError("device_id debe ser UUID") from exc
    event_id = raw.get("event_id")
    if not isinstance(event_id, str) or not 1 <= len(event_id) <= 128 or not event_id.isascii():
        raise SeismicEventError("event_id debe tener de 1 a 128 caracteres ASCII")

    rms = _number(raw, "rms_ms2", 0, MAX_ACCELERATION_MS2)
    peak = _number(raw, "peak_ms2", 0, MAX_ACCELERATION_MS2)
    if peak + 1e-6 < rms:
        raise SeismicEventError("peak_ms2 no puede ser menor que rms_ms2")
    duration = _integer(raw, "duration_ms", 0, MAX_DURATION_MS)
    samples = _integer(raw, "sample_count", 1, 100_000)
    local_level = _integer(raw, "local_level", 1, 2, required=False)

    captured = raw.get("captured_at")
    age_ms = _integer(raw, "age_ms", 0, MAX_AGE_MS, required=False)
    if captured is not None:
        if not isinstance(captured, str):
            raise SeismicEventError("captured_at debe ser ISO 8601 con zona horaria")
        try:
            detected = datetime.fromisoformat(captured.replace("Z", "+00:00"))
        except ValueError as exc:
            raise SeismicEventError("captured_at inválido") from exc
        if detected.utcoffset() is None:
            raise SeismicEventError("captured_at necesita zona horaria")
        detected = detected.astimezone(timezone.utc)
    else:
        # El ESP32 no tiene reloj de tiempo real: informa cuántos ms lleva el
        # evento en su cola. Sin ese dato se usa la hora de recepción.
        detected = current - timedelta(milliseconds=age_ms or 0)
    if detected > current + timedelta(minutes=5):
        raise SeismicEventError("captured_at no puede superar cinco minutos en el futuro")

    # age_ms cambia en cada reintento: no forma parte de la huella.
    canonical = json.dumps({
        "rms": round(rms, 4), "peak": round(peak, 4), "duration": duration,
        "samples": samples, "level": local_level,
        "captured": captured,
    }, sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(canonical.encode()).hexdigest()
    return SeismicMeasurement(event_id, rms, peak, duration, samples, local_level, detected, fingerprint)


def classify(measurement: SeismicMeasurement, criteria: dict) -> str | None:
    """Devuelve Light, Strong o None si el movimiento no alcanza los umbrales."""
    if measurement.duration_ms < criteria["MIN_DURATION_MS"]:
        return None
    if measurement.rms_ms2 >= criteria["STRONG_MS2"]:
        return LEVEL_STRONG
    if measurement.rms_ms2 >= criteria["LIGHT_MS2"]:
        return LEVEL_LIGHT
    return None


def level_rank(level: str | None) -> int:
    return {None: 0, LEVEL_LIGHT: 1, LEVEL_STRONG: 2}.get(level, 0)


def iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def backend_payload(device_id: str, event_id: str, level: str, rms: float, peak: float,
                    duration_ms: int, sample_count: int, detected_at: datetime,
                    component_id: str | None = None) -> dict:
    """Contrato de POST /api/edge/events del backend SafeCore."""
    payload = {
        "deviceId": device_id,
        "eventId": event_id,
        "eventType": "Earthquake",
        "level": level,
        "severity": BACKEND_SEVERITY[level],
        "detectedAt": iso_utc(detected_at),
        "rmsAcceleration": round(rms, 3),
        "peakAcceleration": round(peak, 3),
        "durationMs": duration_ms,
        "sampleCount": sample_count,
    }
    if component_id:
        payload["componentId"] = component_id
    return payload
