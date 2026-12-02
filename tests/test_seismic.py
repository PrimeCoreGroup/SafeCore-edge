"""Pruebas del flujo sísmico ESP32 -> Edge -> backend (sin hardware ni Internet)."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app import create_app
from config import read_seismic_settings
from shared.infrastructure.database import db
from seismic.infrastructure.models import SeismicEvent
from sync.client import CloudError, SafeCoreClient
from sync.service import process_once
from telemetry.infrastructure.models import SensorReading

DEVICE = "12345678-1234-4234-8234-123456789abc"
KEY = "clave-local-de-prueba"
ACCEL = "c3333333-3333-4333-8333-333333333333"


class FakeCloud:
    def __init__(self):
        self.fail = None
        self.events = []
        self.readings = []

    def send_event(self, payload):
        if self.fail:
            raise self.fail
        self.events.append(payload)

    def send_reading(self, payload):
        if self.fail:
            raise self.fail
        self.readings.append(payload)


class FakeHttpResponse:
    def __init__(self, status, payload):
        self.status = status
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.payload


class SeismicTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parent / "tmp"
        root.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=root)
        self.settings = {
            "DEVICE_ID": DEVICE, "EDGE_API_KEY": KEY,
            "DB_PATH": str(Path(self.temp.name) / "edge.sqlite3"),
            "SENSOR_COMPONENT_IDS": {
                "Temperature": "a1111111-1111-4111-8111-111111111111",
                "Gas": "b2222222-2222-4222-8222-222222222222",
                "Accelerometer": ACCEL,
            },
        }
        self.app = create_app(self.settings)
        self.client = self.app.test_client()
        self.headers = {"X-API-Key": KEY}

    def tearDown(self):
        if not db.is_closed():
            db.close()
        self.temp.cleanup()

    def event(self, event_id="sismo-1", rms=3.1, peak=4.0, duration=250, level=1,
              headers=None, **extra):
        body = {"device_id": DEVICE, "event_id": event_id, "rms_ms2": rms, "peak_ms2": peak,
                "duration_ms": duration, "sample_count": 20, "local_level": level, **extra}
        return self.client.post("/api/v1/seismic-events",
                                headers=self.headers if headers is None else headers, json=body)

    def test_requires_local_key_and_valid_body(self):
        self.assertEqual(self.event(headers={}).status_code, 401)
        self.assertEqual(self.event(rms=-1).status_code, 400)
        self.assertEqual(self.event(rms=6, peak=5).status_code, 400)
        self.assertEqual(self.event(duration=1.5).status_code, 400)
        self.assertEqual(self.event(rms=float("nan")).status_code, 400)
        self.assertEqual(SeismicEvent.select().count(), 0)

    def test_classification_uses_configurable_thresholds(self):
        light = self.event("leve", rms=3.0, peak=3.5)
        strong = self.event("fuerte", rms=6.2, peak=9.0, level=2,
                            age_ms=int(timedelta(minutes=5).total_seconds() * 1000))
        small = self.event("pequeno", rms=1.0, peak=1.4)
        short = self.event("breve", rms=3.0, peak=3.2, duration=50,
                           age_ms=int(timedelta(minutes=10).total_seconds() * 1000))
        self.assertEqual((light.status_code, light.json["level"], light.json["status"]),
                         (201, "Light", "pending"))
        self.assertEqual((strong.json["level"], strong.json["status"]), ("Strong", "pending"))
        self.assertEqual((small.json["level"], small.json["status"]), (None, "discarded"))
        self.assertEqual((short.json["level"], short.json["status"]), (None, "discarded"))

    def test_environment_thresholds_are_validated(self):
        with patch.dict("os.environ", {"EDGE_SEISMIC_LIGHT_MS2": "3", "EDGE_SEISMIC_STRONG_MS2": "6"}, clear=True):
            self.assertEqual(read_seismic_settings()["STRONG_MS2"], 6.0)
        with patch.dict("os.environ", {"EDGE_SEISMIC_LIGHT_MS2": "7", "EDGE_SEISMIC_STRONG_MS2": "6"}, clear=True):
            with self.assertRaises(ValueError):
                read_seismic_settings()
        with patch.dict("os.environ", {"EDGE_SEISMIC_MERGE_SECONDS": "-1"}, clear=True):
            with self.assertRaises(ValueError):
                read_seismic_settings()

    def test_retry_is_idempotent_even_if_queue_age_changes(self):
        self.assertEqual(self.event(age_ms=10).status_code, 201)
        self.assertEqual(self.event(age_ms=4000).status_code, 200)
        self.assertEqual(self.event(rms=3.3, peak=4.0).status_code, 409)
        self.assertEqual(SeismicEvent.select().count(), 1)

    def test_repeated_shaking_is_merged_and_escalation_is_forwarded(self):
        self.assertEqual(self.event("a", rms=3.0, peak=3.5).json["status"], "pending")
        # Repetición del mismo movimiento mientras el primero sigue en cola: se agrupa.
        merged = self.event("b", rms=3.4, peak=4.8)
        self.assertEqual(merged.json["status"], "merged")
        first = SeismicEvent.get(SeismicEvent.event_id == "a")
        self.assertAlmostEqual(first.peak_ms2, 4.8)
        cloud = FakeCloud()
        self.assertTrue(process_once(cloud))
        self.assertEqual(len(cloud.events), 1)
        self.assertEqual(cloud.events[0]["peakAcceleration"], 4.8)
        # Ya entregado: otra repetición leve no genera otra alerta...
        self.assertEqual(self.event("c", rms=2.8, peak=3.0).json["status"], "merged")
        # ...pero si el movimiento pasa a fuerte se envía para escalar la alerta.
        self.assertEqual(self.event("d", rms=5.5, peak=7.0, level=2).json["status"], "pending")
        self.assertTrue(process_once(cloud))
        self.assertFalse(process_once(cloud))
        self.assertEqual([e["level"] for e in cloud.events], ["Light", "Strong"])
        self.assertEqual(cloud.events[1]["severity"], "Critical")

    def test_events_have_priority_and_survive_backend_outage(self):
        self.client.post("/api/v1/sensor-readings", headers=self.headers,
                         json={"device_id": DEVICE, "event_id": "t-1",
                               "sensor_type": "Temperature", "measured_value": 24.0})
        self.assertEqual(self.event().status_code, 201)
        cloud = FakeCloud()
        cloud.fail = CloudError("sin conexión")
        self.assertTrue(process_once(cloud))
        row = SeismicEvent.get()
        self.assertEqual((row.status, row.attempts), ("pending", 1))
        self.assertLessEqual(row.next_attempt_at - datetime.now(timezone.utc), timedelta(seconds=16))
        # Mientras el evento espera su reintento, la lectura también espera.
        self.assertTrue(process_once(cloud))
        self.assertEqual(SensorReading.get().status, "pending")
        # Al recuperar la conexión el evento sale primero y una sola vez.
        SeismicEvent.update(next_attempt_at=None).execute()
        SensorReading.update(next_attempt_at=None).execute()
        cloud.fail = None
        self.assertTrue(process_once(cloud))
        self.assertTrue(process_once(cloud))
        self.assertFalse(process_once(cloud))
        self.assertEqual(len(cloud.events), 1)
        self.assertEqual(len(cloud.readings), 1)
        payload = cloud.events[0]
        self.assertEqual(payload["deviceId"], DEVICE)
        self.assertEqual(payload["eventId"], "sismo-1")
        self.assertEqual(payload["eventType"], "Earthquake")
        self.assertEqual(payload["componentId"], ACCEL)
        self.assertTrue(payload["detectedAt"].endswith("Z"))

    def test_rate_limit_is_retried_but_contract_errors_are_rejected(self):
        self.event("x")
        cloud = FakeCloud()
        cloud.fail = CloudError("HTTP 429", 429)
        process_once(cloud)
        self.assertEqual(SeismicEvent.get().status, "pending")
        SeismicEvent.update(next_attempt_at=None).execute()
        cloud.fail = CloudError("HTTP 400", 400)
        process_once(cloud)
        self.assertEqual(SeismicEvent.get().status, "rejected")

    def test_status_reports_event_counts(self):
        self.event("a")
        self.event("b", rms=0.5, peak=0.6)
        status = self.client.get("/api/v1/status?device_id=" + DEVICE, headers=self.headers).json
        self.assertEqual(status["seismic_events"]["pending"], 1)
        self.assertEqual(status["seismic_events"]["discarded"], 1)

    def test_reading_age_sets_capture_time_without_breaking_idempotence(self):
        body = {"device_id": DEVICE, "event_id": "acc-1", "sensor_type": "Accelerometer",
                "axis_x": 10, "axis_y": -20, "axis_z": 16384, "age_ms": 60_000}
        self.assertEqual(self.client.post("/api/v1/sensor-readings", headers=self.headers, json=body).status_code, 201)
        body["age_ms"] = 75_000
        self.assertEqual(self.client.post("/api/v1/sensor-readings", headers=self.headers, json=body).status_code, 200)
        captured = json.loads(SensorReading.get().payload)["capturedAt"]
        age = datetime.now(timezone.utc) - datetime.fromisoformat(captured.replace("Z", "+00:00"))
        self.assertGreater(age, timedelta(seconds=55))

    def test_cloud_event_contract(self):
        calls = []

        def reply(request, timeout):
            calls.append((request.full_url, json.loads(request.data)))
            if request.full_url.endswith("/device-token"):
                return FakeHttpResponse(200, b'{"accessToken":"jwt","expiresInSeconds":900}')
            return FakeHttpResponse(200, b'{"alertId":"a","duplicate":true}')

        cloud = SafeCoreClient("https://backend.example", DEVICE, "backend-secret")
        with patch("sync.client.urlopen", side_effect=reply):
            body = cloud.send_event({"deviceId": DEVICE, "eventId": "e"})
        self.assertEqual(calls[1][0], "https://backend.example/api/edge/events")
        self.assertTrue(body["duplicate"])


if __name__ == "__main__":
    unittest.main()
