"""Caso de uso: recibir, clasificar, deduplicar y encolar eventos sísmicos."""
import json
from datetime import datetime, timedelta, timezone

from peewee import IntegrityError

from shared.infrastructure.database import db
from seismic.domain.event import (backend_payload, classify, level_rank, parse)
from seismic.infrastructure.models import SeismicEvent


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def receive(raw: dict, device_id: str, criteria: dict,
            accelerometer_component_id: str | None = None,
            now: datetime | None = None) -> tuple[int, dict]:
    measurement = parse(raw, device_id, now)
    existing = SeismicEvent.get_or_none(SeismicEvent.device == device_id,
                                        SeismicEvent.event_id == measurement.event_id)
    if existing is not None:
        return _replay(existing, measurement.fingerprint)

    level = classify(measurement, criteria)
    with db.atomic():
        status = "pending" if level else "discarded"
        merged_into = None
        if level:
            window_start = measurement.detected_at - timedelta(seconds=criteria["MERGE_SECONDS"])
            recent = (SeismicEvent.select()
                      .where((SeismicEvent.device == device_id)
                             & (SeismicEvent.status.in_(["pending", "delivered"]))
                             & (SeismicEvent.detected_at >= window_start)
                             & (SeismicEvent.detected_at <= measurement.detected_at + timedelta(seconds=1)))
                      .order_by(SeismicEvent.detected_at.desc()).first())
            if recent is not None:
                if recent.status == "pending":
                    # Aún no salió del Edge: se actualiza con los valores máximos.
                    _absorb(recent, measurement, level, device_id, accelerometer_component_id)
                    status, merged_into = "merged", recent.id
                elif level_rank(level) <= level_rank(recent.level):
                    # Ya se notificó este movimiento con igual o mayor nivel.
                    status, merged_into = "merged", recent.id
                # Si el nivel sube (leve -> fuerte) se envía como evento nuevo;
                # el backend lo agrupa con la alerta abierta y la escala.

        payload = None
        if status == "pending":
            payload = json.dumps(backend_payload(
                device_id, measurement.event_id, level, measurement.rms_ms2, measurement.peak_ms2,
                measurement.duration_ms, measurement.sample_count, measurement.detected_at,
                accelerometer_component_id), separators=(",", ":"))
        try:
            row = SeismicEvent.create(
                device=device_id, event_id=measurement.event_id, fingerprint=measurement.fingerprint,
                level=level, local_level=measurement.local_level, rms_ms2=measurement.rms_ms2,
                peak_ms2=measurement.peak_ms2, duration_ms=measurement.duration_ms,
                sample_count=measurement.sample_count, detected_at=measurement.detected_at,
                merged_into=merged_into, payload=payload, status=status)
        except IntegrityError:
            row = SeismicEvent.get(SeismicEvent.device == device_id,
                                   SeismicEvent.event_id == measurement.event_id)
            return _replay(row, measurement.fingerprint)
    return 201, _view(row)


def _absorb(target: SeismicEvent, measurement, level: str, device_id: str,
            component_id: str | None) -> None:
    target.rms_ms2 = max(target.rms_ms2, measurement.rms_ms2)
    target.peak_ms2 = max(target.peak_ms2, measurement.peak_ms2)
    target.duration_ms = max(target.duration_ms, measurement.duration_ms)
    target.sample_count = max(target.sample_count, measurement.sample_count)
    if level_rank(level) > level_rank(target.level):
        target.level = level
    target.payload = json.dumps(backend_payload(
        device_id, target.event_id, target.level, target.rms_ms2, target.peak_ms2,
        target.duration_ms, target.sample_count, _aware(target.detected_at), component_id),
        separators=(",", ":"))
    target.save()


def _replay(row: SeismicEvent, fingerprint: str) -> tuple[int, dict]:
    if row.fingerprint != fingerprint:
        return 409, {"error": "event_id ya existe con un evento diferente"}
    return 200, _view(row)


def _view(row: SeismicEvent) -> dict:
    return {"event_id": row.event_id, "status": row.status, "level": row.level,
            "merged_into": row.merged_into}
