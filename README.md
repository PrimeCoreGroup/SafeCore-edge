# SafeCore Edge Service

`SafeCoreEdgeService` es una API local para recibir lecturas del ESP32 del proyecto SafeCore. Está adaptada de la [plantilla Smart Band Edge Service](https://github.com/upc-pre-202620-si572-8725-IoT/smart-band-edge-service-master): mantiene la separación por contextos y capas, la autenticación con `X-API-Key`, la persistencia en SQLite y el identificador `event_id` para reintentos.

El servicio recibe temperatura, gas y aceleración. Guarda cada lectura antes de intentar enviarla al backend de SafeCore. Si Internet falla, las lecturas permanecen en el equipo local y se sincronizan al recuperarse la conexión. El ESP32 controla el LED, el buzzer y el relé de forma independiente del servicio.

**Base del firmware:** `SafeCoreEdgeGateway.ino` es el sketch **SafeCore v3.0** de la maqueta (MPU6050 con RMS, MQ-2, DS18B20, tres servos, bocina, LEDs y relé) con el transporte añadido. Las adiciones están marcadas `EDGE`: inclusión de `EdgeTransport.h`, copia de las últimas lecturas crudas, aviso de cada evento sísmico confirmado (`edgeReportSeismic`) y arranque de la tarea de red. Pines, umbrales, bocina, servos y relé de la v3.0 no cambian. (La versión anterior del repositorio partía de un sketch previo sin servos ni detección RMS.)

## Detección sísmica (ESP32 → Edge → backend)

1. El ESP32 calcula el RMS de la aceleración dinámica (m/s², ventana de 20 muestras cada 50 ms) y confirma el movimiento durante 200 ms (umbrales de la v3.0: leve ≥ 2,5 m/s², fuerte ≥ 5,0 m/s²). La alarma local actúa de inmediato, con o sin red.
2. Envía el evento al gateway por `POST /api/v1/seismic-events` con prioridad sobre las lecturas y el mismo `event_id` en cada reintento.
3. El gateway **vuelve a clasificar** con sus umbrales configurables (`EDGE_SEISMIC_*` en `.env`), descarta lo que no los alcanza, agrupa repeticiones del mismo movimiento (`EDGE_SEISMIC_MERGE_SECONDS`) y lo guarda en SQLite antes de enviarlo.
4. El trabajador de sincronización entrega primero los eventos (`POST /api/edge/events`, reintento máximo cada 15 s) y después las lecturas. Sin Internet, todo queda en cola y se entrega al volver la conexión, sin duplicados.

Los valores de los umbrales son los configurados en la maqueta; no son magnitudes sísmicas reales. Deben calibrarse con la maqueta física.

## Alcance actual

**Implementado**

- Autenticación del ESP32 mediante `device_id` y `X-API-Key`.
- Validación y almacenamiento de lecturas `Temperature`, `Gas` y `Accelerometer`.
- Idempotencia local: un mismo `event_id` con los mismos datos no crea otra lectura.
- Cola persistente en SQLite, reintentos con espera progresiva y estado de entrega.
- Autenticación ante el backend con el secreto del dispositivo, envío de lecturas y heartbeat.
- Asociación de cada lectura con el UUID del sensor registrado, configurada en el gateway por tipo.
- Reporte de salud cada 30 segundos con los seis componentes registrados: sensores `Ok` si tienen una lectura válida de los últimos 90 segundos, `Fault` si la temperatura es `-127 °C`, y `Disconnected` si no hay señal reciente. Los actuadores permanecen `Disconnected` hasta disponer de una prueba física verificable.
- Firmware que añade envío al gateway al sketch físico original sin cambiar la lógica de las alarmas locales.

**Límites de esta versión**

- El ESP32 conserva temporalmente en RAM hasta 192 lecturas mientras no puede llegar al gateway. Se pierden si se reinicia o se llena la cola.
- Las **lecturas** periódicas siguen sin `event_id` en el backend: una respuesta perdida podría duplicar una lectura en el historial. Los **eventos sísmicos** sí son idempotentes en el backend (`deviceId` + `eventId`).
- El gateway debe permanecer encendido en la misma red local que el ESP32. La aplicación web no participa en la recepción local.
- Si aún no se configuran los tres UUID de sensores, las lecturas continúan sin `componentId` y la web puede mostrar valores por tipo sin actualizar la señal individual del sensor.

## ¿Por qué organizarlo por contextos?

La plantilla separa identidad, datos e infraestructura. En SafeCore, esto permite cambiar la validación de un sensor sin modificar cómo se comprueba la clave del ESP32 o cómo se envían las lecturas al backend.

### 1. IAM (identidad y acceso)

Registra el dispositivo local y verifica su clave. El verificador se guarda con sal y PBKDF2; la clave original no se almacena en SQLite. El servicio acepta el UUID configurado para el nodo.

### 2. Telemetría

Valida las lecturas, las convierte al contrato del backend y las guarda. Cada par `device_id` + `event_id` identifica un envío único.

### 3. Sincronización

Un proceso en segundo plano obtiene el token del backend y envía las lecturas pendientes por HTTPS. Las fallas de red se reintentan; una respuesta permanente `4xx` distinta de `401` deja la lectura como `rejected` para revisión.

## Arquitectura por capas

Los contextos `iam` y `telemetry` tienen carpetas `domain`, `application`, `infrastructure` e `interfaces`:

- **Dominio:** reglas de credenciales y de lecturas.
- **Aplicación:** casos de uso de autenticación e ingreso de datos.
- **Infraestructura:** modelos y repositorios Peewee sobre SQLite.
- **Interfaces:** rutas HTTP de Flask.

```text
SafeCoreEdgeService/
├── app.py                  # inicio y composición del servicio
├── config.py               # configuración desde .env
├── iam/                    # identidad del dispositivo local
├── telemetry/              # lecturas e idempotencia
├── sync/                   # integración con el backend SafeCore
├── shared/infrastructure/  # conexión SQLite compartida
├── firmware/SafeCoreEdgeGateway/ # sketch original + transporte añadido
├── tests/
└── requirements.txt
```

Flujo de datos:

```text
Sensores → ESP32 → alarmas locales
                └→ Wi-Fi local → API Flask → SQLite → HTTPS → backend SafeCore → app web
```

## Tecnologías

- Python 3.13, Flask, Peewee, python-dotenv y SQLite.
- Arduino IDE con soporte ESP32, ArduinoJson 7, OneWire y DallasTemperature.
- HTTP con clave local entre ESP32 y gateway; HTTPS con token entre gateway y backend.

Las dependencias Python están en [`requirements.txt`](requirements.txt). La variante del firmware está en [`firmware/SafeCoreEdgeGateway/`](firmware/SafeCoreEdgeGateway/).

## Inicio rápido

Desde esta carpeta, en PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Editar `.env` y colocar el UUID y secreto reales del nodo, una clave local larga y la URL HTTPS del backend. Iniciar:

Para relacionar las lecturas con los sensores registrados del nodo, colocar también en `.env` los UUID de los componentes `Temperature`, `Gas` y `MPU6050` en `SAFECORE_TEMPERATURE_COMPONENT_ID`, `SAFECORE_GAS_COMPONENT_ID` y `SAFECORE_ACCELEROMETER_COMPONENT_ID`. Son UUID de **componentes**, distintos del UUID del nodo. El ESP32 no necesita esos datos: el gateway agrega `componentId` al cuerpo enviado al backend. Los tres UUID deben configurarse juntos y ser diferentes; si están vacíos, el servicio conserva el envío anterior sin asociación.

Para reportar también los actuadores registrados en la petición de salud, configurar `SAFECORE_LED_COMPONENT_ID`, `SAFECORE_BUZZER_COMPONENT_ID` y `SAFECORE_SERVO_COMPONENT_ID`. Esta versión informa los tres como `Disconnected` porque todavía no recibe confirmación física de su funcionamiento. En el prototipo actual se usa un relé; el componente `Servo` de la web no representa fielmente ese hardware.

```powershell
.\.venv\Scripts\python.exe app.py
```

El dispositivo se registra en SQLite al primer inicio. La clave `EDGE_DEVICE_API_KEY` de `.env` debe coincidir con la del firmware. Cambiarla posteriormente en `.env` no rota automáticamente la clave ya guardada. `EDGE_HOST=0.0.0.0` permite acceder desde la red local; el puerto 5000 debe quedar habilitado para esa red.

Para el ESP32, copiar `firmware/SafeCoreEdgeGateway/config.example.h` como `config.h` en la misma carpeta. Configurar Wi-Fi, UUID, clave local e IP privada del gateway en `EDGE_BASE_URL`. El ESP32 **no usa `localhost`** ni necesita el secreto del backend. Abrir `SafeCoreEdgeGateway.ino` en Arduino IDE y cargarlo en la placa. `EdgeTransport.h` aporta la cola RAM y el envío al servicio local; el sketch principal conserva la lógica física original.

La guía de instalación y pruebas con el equipo físico se entrega como PDF aparte; este README documenta el funcionamiento del servicio y su contrato.

## Comportamiento al iniciar

`app.py` crea la base SQLite y sus tablas si aún no existen, registra el nodo configurado, inicia la API local y arranca un trabajador de sincronización. Una lectura nueva pasa a `pending`; después del envío confirmado pasa a `delivered`. Una lectura rechazada de manera permanente pasa a `rejected` y conserva el motivo en SQLite.

Si el ESP32 no incluye `captured_at`, el gateway usa la hora UTC de recepción. Por ello, tras una caída de la red local, la hora registrada puede ser posterior al momento real de medición.

La asociación con `componentId` permite que el backend registre la última señal del sensor correspondiente. El reporte de salud actualiza `Status` y `LastSeenAt` de los componentes incluidos; por ello los sensores recientes pasan a `Ok` sin requerir un cambio en el backend. **Para un componente `Disconnected`, `LastSeenAt` indica cuándo el backend recibió el reporte de estado del gateway; no demuestra que el componente haya respondido físicamente.**

## Contrato de la API local

Todas las rutas requieren el encabezado `X-API-Key` con la clave local.

### Autenticar dispositivo

`POST /api/v1/iam/authentications`

```json
{"device_id":"UUID_DEL_NODO"}
```

Devuelve `200` si la clave es válida y `401` si falta o no coincide.

### Guardar lectura

`POST /api/v1/sensor-readings`

```json
{"device_id":"UUID_DEL_NODO","event_id":"arranque-0001","sensor_type":"Temperature","measured_value":25.5}
```

Campos por sensor:

| `sensor_type` | Datos requeridos | Unidad enviada al backend |
| --- | --- | --- |
| `Temperature` | `measured_value` entre -127 y 125 | `C` |
| `Gas` | `measured_value` entero entre 0 y 4095; `digital_alarm` booleano | `ADC` |
| `Accelerometer` | `axis_x`, `axis_y`, `axis_z` enteros de 16 bits | `raw` |

`captured_at` es opcional y debe tener fecha ISO 8601 con zona horaria. `event_id` debe repetirse sin cambios al reintentar la misma lectura. La primera recepción responde `201`; un reintento idéntico, `200`; el mismo ID con datos diferentes, `409`. Datos inválidos responden `400` y una clave inválida, `401`.

### Guardar evento sísmico

`POST /api/v1/seismic-events`

```json
{"device_id":"UUID_DEL_NODO","event_id":"8F3A1C2B9D0E4F11-0000002A","rms_ms2":3.1,"peak_ms2":4.6,"duration_ms":250,"sample_count":20,"local_level":1,"age_ms":120}
```

`age_ms` (opcional) son los milisegundos que el evento pasó en la cola del ESP32; el gateway calcula con él la hora del evento. Respuestas: `201` con `status` = `pending` (se enviará), `discarded` (no alcanza los umbrales) o `merged` (repetición agrupada); `200` reintento idéntico; `409` mismo `event_id` con datos distintos; `400` datos inválidos; `401` clave inválida.

Las lecturas también aceptan `age_ms` (no forma parte de la huella de idempotencia).

### Consultar estado

`GET /api/v1/status?device_id=UUID_DEL_NODO`

Devuelve las cantidades `pending`, `delivered` y `rejected` de lecturas y, en `seismic_events`, las de eventos sísmicos. No modifica nada.

## Pruebas

Ejecutar las pruebas de la API y sincronización sin hardware:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Para la prueba física, verificar las alarmas con y sin Internet, observar `Lectura almacenada en gateway` en el monitor serie y comprobar que las cantidades `pending` y `delivered` cambian según la conexión. La compilación y ejecución en el prototipo aún requieren la placa física.

## Notas operativas

- Ejecutar una sola instancia del gateway por base SQLite y conservar una copia de `data/` antes de reinstalarlo. Las lecturas entregadas permanecen como historial local.
- No compartir `.env` ni `config.h`: ambos contienen credenciales y están excluidos de Git.
- El enlace local usa HTTP dentro de una red de confianza. El envío a la nube verifica el certificado HTTPS.
- La clave local y el secreto del backend son diferentes. El secreto del backend permanece en el gateway.

## Documentación

La carpeta [`docs/`](docs/README.md) reúne las [historias de usuario](docs/historias-de-usuario.md) y los [diagramas](docs/diagramas.md) del proyecto, junto con los umbrales del firmware.

## Origen y licencia

Este proyecto adapta el repositorio [Smart Band Edge Service](https://github.com/upc-pre-202620-si572-8725-IoT/smart-band-edge-service-master) al caso SafeCore. Se conserva la [licencia MIT de la plantilla](LICENSE.md).
