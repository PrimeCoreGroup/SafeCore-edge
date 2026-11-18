"""Configuración del servicio local."""
import os
from pathlib import Path
from uuid import UUID

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent

SENSOR_COMPONENT_ENV = {
    "Temperature": "SAFECORE_TEMPERATURE_COMPONENT_ID",
    "Gas": "SAFECORE_GAS_COMPONENT_ID",
    "Accelerometer": "SAFECORE_ACCELEROMETER_COMPONENT_ID",
}


def read_sensor_component_ids() -> dict[str, str]:
    """Mapea los tipos del firmware a los componentes registrados en SafeCore."""
    values = {kind: os.getenv(name, "").strip()
              for kind, name in SENSOR_COMPONENT_ENV.items()}
    if not any(values.values()):
        return {}
    missing = [SENSOR_COMPONENT_ENV[kind] for kind, value in values.items() if not value]
    if missing:
        raise ValueError("Faltan UUID de sensores en .env: " + ", ".join(missing))
    try:
        component_ids = {kind: str(UUID(value)) for kind, value in values.items()}
    except ValueError as exc:
        raise ValueError("Los UUID de sensores en .env deben ser válidos") from exc
    if len(set(component_ids.values())) != len(component_ids):
        raise ValueError("Cada sensor debe tener un UUID de componente diferente")
    return component_ids


def read_settings() -> dict:
    load_dotenv(ROOT / ".env")
    db_path = Path(os.getenv("EDGE_DB_PATH", "data/safecore-edge.sqlite3"))
    if not db_path.is_absolute():
        db_path = ROOT / db_path
    device_id = os.getenv("SAFECORE_DEVICE_ID", "")
    sensor_component_ids = read_sensor_component_ids()
    if device_id in sensor_component_ids.values():
        raise ValueError("El UUID de un sensor no puede ser el UUID del nodo")
    return {
        "DEVICE_ID": device_id,
        "EDGE_API_KEY": os.getenv("EDGE_DEVICE_API_KEY", ""),
        "DEVICE_SECRET": os.getenv("SAFECORE_DEVICE_SECRET", ""),
        "SENSOR_COMPONENT_IDS": sensor_component_ids,
        "API_BASE_URL": os.getenv("SAFECORE_API_BASE_URL", "https://backend-safecore.onrender.com").rstrip("/"),
        "DB_PATH": str(db_path),
        "HOST": os.getenv("EDGE_HOST", "127.0.0.1"),
        "PORT": int(os.getenv("EDGE_PORT", "5000")),
        "SYNC_INTERVAL": float(os.getenv("SYNC_INTERVAL_SECONDS", "5")),
    }
