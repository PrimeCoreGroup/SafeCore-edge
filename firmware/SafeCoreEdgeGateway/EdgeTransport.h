#pragma once

#include <Arduino.h>
#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <WiFi.h>
#include <esp_system.h>

#if __has_include("config.h")
#include "config.h"
#else
#error Copiar config.example.h como config.h y configurar Wi-Fi, UUID, clave local e IP del gateway.
#endif

// Transporte añadido al sketch físico SafeCore v3.0. No decide ni modifica
// las alarmas locales: el ESP32 sigue actuando aunque no haya Wi-Fi.
//
// Dos colas en RAM, atendidas por una tarea en el núcleo 0:
//  - eventos sísmicos (prioridad alta) -> POST /api/v1/seismic-events
//  - lecturas periódicas               -> POST /api/v1/sensor-readings
// Protegen cortes breves de Wi-Fi o del gateway, pero no un reinicio.
namespace edge {

void logWifiEvent(WiFiEvent_t event, WiFiEventInfo_t info) {
  if (event == ARDUINO_EVENT_WIFI_STA_DISCONNECTED) {
    Serial.printf("Edge Wi-Fi desconectado (motivo %u)\n",
                  info.wifi_sta_disconnected.reason);
  } else if (event == ARDUINO_EVENT_WIFI_STA_GOT_IP) {
    Serial.printf("Edge Wi-Fi IP: %s\n", WiFi.localIP().toString().c_str());
  }
}

constexpr uint16_t CAPACITY = 192;
constexpr uint8_t EVENT_CAPACITY = 16;
constexpr uint32_t PUBLISH_MS = 10000;
constexpr uint32_t WIFI_RETRY_MS = 10000;
constexpr uint32_t HTTP_RETRY_MS = 3000;

enum class Sensor : uint8_t { Temperature, Gas, Accelerometer };

struct Reading {
  uint32_t sequence;
  uint32_t createdMs;
  Sensor sensor;
  float value;
  int16_t x, y, z;
  bool digitalAlarm;
};

struct SeismicEvent {
  uint32_t sequence;
  uint32_t createdMs;
  uint8_t level;      // 1 = leve, 2 = fuerte (clasificación local del firmware)
  float rms;          // m/s²
  float peak;         // m/s²
  uint32_t durationMs;
  uint16_t samples;
};

Reading queue[CAPACITY];
uint16_t head = 0;
uint16_t size = 0;

SeismicEvent events[EVENT_CAPACITY];
uint8_t eventHead = 0;
uint8_t eventSize = 0;

uint32_t nextSequence = 1;
uint32_t bootNonceHigh = 0;
uint32_t bootNonceLow = 0;
uint32_t lastPublish = 0;
bool lastAlarm = false;
portMUX_TYPE queueMux = portMUX_INITIALIZER_UNLOCKED;

void enqueue(Sensor sensor, float value, int16_t x = 0, int16_t y = 0,
             int16_t z = 0, bool digitalAlarm = false) {
  portENTER_CRITICAL(&queueMux);
  const bool overflow = size == CAPACITY;
  if (overflow) {
    head = (head + 1) % CAPACITY;
    --size;
  }
  queue[(head + size) % CAPACITY] = {
      nextSequence++, (uint32_t)millis(), sensor, value, x, y, z, digitalAlarm};
  ++size;
  portEXIT_CRITICAL(&queueMux);
  if (overflow) Serial.println("Cola Edge llena: se descarta la lectura más antigua");
}

void enqueueEvent(uint8_t level, float rms, float peak, uint32_t durationMs,
                  uint16_t samples) {
  portENTER_CRITICAL(&queueMux);
  const bool overflow = eventSize == EVENT_CAPACITY;
  if (overflow) {
    eventHead = (eventHead + 1) % EVENT_CAPACITY;
    --eventSize;
  }
  events[(eventHead + eventSize) % EVENT_CAPACITY] = {
      nextSequence++, (uint32_t)millis(), level, rms, peak, durationMs, samples};
  ++eventSize;
  portEXIT_CRITICAL(&queueMux);
  if (overflow) Serial.println("Cola de sismos llena: se descarta el evento más antiguo");
}

bool first(Reading &reading) {
  portENTER_CRITICAL(&queueMux);
  const bool available = size > 0;
  if (available) reading = queue[head];
  portEXIT_CRITICAL(&queueMux);
  return available;
}

bool firstEvent(SeismicEvent &event) {
  portENTER_CRITICAL(&queueMux);
  const bool available = eventSize > 0;
  if (available) event = events[eventHead];
  portEXIT_CRITICAL(&queueMux);
  return available;
}

void acknowledge(uint32_t sequence) {
  portENTER_CRITICAL(&queueMux);
  if (size > 0 && queue[head].sequence == sequence) {
    head = (head + 1) % CAPACITY;
    --size;
  }
  portEXIT_CRITICAL(&queueMux);
}

void acknowledgeEvent(uint32_t sequence) {
  portENTER_CRITICAL(&queueMux);
  if (eventSize > 0 && events[eventHead].sequence == sequence) {
    eventHead = (eventHead + 1) % EVENT_CAPACITY;
    --eventSize;
  }
  portEXIT_CRITICAL(&queueMux);
}

// El mismo identificador se repite en cada reintento: el gateway lo usa para
// no duplicar lecturas ni alertas.
void makeEventId(char *buffer, size_t length, uint32_t sequence) {
  snprintf(buffer, length, "%08lX%08lX-%08lX", (unsigned long)bootNonceHigh,
           (unsigned long)bootNonceLow, (unsigned long)sequence);
}

int post(const char *path, const String &body) {
  WiFiClient client;
  HTTPClient http;
  http.setConnectTimeout(2500);
  http.setTimeout(3000);
  if (!http.begin(client, String(EDGE_BASE_URL) + path)) return -1;
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-API-Key", EDGE_DEVICE_API_KEY);
  const int status = http.POST(body);
  if (status != 200 && status != 201)
    Serial.printf("Gateway HTTP %d: %.160s\n", status, http.getString().c_str());
  http.end();
  return status;
}

int send(const Reading &reading) {
  JsonDocument json;
  json["device_id"] = SAFECORE_DEVICE_ID;
  char eventId[28];
  makeEventId(eventId, sizeof(eventId), reading.sequence);
  json["event_id"] = eventId;
  json["age_ms"] = (uint32_t)(millis() - reading.createdMs);
  switch (reading.sensor) {
    case Sensor::Temperature:
      json["sensor_type"] = "Temperature";
      json["measured_value"] = reading.value;
      break;
    case Sensor::Gas:
      json["sensor_type"] = "Gas";
      json["measured_value"] = (int)reading.value;
      json["digital_alarm"] = reading.digitalAlarm;
      break;
    case Sensor::Accelerometer:
      json["sensor_type"] = "Accelerometer";
      json["axis_x"] = reading.x;
      json["axis_y"] = reading.y;
      json["axis_z"] = reading.z;
      break;
  }
  String body;
  serializeJson(json, body);
  const int status = post("/api/v1/sensor-readings", body);
  if (status == 200 || status == 201) Serial.println("Lectura almacenada en gateway");
  return status;
}

int sendEvent(const SeismicEvent &event) {
  JsonDocument json;
  json["device_id"] = SAFECORE_DEVICE_ID;
  char eventId[28];
  makeEventId(eventId, sizeof(eventId), event.sequence);
  json["event_id"] = eventId;
  json["rms_ms2"] = serialized(String(event.rms, 3));
  json["peak_ms2"] = serialized(String(event.peak, 3));
  json["duration_ms"] = event.durationMs;
  json["sample_count"] = event.samples;
  json["local_level"] = event.level;
  json["age_ms"] = (uint32_t)(millis() - event.createdMs);
  String body;
  serializeJson(json, body);
  const int status = post("/api/v1/seismic-events", body);
  if (status == 200 || status == 201)
    Serial.printf("Evento sísmico %s entregado al gateway\n", eventId);
  return status;
}

// 400/409: el gateway nunca aceptará ese contenido; se descarta para no
// bloquear la cola. 401 indica una clave mal configurada: se reintenta.
bool permanentFailure(int status) { return status == 400 || status == 409 || status == 413; }

void networkTask(void *) {
  WiFi.onEvent(logWifiEvent);
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  uint32_t lastWifiTry = 0;
  uint32_t lastHttpFailure = 0;
  bool wasConnected = false;
  for (;;) {
    const uint32_t now = millis();
    if (WiFi.status() != WL_CONNECTED) {
      if (wasConnected) Serial.println("Sin Wi-Fi: las alarmas locales siguen activas");
      wasConnected = false;
      if (lastWifiTry == 0 || now - lastWifiTry >= WIFI_RETRY_MS) {
        lastWifiTry = now;
        WiFi.begin(SAFECORE_WIFI_SSID, SAFECORE_WIFI_PASSWORD);
      }
      vTaskDelay(pdMS_TO_TICKS(200));
      continue;
    }
    if (!wasConnected) {
      Serial.println("Wi-Fi conectado; enviando al gateway local");
      wasConnected = true;
    }
    if (lastHttpFailure == 0 || now - lastHttpFailure >= HTTP_RETRY_MS) {
      SeismicEvent event;
      Reading reading;
      if (firstEvent(event)) {
        const int status = sendEvent(event);
        if (status == 200 || status == 201 || permanentFailure(status)) {
          acknowledgeEvent(event.sequence);
          lastHttpFailure = 0;
        } else {
          lastHttpFailure = millis();
        }
      } else if (first(reading)) {
        const int status = send(reading);
        if (status == 200 || status == 201 || permanentFailure(status)) {
          acknowledge(reading.sequence);
          lastHttpFailure = 0;
        } else {
          lastHttpFailure = millis();
        }
      }
    }
    vTaskDelay(pdMS_TO_TICKS(50));
  }
}
} // namespace edge

