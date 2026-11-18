"""Pruebas de la ingesta local y la sincronización sin hardware ni Internet."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app import create_app
from config import read_actuator_component_ids, read_sensor_component_ids, read_settings
from shared.infrastructure.database import db
from sync.client import CloudError, SafeCoreClient
from sync.health import build_component_health
from sync.service import process_once
from telemetry.infrastructure.models import SensorReading

DEVICE = "12345678-1234-4234-8234-123456789abc"
KEY = "clave-local-de-prueba"
COMPONENTS = {
    "Temperature": "a1111111-1111-4111-8111-111111111111",
    "Gas": "b2222222-2222-4222-8222-222222222222",
    "Accelerometer": "c3333333-3333-4333-8333-333333333333",
}
ACTUATORS = {
    "Led": "d4444444-4444-4444-8444-444444444444",
    "Buzzer": "e5555555-5555-4555-8555-555555555555",
    "Servo": "f6666666-6666-4666-8666-666666666666",
}


class FakeCloud:
    def __init__(self):
        self.fail = None
        self.received = []

    def send_reading(self, payload):
        if self.fail:
            raise self.fail
        self.received.append(payload)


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


class EdgeTests(unittest.TestCase):
    def setUp(self):
        test_root = Path(__file__).resolve().parent / "tmp"
        test_root.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=test_root)
        self.settings = {
            "DEVICE_ID": DEVICE, "EDGE_API_KEY": KEY,
            "DB_PATH": str(Path(self.temp.name) / "edge.sqlite3"),
        }
        self.app = create_app(self.settings)
        self.client = self.app.test_client()
        self.headers = {"X-API-Key": KEY}

    def tearDown(self):
        if not db.is_closed():
            db.close()
        self.temp.cleanup()

    def post(self, event="evento-1", value=25.5, headers=None):
        return self.client.post("/api/v1/sensor-readings", headers=self.headers if headers is None else headers,
                                json={"device_id": DEVICE, "event_id": event,
                                      "sensor_type": "Temperature", "measured_value": value})

    def test_auth_idempotence_and_restart(self):
        self.assertEqual(self.post(headers={}).status_code, 401)
        self.assertEqual(self.post().status_code, 201)
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(self.post(value=26).status_code, 409)
        self.app = create_app(self.settings)
        self.client = self.app.test_client()
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(SensorReading.select().count(), 1)

    def test_offline_retry_then_delivery(self):
        self.assertEqual(self.post().status_code, 201)
        cloud = FakeCloud()
        cloud.fail = CloudError("sin conexión")
        self.assertTrue(process_once(cloud))
        row = SensorReading.get()
        self.assertEqual(row.status, "pending")
        self.assertEqual(row.attempts, 1)
        row.next_attempt_at = None
        row.save()
        cloud.fail = None
        self.assertTrue(process_once(cloud))
        self.assertEqual(SensorReading.get().status, "delivered")
        self.assertEqual(len(cloud.received), 1)
        self.assertEqual(cloud.received[0]["deviceId"], DEVICE)
        self.assertEqual(cloud.received[0]["sensorType"], "Temperature")
        self.assertIn("capturedAt", cloud.received[0])

    def test_validation_and_permanent_rejection(self):
        invalid = self.client.post("/api/v1/sensor-readings", headers=self.headers,
                                   json={"device_id": DEVICE, "event_id": "gas-1",
                                         "sensor_type": "Gas", "measured_value": 5000,
                                         "digital_alarm": True})
        self.assertEqual(invalid.status_code, 400)
        valid = self.client.post("/api/v1/sensor-readings", headers=self.headers,
                                 json={"device_id": DEVICE, "event_id": "gas-1",
                                       "sensor_type": "Gas", "measured_value": 300,
                                       "digital_alarm": False})
        self.assertEqual(valid.status_code, 201)
        cloud = FakeCloud()
        cloud.fail = CloudError("contrato inválido", 400)
        self.assertTrue(process_once(cloud))
        self.assertEqual(SensorReading.get().status, "rejected")
        self.assertFalse(process_once(cloud))

    def test_accelerometer_payload_and_status_auth(self):
        result = self.client.post("/api/v1/sensor-readings", headers=self.headers,
                                  json={"device_id": DEVICE, "event_id": "accel-1",
                                        "sensor_type": "Accelerometer", "axis_x": 1,
                                        "axis_y": -2, "axis_z": 16384})
        self.assertEqual(result.status_code, 201)
        payload = json.loads(SensorReading.get().payload)
        self.assertEqual((payload["axisX"], payload["axisY"], payload["axisZ"]), (1, -2, 16384))
        path = "/api/v1/status?device_id=" + DEVICE
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.get(path, headers=self.headers).json["pending"], 1)

    def test_sensor_readings_are_associated_at_gateway(self):
        self.settings["SENSOR_COMPONENT_IDS"] = COMPONENTS
        self.app = create_app(self.settings)
        self.client = self.app.test_client()
        samples = [
            ("Temperature", {"measured_value": 25.5}),
            ("Gas", {"measured_value": 300, "digital_alarm": False}),
            ("Accelerometer", {"axis_x": 1, "axis_y": -2, "axis_z": 16384}),
        ]
        for index, (kind, fields) in enumerate(samples):
            response = self.client.post("/api/v1/sensor-readings", headers=self.headers,
                                        json={"device_id": DEVICE, "event_id": f"sensor-{index}",
                                              "sensor_type": kind, **fields})
            self.assertEqual(response.status_code, 201)
        cloud = FakeCloud()
        for _ in samples:
            self.assertTrue(process_once(cloud))
        self.assertEqual(
            {reading["sensorType"]: reading["componentId"] for reading in cloud.received},
            COMPONENTS,
        )

    def test_component_configuration_requires_three_distinct_uuids(self):
        names = ("SAFECORE_TEMPERATURE_COMPONENT_ID", "SAFECORE_GAS_COMPONENT_ID",
                 "SAFECORE_ACCELEROMETER_COMPONENT_ID")
        with patch.dict(os.environ, dict(zip(names, COMPONENTS.values())), clear=True):
            self.assertEqual(read_sensor_component_ids(), COMPONENTS)
        with patch.dict(os.environ, {names[0]: COMPONENTS["Temperature"]}, clear=True):
            with self.assertRaises(ValueError):
                read_sensor_component_ids()
        with patch.dict(os.environ, dict(zip(names, ["no-es-uuid", *list(COMPONENTS.values())[1:]])), clear=True):
            with self.assertRaises(ValueError):
                read_sensor_component_ids()
        with patch.dict(os.environ, dict(zip(names, [COMPONENTS["Temperature"]] * 3)), clear=True):
            with self.assertRaises(ValueError):
                read_sensor_component_ids()
        with patch.dict(os.environ, {
            **dict(zip(names, COMPONENTS.values())),
            "SAFECORE_DEVICE_ID": COMPONENTS["Temperature"],
        }, clear=True):
            with self.assertRaises(ValueError):
                read_settings()
        actuator_names = ("SAFECORE_LED_COMPONENT_ID", "SAFECORE_BUZZER_COMPONENT_ID",
                          "SAFECORE_SERVO_COMPONENT_ID")
        with patch.dict(os.environ, dict(zip(actuator_names, ACTUATORS.values())), clear=True):
            self.assertEqual(read_actuator_component_ids(), ACTUATORS)

    def test_health_reports_recent_sensors_without_claiming_actuators_work(self):
        self.settings["SENSOR_COMPONENT_IDS"] = COMPONENTS
        self.settings["ACTUATOR_COMPONENT_IDS"] = ACTUATORS
        self.app = create_app(self.settings)
        self.client = self.app.test_client()
        self.assertEqual(self.post(event="temp-ok").status_code, 201)
        for index, (kind, fields) in enumerate([
            ("Gas", {"measured_value": 300, "digital_alarm": False}),
            ("Accelerometer", {"axis_x": 1, "axis_y": -2, "axis_z": 16384}),
        ]):
            response = self.client.post("/api/v1/sensor-readings", headers=self.headers,
                                        json={"device_id": DEVICE, "event_id": f"health-{index}",
                                              "sensor_type": kind, **fields})
            self.assertEqual(response.status_code, 201)
        report = build_component_health(self.settings)
        self.assertEqual({entry["componentId"]: entry["status"] for entry in report}, {
            **{component_id: "Ok" for component_id in COMPONENTS.values()},
            **{component_id: "Disconnected" for component_id in ACTUATORS.values()},
        })
        self.assertEqual(self.post(event="temp-fault", value=-127).status_code, 201)
        report = build_component_health(self.settings)
        self.assertEqual(report[0], {"componentId": COMPONENTS["Temperature"], "status": "Fault"})
        stale = build_component_health(self.settings, datetime.now(timezone.utc) + timedelta(seconds=91))
        self.assertTrue(all(entry["status"] == "Disconnected" for entry in stale))

    def test_cloud_token_and_create_contract(self):
        calls = []

        def reply(request, timeout):
            calls.append((request.full_url, json.loads(request.data), request.headers))
            if request.full_url.endswith("/device-token"):
                return FakeHttpResponse(200, b'{"accessToken":"jwt","expiresInSeconds":900}')
            return FakeHttpResponse(201, b'{"id":"reading-id"}')

        cloud = SafeCoreClient("https://backend.example", DEVICE, "backend-secret")
        with patch("sync.client.urlopen", side_effect=reply):
            cloud.send_reading({"deviceId": DEVICE, "sensorType": "Temperature"})
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1], {"deviceId": DEVICE, "secret": "backend-secret"})
        self.assertEqual(calls[1][2]["Authorization"], "Bearer jwt")

    def test_health_request_sends_component_statuses(self):
        calls = []

        def reply(request, timeout):
            calls.append((request.full_url, json.loads(request.data)))
            if request.full_url.endswith("/device-token"):
                return FakeHttpResponse(200, b'{"accessToken":"jwt","expiresInSeconds":900}')
            return FakeHttpResponse(204, b"")

        report = [{"componentId": COMPONENTS["Temperature"], "status": "Ok"}]
        cloud = SafeCoreClient("https://backend.example", DEVICE, "backend-secret")
        with patch("sync.client.urlopen", side_effect=reply):
            cloud.heartbeat(report)
        self.assertEqual(calls[1], (
            f"https://backend.example/api/devices/{DEVICE}/health", {"components": report},
        ))


if __name__ == "__main__":
    unittest.main()
