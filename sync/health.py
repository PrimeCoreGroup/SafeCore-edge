"""Estado de componentes inferido de señales locales recientes."""
import json
from datetime import datetime, timedelta, timezone

from shared.infrastructure.database import db
from telemetry.infrastructure.models import SensorReading


SENSOR_FRESHNESS = timedelta(seconds=90)


def build_component_health(settings: dict, now: datetime | None = None) -> list[dict[str, str]]:
    """Informa sensores observados; los actuadores siguen sin verificación física."""
    current = now or datetime.now(timezone.utc)
    sensor_ids = settings.get("SENSOR_COMPONENT_IDS") or {}
    actuator_ids = settings.get("ACTUATOR_COMPONENT_IDS") or {}
    latest: dict[str, SensorReading] = {}

    if sensor_ids:
        with db.connection_context():
            rows = (SensorReading.select()
                    .where(SensorReading.device == settings["DEVICE_ID"])
                    .order_by(SensorReading.id.desc()).limit(500))
            for row in rows:
                payload = json.loads(row.payload)
                kind = payload.get("sensorType")
                if (kind in sensor_ids and kind not in latest
                        and payload.get("componentId") == sensor_ids[kind]):
                    latest[kind] = row
                    if len(latest) == len(sensor_ids):
                        break

    components = []
    for kind, component_id in sensor_ids.items():
        row = latest.get(kind)
        if row is None:
            status = "Disconnected"
        else:
            received = row.received_at
            if received.tzinfo is None:
                received = received.replace(tzinfo=timezone.utc)
            if current - received > SENSOR_FRESHNESS:
                status = "Disconnected"
            elif kind == "Temperature" and json.loads(row.payload).get("measuredValue") == -127:
                status = "Fault"
            else:
                status = "Ok"
        components.append({"componentId": component_id, "status": status})

    components.extend({"componentId": component_id, "status": "Disconnected"}
                      for component_id in actuator_ids.values())
    return components