inline void edgeBegin() {
  edge::bootNonceHigh = esp_random();
  edge::bootNonceLow = esp_random();
  edge::lastPublish = millis();
  xTaskCreatePinnedToCore(edge::networkTask, "SafeCoreGateway", 8192,
                          nullptr, 1, nullptr, 0);
}

// Copia periódica (cada 10 s o al cambiar el estado de alarma) de las
// lecturas para el historial y el estado de los sensores en la nube.
// temperatureAvailable = false omite la temperatura (aún sin lectura);
// una sonda desconectada se envía como -127 para que se registre la falla.
inline void edgePublish(bool temperatureAvailable, float temperatureC,
                        int gasAdc, bool gasDigital, bool accelerometerAvailable,
                        int16_t x, int16_t y, int16_t z, bool alarm) {
  const uint32_t now = millis();
  if (alarm != edge::lastAlarm || now - edge::lastPublish >= edge::PUBLISH_MS) {
    edge::lastPublish = now;
    if (temperatureAvailable) edge::enqueue(edge::Sensor::Temperature, temperatureC);
    edge::enqueue(edge::Sensor::Gas, (float)gasAdc, 0, 0, 0, gasDigital);
    if (accelerometerAvailable) edge::enqueue(edge::Sensor::Accelerometer, 0, x, y, z);
  }
  edge::lastAlarm = alarm;
}

// Evento sísmico confirmado por el firmware. Se envía con prioridad.
inline void edgeReportSeismic(uint8_t level, float rms, float peak,
                              uint32_t durationMs, uint16_t samples) {
  edge::enqueueEvent(level, rms, peak, durationMs, samples);
}
