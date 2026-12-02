"""Prueba E2E sin hardware: simulador de ESP32 -> Edge real (app.py) -> backend simulado (HTTPS).

Ejecuta el servicio Edge tal como se usa en la maqueta (proceso, hilo de
sincronización, SQLite) y envía exactamente los cuerpos que produce
EdgeTransport.h. Comprueba clasificación, agrupación, prioridad de eventos,
desconexión con el backend y ausencia de duplicados.

Uso:  python tests/e2e/run_e2e.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = sys.executable
DEVICE = "6f1c2a3b-4d5e-4f60-8a71-92b3c4d5e6f7"
ACCEL = "c3333333-3333-4333-8333-333333333333"
KEY = "clave-local-e2e-0123456789"
SECRET = "secreto-backend-e2e-0123456789abcdef0123"
EDGE = "http://127.0.0.1:5057"
BACKEND = "https://localhost:8457"
NONCE = "8F3A1C2B9D0E4F11"
RESULTS = []


def check(name, condition, detail=""):
    RESULTS.append((name, bool(condition), detail))
    print(("  OK   " if condition else "  FAIL ") + name + (f"  [{detail}]" if detail and not condition else ""))


def http(method, url, body=None, headers=None, ctx=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         urllib.request.HTTPSHandler(context=ctx))
    try:
        with opener.open(req, timeout=5) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, (json.loads(raw) if raw else None)


class Esp32:
    """Reproduce los cuerpos JSON de EdgeTransport.h."""
    def __init__(self):
        self.seq = 0

    def next_id(self):
        self.seq += 1
        return f"{NONCE}-{self.seq:08X}"

    def reading(self, kind, age_ms=50, event_id=None, **fields):
        body = {"device_id": DEVICE, "event_id": event_id or self.next_id(), "age_ms": age_ms,
                "sensor_type": kind, **fields}
        return body, http("POST", EDGE + "/api/v1/sensor-readings", body, {"X-API-Key": KEY})

    def seismic(self, rms, peak, level, duration=250, age_ms=40, event_id=None):
        body = {"device_id": DEVICE, "event_id": event_id or self.next_id(), "rms_ms2": rms,
                "peak_ms2": peak, "duration_ms": duration, "sample_count": 20,
                "local_level": level, "age_ms": age_ms}
        return body, http("POST", EDGE + "/api/v1/seismic-events", body, {"X-API-Key": KEY})


def wait_for(predicate, timeout=40, step=0.5):
    end = time.time() + timeout
    while time.time() < end:
        value = predicate()
        if value:
            return value
        time.sleep(step)
    return predicate()


def main():
    import ssl
    work = Path(tempfile.mkdtemp(prefix="safecore-e2e-"))
    cert, key = work / "cert.pem", work / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    ctx = ssl.create_default_context(cafile=str(cert))
    env = {**os.environ, "NO_PROXY": "localhost,127.0.0.1", "no_proxy": "localhost,127.0.0.1"}
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        env.pop(k, None)

    backend = subprocess.Popen([PY, "-I", str(ROOT / "tests/e2e/mock_backend.py"), "--port", "8457",
                                "--cert", str(cert), "--key", str(key), "--device", DEVICE,
                                "--secret", SECRET], env=env, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
    edge_env = {**env, "SSL_CERT_FILE": str(cert), "SAFECORE_DEVICE_ID": DEVICE,
                "EDGE_DEVICE_API_KEY": KEY, "SAFECORE_DEVICE_SECRET": SECRET,
                "SAFECORE_API_BASE_URL": BACKEND, "EDGE_DB_PATH": str(work / "edge.sqlite3"),
                "EDGE_HOST": "127.0.0.1", "EDGE_PORT": "5057", "SYNC_INTERVAL_SECONDS": "0.5",
                "SAFECORE_TEMPERATURE_COMPONENT_ID": "a1111111-1111-4111-8111-111111111111",
                "SAFECORE_GAS_COMPONENT_ID": "b2222222-2222-4222-8222-222222222222",
                "SAFECORE_ACCELEROMETER_COMPONENT_ID": ACCEL,
                "EDGE_SEISMIC_MERGE_SECONDS": "5"}
    edge_log = open(work / "edge.log", "w")
    edge = subprocess.Popen([PY, "app.py"], cwd=ROOT, env=edge_env, stdout=edge_log, stderr=subprocess.STDOUT)
    try:
        ok = wait_for(lambda: _alive(ctx), timeout=20)
        check("Edge y backend simulado en ejecución", ok)
        st = lambda: http("GET", BACKEND + "/__control/state", ctx=ctx)[1]
        esp = Esp32()

        print("\nEscenario 1: lecturas periódicas y sismo leve")
        esp.reading("Temperature", measured_value=24.5)
        esp.reading("Gas", measured_value=410, digital_alarm=False)
        esp.reading("Accelerometer", axis_x=120, axis_y=-80, axis_z=16410)
        body, (code, resp) = esp.seismic(3.1, 4.6, 1)
        check("Edge acepta el evento leve (201, pending)", code == 201 and resp["status"] == "pending", resp)
        first_id = body["event_id"]
        got = wait_for(lambda: first_id in [e["eventId"] for e in st()["events"]])
        check("Backend recibe el evento con contrato válido", got)
        event = next(e for e in st()["events"] if e["eventId"] == first_id)
        check("Nivel Light / severidad High", event["level"] == "Light" and event["severity"] == "High", event)
        check("Incluye deviceId, componentId del MPU6050 y mediciones",
              event["deviceId"] == DEVICE and event["componentId"] == ACCEL and event["peakAcceleration"] == 4.6)
        check("Lecturas periódicas entregadas", wait_for(lambda: st()["readings"] >= 3))

        print("\nEscenario 2: movimientos repetidos del mismo sismo")
        merged = [esp.seismic(3.3, 4.9, 1)[1] for _ in range(3)]
        check("Repeticiones agrupadas en el Edge (merged)", all(r[1]["status"] == "merged" for r in merged),
              [r[1] for r in merged])
        time.sleep(2)
        check("El backend no recibe notificaciones duplicadas", len(st()["events"]) == 1, len(st()["events"]))
        body, (code, resp) = esp.seismic(6.4, 9.2, 2)
        check("Escalada leve -> fuerte se reenvía", resp["status"] == "pending", resp)
        check("Backend recibe la escalada Strong/Critical",
              wait_for(lambda: any(e["level"] == "Strong" for e in st()["events"])))

        print("\nEscenario 3: reintento del ESP32 tras perder la respuesta HTTP")
        body, (code, resp) = esp.seismic(4.0, 5.0, 1, age_ms=10_000_000 % 600_000 + 60_000)
        retry_code = esp.seismic(4.0, 5.0, 1, age_ms=70_000, event_id=body["event_id"])[1][0]
        check("Reintento idéntico responde 200 sin crear otro evento", retry_code == 200, retry_code)
        bad = esp.seismic(4.5, 5.0, 1, event_id=body["event_id"])[1][0]
        check("Mismo event_id con otros datos responde 409", bad == 409, bad)

        print("\nEscenario 4: movimiento pequeño")
        _, (code, resp) = esp.seismic(0.8, 1.1, 1)
        check("Bajo el umbral: discarded, no se envía", resp["status"] == "discarded", resp)

        print("\nEscenario 5: desconexión Edge -> backend")
        time.sleep(6)  # nuevo movimiento: fuera de la ventana de agrupación (5 s en esta prueba)
        http("POST", BACKEND + "/__control/outage/on", ctx=ctx)
        esp.reading("Temperature", measured_value=25.0)
        esp.reading("Temperature", measured_value=25.1)
        body, (code, resp) = esp.seismic(5.6, 7.5, 2, age_ms=120)
        outage_id = body["event_id"]
        check("Sin backend, el Edge acepta y guarda el evento", code == 201 and resp["status"] == "pending", resp)
        time.sleep(3)
        status = http("GET", EDGE + f"/api/v1/status?device_id={DEVICE}", headers={"X-API-Key": KEY})[1]
        check("Evento pendiente en la cola local durante la caída", status["seismic_events"]["pending"] >= 1, status)
        http("POST", BACKEND + "/__control/outage/off", ctx=ctx)
        delivered = wait_for(lambda: outage_id in [e["eventId"] for e in st()["events"]], timeout=30)
        check("Al volver la conexión el evento se sincroniza", delivered)
        state = st()
        check("Entregado una sola vez (sin duplicados)", state["event_calls"].count(outage_id) == 1,
              state["event_calls"].count(outage_id))
        status = wait_for(lambda: (lambda s: s if s["pending"] == 0 and s["seismic_events"]["pending"] == 0 else None)(
            http("GET", EDGE + f"/api/v1/status?device_id={DEVICE}", headers={"X-API-Key": KEY})[1]), timeout=30)
        check("Cola local vacía tras sincronizar", bool(status), status)
        check("Heartbeat de salud enviado al backend", st()["health"] >= 1)

        print("\nEscenario 6: autenticación del ESP32")
        code = http("POST", EDGE + "/api/v1/seismic-events",
                    {"device_id": DEVICE, "event_id": "x", "rms_ms2": 3, "peak_ms2": 4,
                     "duration_ms": 250, "sample_count": 20}, {"X-API-Key": "otra-clave"})[0]
        check("Clave local inválida -> 401", code == 401, code)
    finally:
        edge.terminate(); backend.terminate()
        edge.wait(5); backend.wait(5)
        edge_log.close()
        shutil.copy(work / "edge.log", ROOT / "tests/e2e/last_edge.log")
        shutil.rmtree(work, ignore_errors=True)

    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} comprobaciones superadas")
    return 1 if failed else 0


def _alive(ctx):
    try:
        a = http("GET", EDGE + f"/api/v1/status?device_id={DEVICE}", headers={"X-API-Key": KEY})[0] == 200
        b = http("GET", BACKEND + "/__control/state", ctx=ctx)[0] == 200
        return a and b
    except Exception:
        return False


if __name__ == "__main__":
    sys.exit(main())
