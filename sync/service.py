"""Cola durable: reintenta cortes y conserva errores permanentes para inspección.

Los eventos sísmicos tienen prioridad sobre las lecturas periódicas: tras una
desconexión, la alerta se entrega antes que el historial acumulado.
"""
import json
import logging
import time
from datetime import datetime, timedelta, timezone

from shared.infrastructure.database import db
from seismic.infrastructure.models import SeismicEvent
from sync.client import CloudError, SafeCoreClient
from sync.health import build_component_health
from telemetry.infrastructure.models import SensorReading

log = logging.getLogger(__name__)


def _next_due(model, now: datetime):
    return (model.select()
            .where((model.status == "pending") &
                   ((model.next_attempt_at.is_null(True)) |
                    (model.next_attempt_at <= now)))
            .order_by(model.id).first())


def _deliver(row, send, label: str, now: datetime) -> None:
    try:
        send(json.loads(row.payload))
    except CloudError as exc:
        row.attempts += 1
        row.last_error = str(exc)[:500]
        if exc.status is not None and 400 <= exc.status < 500 and exc.status not in (401, 408, 429):
            row.status = "rejected"
            row.next_attempt_at = None
            log.error("%s %s rechazado: %s", label, row.event_id, exc)
        else:
            delay = min(300, 5 * 2 ** min(row.attempts - 1, 6))
            if label == "Evento sísmico":
                # Una alerta no espera cinco minutos: reintento máximo cada 15 s.
                delay = min(delay, 15)
            row.next_attempt_at = now + timedelta(seconds=delay)
            log.warning("%s %s pendiente: %s", label, row.event_id, exc)
    else:
        row.status = "delivered"
        row.delivered_at = datetime.now(timezone.utc)
        row.next_attempt_at = None
        row.last_error = None
        log.info("%s %s entregado", label, row.event_id)
    row.save()


def process_once(client: SafeCoreClient) -> bool:
    """Procesa un elemento elegible; True indica que hubo trabajo."""
    with db.connection_context():
        now = datetime.now(timezone.utc)
        event = _next_due(SeismicEvent, now)
        if event is not None:
            _deliver(event, client.send_event, "Evento sísmico", now)
            return True
        row = _next_due(SensorReading, now)
        if row is None:
            return False
        _deliver(row, client.send_reading, "Lectura", now)
        return True


def run_worker(settings: dict) -> None:
    client = SafeCoreClient(settings["API_BASE_URL"], settings["DEVICE_ID"],
                            settings.get("DEVICE_SECRET", ""))
    last_heartbeat = 0.0
    while True:
        try:
            if time.monotonic() - last_heartbeat >= 30 and settings.get("DEVICE_SECRET"):
                last_heartbeat = time.monotonic()
                try:
                    client.heartbeat(build_component_health(settings))
                except CloudError as exc:
                    log.warning("Heartbeat pendiente: %s", exc)
            if process_once(client):
                continue
        except Exception:
            log.exception("Error inesperado en sincronización")
        time.sleep(settings.get("SYNC_INTERVAL", 5))
