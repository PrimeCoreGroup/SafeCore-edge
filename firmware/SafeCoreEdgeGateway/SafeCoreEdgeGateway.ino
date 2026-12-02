/*
  ============================================================
                    SAFECORE v3.0
  Sistema de seguridad con ESP32
  - Detección de sismos mediante MPU6050
  - Detección de gas mediante MQ-2
  - Detección de temperatura elevada mediante DS18B20
  - Control de 3 servomotores
  - Alarma sonora y visual
  - Control de relé
  ============================================================

  CONEXIONES:

  MPU6050:
    SDA -> GPIO 21
    SCL -> GPIO 22

  MQ-2:
    DO  -> GPIO 32
    AO  -> GPIO 34

  DS18B20:
    DATA -> GPIO 4

  BUZZER:
    Positivo -> GPIO 18

  LEDs:
    Verde -> GPIO 23
    Rojo  -> GPIO 27

  RELÉ:
    IN -> GPIO 19 (activo en LOW)

  SERVOMOTORES:
    Servo 1 -> GPIO 25
    Servo 2 -> GPIO 26
    Servo 3 -> GPIO 33

  IMPORTANTE:
    Los servos deben alimentarse con una fuente externa
    regulada de 5V. Unir el GND de la fuente con el GND
    del ESP32.

  INTEGRACIÓN CON EL GATEWAY EDGE (añadida a la v3.0):
    - EdgeTransport.h envía, desde el núcleo 0, las lecturas
      periódicas y los eventos sísmicos al gateway por Wi-Fi.
    - La lógica de sensores, umbrales, bocina, LEDs, relé y
      servos de la v3.0 no se modifica: solo se añaden copias
      de los valores ya calculados (marcadas "EDGE").
    - Copiar config.example.h como config.h antes de compilar.
    - Requiere la librería ArduinoJson 7.
*/

#include <Wire.h>
#include <OneWire.h>
#include <DallasTemperature.h>
#include <esp_arduino_version.h>
#include <math.h>
#include "EdgeTransport.h" // EDGE: transporte hacia el gateway local

// ============================================================
// 1. CONFIGURACIÓN DE PINES
// ============================================================

// Buzzer
#define BUZZER_PIN 18

// LEDs
#define LED_VERDE 23
#define LED_ROJO 27

// Relé
#define RELE_PIN 19

// Sensor MQ-2
#define MQ2_DO 32
#define MQ2_AO 34

// Sensor DS18B20
#define DS18B20_PIN 4

// MPU6050
#define MPU_SDA 21
#define MPU_SCL 22
#define MPU_ADDR 0x68

// Servomotores
#define SERVO_1_PIN 25
#define SERVO_2_PIN 26
#define SERVO_3_PIN 33

// ============================================================
// 2. CONFIGURACIÓN DE PWM
// ============================================================

// Canales independientes para los servos
#define SERVO_1_CH 4
#define SERVO_2_CH 5
#define SERVO_3_CH 6

// Canal independiente para el buzzer
#define BUZZER_CH 7

#define SERVO_FREQ 50
#define SERVO_RESOLUTION 16

#define BUZZER_FREQ 2000
#define BUZZER_RESOLUTION 8

// ============================================================
// 3. CONFIGURACIÓN DE SENSORES Y UMBRALES
// ============================================================

// MQ-2: valores ADC entre 0 y 4095
const int GAS_ADC_UMBRAL = 1800;
const int GAS_ADC_SEGURO = 1500;

// Temperatura de incendio
const float TEMPERATURA_INCENDIO = 55.0;
const float TEMPERATURA_SEGURA = 45.0;

// MPU6050: umbrales de aceleración dinámica en m/s²
const float UMBRAL_SISMO_LEVE = 2.5;
const float UMBRAL_SISMO_FUERTE = 5.0;

// Tiempo mínimo de confirmación de movimiento
const unsigned long TIEMPO_CONFIRMACION_SISMO = 200;

// Tiempo de espera para permitir otro evento sísmico
const unsigned long TIEMPO_REPOSO_SISMO = 8000;

// ============================================================
// 4. CONFIGURACIÓN DE SERVOMOTORES
// ============================================================

// Ajusta estos ángulos según la posición física de tus puertas.
const int SERVO_CERRADO = 0;
const int SERVO_ABIERTO = 90;

// ============================================================
// 5. OBJETOS Y VARIABLES GLOBALES
// ============================================================

// DS18B20
OneWire oneWire(DS18B20_PIN);
DallasTemperature sensorTemperatura(&oneWire);

// Temperatura
float temperaturaActual = NAN;
bool temperaturaValida = false;

unsigned long ultimaSolicitudTemperatura = 0;
unsigned long inicioConversionTemperatura = 0;

bool conversionTemperaturaPendiente = false;

// ============================================================
// 6. ESTADOS DE ALARMA
// ============================================================

bool alarmaGas = false;
bool alarmaIncendio = false;
bool alarmaSismo = false;

// Estado actual de los sensores
bool gasDetectado = false;
bool incendioDetectado = false;

// Estado general del sistema
bool sistemaArmado = true;

// ============================================================
// 7. VARIABLES DEL BUZZER
// ============================================================

// 0 = sin aviso
// 1 = sismo leve
// 2 = sismo fuerte

int tipoAvisoSismo = 0;

unsigned long inicioAvisoSismo = 0;
unsigned long duracionAvisoSismo = 0;

int frecuenciaActual = 0;

// ============================================================
// 8. VARIABLES DEL MPU6050
// ============================================================

bool mpuDisponible = false;

float aceleracionBaseX = 0;
float aceleracionBaseY = 0;
float aceleracionBaseZ = 0;

const int TAMANO_VENTANA_RMS = 20;

float ventanaRMS[TAMANO_VENTANA_RMS];

int indiceRMS = 0;
int muestrasRMS = 0;

float sumaCuadradosRMS = 0;
float rmsActual = 0;

unsigned long ultimaLecturaMPU = 0;

unsigned long inicioConfirmacionSismo = 0;
unsigned long ultimoEventoSismo = 0;

// EDGE: últimas lecturas crudas, solo para enviarlas al gateway
int16_t ultimoRawX = 0;
int16_t ultimoRawY = 0;
int16_t ultimoRawZ = 0;
int ultimoGasADC = 0;
bool ultimoGasDigital = false;

// ============================================================
// 9. VARIABLES DE CONTROL
// ============================================================

unsigned long ultimaLecturaGas = 0;
unsigned long ultimaActualizacionSalidas = 0;
unsigned long ultimaImpresionEstado = 0;

// Tiempos de actualización
const unsigned long INTERVALO_MQ2 = 100;
const unsigned long INTERVALO_MPU = 50;
const unsigned long INTERVALO_ESTADO = 2000;

// ============================================================
// 10. FUNCIONES DE PWM
// ============================================================

void configurarPWMServo(int pin, int canal) {

#if ESP_ARDUINO_VERSION_MAJOR >= 3

  ledcAttachChannel(
    pin,
    SERVO_FREQ,
    SERVO_RESOLUTION,
    canal
  );

#else

  ledcSetup(
    canal,
    SERVO_FREQ,
    SERVO_RESOLUTION
  );

  ledcAttachPin(pin, canal);

#endif
}

// ------------------------------------------------------------

void escribirPWMServo(int pin, int canal, uint32_t duty) {

#if ESP_ARDUINO_VERSION_MAJOR >= 3

  ledcWrite(pin, duty);

#else

  ledcWrite(canal, duty);

#endif
}

// ------------------------------------------------------------

void moverServo(int pin, int canal, int angulo) {

  angulo = constrain(angulo, 0, 180);

  // Pulso aproximado entre 500 y 2400 microsegundos
  int pulso = map(angulo, 0, 180, 500, 2400);

  // Periodo de 20 000 microsegundos para 50 Hz
  uint32_t duty = (uint32_t)(
    ((uint64_t)pulso * 65535ULL) / 20000ULL
  );

  escribirPWMServo(pin, canal, duty);
}

// ============================================================
// 11. CONTROL DEL BUZZER
// ============================================================

void iniciarBuzzer() {

#if ESP_ARDUINO_VERSION_MAJOR >= 3

  ledcAttachChannel(
    BUZZER_PIN,
    BUZZER_FREQ,
    BUZZER_RESOLUTION,
    BUZZER_CH
  );

#else

  ledcSetup(
    BUZZER_CH,
    BUZZER_FREQ,
    BUZZER_RESOLUTION
  );

  ledcAttachPin(BUZZER_PIN, BUZZER_CH);

#endif

  frecuenciaActual = 0;
}

// ------------------------------------------------------------

void ponerTono(int frecuencia) {

  if (frecuencia == frecuenciaActual) {
    return;
  }

  if (frecuencia <= 0) {

#if ESP_ARDUINO_VERSION_MAJOR >= 3

    ledcWrite(BUZZER_PIN, 0);

#else

    ledcWrite(BUZZER_CH, 0);

#endif

    frecuenciaActual = 0;
    return;
  }

#if ESP_ARDUINO_VERSION_MAJOR >= 3

  ledcWriteTone(BUZZER_PIN, frecuencia);

#else

  ledcWriteTone(BUZZER_CH, frecuencia);

#endif

  frecuenciaActual = frecuencia;
}

// ------------------------------------------------------------

void iniciarAvisoSismo(int tipo, unsigned long ahora) {

  tipoAvisoSismo = tipo;
  inicioAvisoSismo = ahora;

  if (tipo == 1) {

    // Alerta leve: tres pitidos cortos
    duracionAvisoSismo = 1500;

    Serial.println();
    Serial.println(">>> ALERTA SISMICA LEVE <<<");

  } else if (tipo == 2) {

    // Alerta fuerte: cinco pitidos cortos
    duracionAvisoSismo = 2000;

    Serial.println();
    Serial.println(">>> ALERTA SISMICA FUERTE <<<");
  }
}

// ------------------------------------------------------------

void actualizarBocina(unsigned long ahora) {

  // Prioridad 1: gas o incendio
  if (alarmaGas || alarmaIncendio) {

    // Sonido intermitente, evitando un tono continuo estridente
    unsigned long fase = ahora % 800;

    if (fase < 300) {
      ponerTono(1400);
    } else {
      ponerTono(0);
    }

    return;
  }

  // Prioridad 2: alerta sísmica
  if (tipoAvisoSismo == 0) {
    ponerTono(0);
    return;
  }

  unsigned long tiempoTranscurrido =
    ahora - inicioAvisoSismo;

  // El aviso terminó
  if (tiempoTranscurrido >= duracionAvisoSismo) {

    tipoAvisoSismo = 0;
    ponerTono(0);

    return;
  }

  // ----------------------------------------------------------
  // SISMO LEVE
  // ----------------------------------------------------------

  if (tipoAvisoSismo == 1) {

    // Tres pitidos de 250 ms con pausas de 250 ms
    unsigned long fase = tiempoTranscurrido % 500;

    if (fase < 250) {
      ponerTono(1100);
    } else {
      ponerTono(0);
    }

    return;
  }

  // ----------------------------------------------------------
  // SISMO FUERTE
  // ----------------------------------------------------------

  if (tipoAvisoSismo == 2) {

    // Cinco pitidos de 180 ms con pausas de 220 ms
    unsigned long fase = tiempoTranscurrido % 400;

    if (fase < 180) {
      ponerTono(1100);
    } else {
      ponerTono(0);
    }

    return;
  }
}

// ============================================================
// 12. FUNCIONES DEL MPU6050
// ============================================================

bool escribirRegistroMPU(uint8_t registro, uint8_t valor) {

  Wire.beginTransmission(MPU_ADDR);
  Wire.write(registro);
  Wire.write(valor);

  return Wire.endTransmission() == 0;
}

// ------------------------------------------------------------

bool leerAceleracionMPU(
  float &ax,
  float &ay,
  float &az
) {

  Wire.beginTransmission(MPU_ADDR);
  Wire.write(0x3B);

  if (Wire.endTransmission(false) != 0) {
    return false;
  }

  uint8_t recibidos = Wire.requestFrom(
    MPU_ADDR,
    (uint8_t)6,
    (uint8_t)true
  );

  if (recibidos != 6) {
    return false;
  }

  int16_t rawX = (Wire.read() << 8) | Wire.read();
  int16_t rawY = (Wire.read() << 8) | Wire.read();
  int16_t rawZ = (Wire.read() << 8) | Wire.read();

  // EDGE: conservar las cuentas crudas para el historial en la nube
  ultimoRawX = rawX;
  ultimoRawY = rawY;
  ultimoRawZ = rawZ;

  // Configuración de acelerómetro ±2g
  const float FACTOR = 16384.0;

  // Conversión a m/s²
  ax = (rawX / FACTOR) * 9.80665;
  ay = (rawY / FACTOR) * 9.80665;
  az = (rawZ / FACTOR) * 9.80665;

  return true;
}

// ------------------------------------------------------------

bool inicializarMPU6050() {

  Wire.begin(
    MPU_SDA,
    MPU_SCL
  );

  Wire.setClock(100000);

  // Comprobar dirección I2C
  Wire.beginTransmission(MPU_ADDR);

  if (Wire.endTransmission() != 0) {

    Serial.println(
      "[ERROR] No se encontro el MPU6050."
    );

    return false;
  }

  // Salir del modo de suspension
  if (!escribirRegistroMPU(0x6B, 0x00)) {
    return false;
  }

  delay(100);

  // Filtro digital
  escribirRegistroMPU(0x1A, 0x03);

  // Frecuencia de muestreo
  escribirRegistroMPU(0x19, 0x09);

  // Acelerometro: rango ±2g
  escribirRegistroMPU(0x1C, 0x00);

  delay(100);

  Serial.println(
    "[OK] MPU6050 inicializado correctamente."
  );

  return true;
}

// ------------------------------------------------------------

bool calibrarMPU6050() {

  Serial.println();
  Serial.println("Calibrando MPU6050...");
  Serial.println("Mantener el dispositivo quieto.");

  const int MUESTRAS_CALIBRACION = 100;

  float sumaX = 0;
  float sumaY = 0;
  float sumaZ = 0;

  int muestrasValidas = 0;

  for (
    int i = 0;
    i < MUESTRAS_CALIBRACION;
    i++
  ) {

    float ax, ay, az;

    if (leerAceleracionMPU(ax, ay, az)) {

      sumaX += ax;
      sumaY += ay;
      sumaZ += az;

      muestrasValidas++;
    }

    delay(10);
  }

  if (muestrasValidas < 80) {

    Serial.println(
      "[ERROR] No fue posible calibrar el MPU6050."
    );

    return false;
  }

  aceleracionBaseX = sumaX / muestrasValidas;
  aceleracionBaseY = sumaY / muestrasValidas;
  aceleracionBaseZ = sumaZ / muestrasValidas;

  Serial.println("[OK] Calibracion finalizada.");

  Serial.print("Base X: ");
  Serial.println(aceleracionBaseX);

  Serial.print("Base Y: ");
  Serial.println(aceleracionBaseY);

  Serial.print("Base Z: ");
  Serial.println(aceleracionBaseZ);

  return true;
}

// ------------------------------------------------------------

void actualizarVentanaRMS(float valor) {

  float anterior = ventanaRMS[indiceRMS];

  if (muestrasRMS == TAMANO_VENTANA_RMS) {
    sumaCuadradosRMS -= anterior * anterior;
  } else {
    muestrasRMS++;
  }

  ventanaRMS[indiceRMS] = valor;

  sumaCuadradosRMS += valor * valor;

  indiceRMS++;

  if (indiceRMS >= TAMANO_VENTANA_RMS) {
    indiceRMS = 0;
  }

  if (muestrasRMS > 0) {

    rmsActual = sqrt(
      sumaCuadradosRMS / muestrasRMS
    );
  }
}

// ------------------------------------------------------------

void detectarSismo(unsigned long ahora) {

  if (!mpuDisponible) {
    return;
  }

  if (ahora - ultimaLecturaMPU < INTERVALO_MPU) {
    return;
  }

  ultimaLecturaMPU = ahora;

  float ax, ay, az;

  if (!leerAceleracionMPU(ax, ay, az)) {
    return;
  }

  // Diferencia respecto a la posición de calibración
  float dx = ax - aceleracionBaseX;
  float dy = ay - aceleracionBaseY;
  float dz = az - aceleracionBaseZ;

  float magnitudDinamica = sqrt(
    dx * dx +
    dy * dy +
    dz * dz
  );

  actualizarVentanaRMS(magnitudDinamica);

  if (muestrasRMS < TAMANO_VENTANA_RMS) {
    return;
  }

  // Evitar generar nuevos eventos durante el periodo de reposo
  if (
    ahora - ultimoEventoSismo <
    TIEMPO_REPOSO_SISMO
  ) {
    return;
  }

  // Clasificación del movimiento
  if (rmsActual >= UMBRAL_SISMO_LEVE) {

    if (inicioConfirmacionSismo == 0) {
      inicioConfirmacionSismo = ahora;
    }

    if (
      ahora - inicioConfirmacionSismo >=
      TIEMPO_CONFIRMACION_SISMO
    ) {

      int tipoSismo;

      if (rmsActual >= UMBRAL_SISMO_FUERTE) {

        tipoSismo = 2;

        // Un sismo fuerte activa la alarma general
        alarmaSismo = true;

      } else {

        tipoSismo = 1;
      }

      iniciarAvisoSismo(tipoSismo, ahora);

      // EDGE: informar el evento al gateway (no cambia la alarma local)
      float picoSismo = rmsActual;
      for (int i = 0; i < muestrasRMS; i++) {
        if (ventanaRMS[i] > picoSismo) picoSismo = ventanaRMS[i];
      }
      edgeReportSeismic(
        (uint8_t)tipoSismo,
        rmsActual,
        picoSismo,
        ahora - inicioConfirmacionSismo,
        (uint16_t)muestrasRMS
      );

      ultimoEventoSismo = ahora;
      inicioConfirmacionSismo = 0;

      Serial.print("RMS del sismo: ");
      Serial.println(rmsActual);

      Serial.print("Tipo de alerta: ");
      Serial.println(
        tipoSismo == 1 ? "LEVE" : "FUERTE"
      );
    }

  } else {

    inicioConfirmacionSismo = 0;
  }
}

// ============================================================
// 13. FUNCIONES DEL SENSOR MQ-2
// ============================================================

void actualizarSensorGas(unsigned long ahora) {

  if (ahora - ultimaLecturaGas < INTERVALO_MQ2) {
    return;
  }

  ultimaLecturaGas = ahora;

  int valorAnalogico = analogRead(MQ2_AO);

  int valorDigital = digitalRead(MQ2_DO);

  // EDGE: conservar la última lectura para el gateway
  ultimoGasADC = valorAnalogico;
  ultimoGasDigital = (valorDigital == LOW);

  // En la mayoría de módulos MQ-2, DO pasa a LOW
  // cuando se supera el umbral configurado.
  gasDetectado =
    (valorAnalogico >= GAS_ADC_UMBRAL) ||
    (valorDigital == LOW);

  if (gasDetectado && !alarmaGas) {

    alarmaGas = true;

    Serial.println();
    Serial.println(">>> ALERTA: GAS DETECTADO <<<");

    Serial.print("Valor ADC MQ-2: ");
    Serial.println(valorAnalogico);
  }
}

// ============================================================
// 14. FUNCIONES DEL SENSOR DS18B20
// ============================================================

void iniciarLecturaTemperatura(unsigned long ahora) {

  if (conversionTemperaturaPendiente) {
    return;
  }

  if (
    ahora - ultimaSolicitudTemperatura <
    1000
  ) {
    return;
  }

  sensorTemperatura.requestTemperatures();

  inicioConversionTemperatura = ahora;
  ultimaSolicitudTemperatura = ahora;

  conversionTemperaturaPendiente = true;
}

// ------------------------------------------------------------

void actualizarSensorTemperatura(unsigned long ahora) {

  iniciarLecturaTemperatura(ahora);

  if (!conversionTemperaturaPendiente) {
    return;
  }

  // Resolución de 10 bits: esperar aproximadamente 200 ms
  if (
    ahora - inicioConversionTemperatura <
    200
  ) {
    return;
  }

  temperaturaActual =
    sensorTemperatura.getTempCByIndex(0);

  conversionTemperaturaPendiente = false;

  temperaturaValida =
    temperaturaActual != DEVICE_DISCONNECTED_C &&
    temperaturaActual != 85.0 &&
    temperaturaActual > -50.0 &&
    temperaturaActual < 125.0;

  if (!temperaturaValida) {

    Serial.println(
      "[ADVERTENCIA] Lectura DS18B20 no valida."
    );

    return;
  }

  if (
    temperaturaActual >= TEMPERATURA_INCENDIO &&
    !alarmaIncendio
  ) {

    alarmaIncendio = true;
    incendioDetectado = true;

    Serial.println();
    Serial.println(">>> ALERTA: INCENDIO DETECTADO <<<");

    Serial.print("Temperatura: ");
    Serial.print(temperaturaActual);
    Serial.println(" C");
  }

  if (
    temperaturaActual < TEMPERATURA_SEGURA
  ) {
    incendioDetectado = false;
  }
}

// ============================================================
// 15. CONTROL DE SALIDAS
// ============================================================

bool hayAlarmaGeneral() {

  return (
    alarmaGas ||
    alarmaIncendio ||
    alarmaSismo
  );
}

// ------------------------------------------------------------

void actualizarSalidas() {

  bool alarmaGeneral = hayAlarmaGeneral();

  // ----------------------------------------------------------
  // LEDS
  // ----------------------------------------------------------

  if (alarmaGeneral) {

    digitalWrite(LED_ROJO, HIGH);
    digitalWrite(LED_VERDE, LOW);

  } else {

    digitalWrite(LED_ROJO, LOW);
    digitalWrite(LED_VERDE, HIGH);
  }

  // ----------------------------------------------------------
  // RELE
  // ----------------------------------------------------------

  // El relé es activo en LOW
  digitalWrite(
    RELE_PIN,
    alarmaGeneral ? LOW : HIGH
  );

  // ----------------------------------------------------------
  // SERVOMOTORES
  // ----------------------------------------------------------

  if (alarmaGeneral) {

    // Abrir los tres mecanismos
    moverServo(
      SERVO_1_PIN,
      SERVO_1_CH,
      SERVO_ABIERTO
    );

    moverServo(
      SERVO_2_PIN,
      SERVO_2_CH,
      SERVO_ABIERTO
    );

    moverServo(
      SERVO_3_PIN,
      SERVO_3_CH,
      SERVO_ABIERTO
    );

  } else {

    // Mantener los tres mecanismos cerrados
    moverServo(
      SERVO_1_PIN,
      SERVO_1_CH,
      SERVO_CERRADO
    );

    moverServo(
      SERVO_2_PIN,
      SERVO_2_CH,
      SERVO_CERRADO
    );

    moverServo(
      SERVO_3_PIN,
      SERVO_3_CH,
      SERVO_CERRADO
    );
  }
}

// ============================================================
// 16. REARMADO DEL SISTEMA
// ============================================================

bool condicionesSegurasParaRearmar() {

  int valorGas = analogRead(MQ2_AO);
  int estadoGasDigital = digitalRead(MQ2_DO);

  bool gasSeguro =
    valorGas < GAS_ADC_SEGURO &&
    estadoGasDigital == HIGH;

  bool temperaturaSegura =
    temperaturaValida &&
    temperaturaActual < TEMPERATURA_SEGURA;

  bool sismoSeguro =
    millis() - ultimoEventoSismo >
    TIEMPO_REPOSO_SISMO;

  return (
    gasSeguro &&
    temperaturaSegura &&
    sismoSeguro
  );
}

// ------------------------------------------------------------

void rearmarSistema() {

  Serial.println();
  Serial.println("Solicitando rearme...");

  if (!condicionesSegurasParaRearmar()) {

    Serial.println(
      "[BLOQUEADO] Todavia existen condiciones de riesgo."
    );

    Serial.println(
      "Verifica el MQ-2, la temperatura y el MPU6050."
    );

    return;
  }

  alarmaGas = false;
  alarmaIncendio = false;
  alarmaSismo = false;

  gasDetectado = false;
  incendioDetectado = false;

  tipoAvisoSismo = 0;

  inicioAvisoSismo = 0;
  duracionAvisoSismo = 0;

  sistemaArmado = true;

  ponerTono(0);

  actualizarSalidas();

  Serial.println();
  Serial.println("[OK] SISTEMA REARMADO.");
  Serial.println("SafeCore vuelve a estado normal.");
}

// ============================================================
// 17. MONITOR SERIAL
// ============================================================


void imprimirEstado() {

  bool alarmaGeneral = hayAlarmaGeneral();

  int valorGas = analogRead(MQ2_AO);
  int estadoDigitalGas = digitalRead(MQ2_DO);

  Serial.println();
  Serial.println("================================================");
  Serial.println("             SAFECORE v3.0");
  Serial.println("          PANEL DE SUPERVISION");
  Serial.println("================================================");

  // ----------------------------------------------------------
  // 1. ESTADO GENERAL
  // ----------------------------------------------------------

  Serial.println("\n[1] ESTADO DEL SISTEMA");

  Serial.print("Sistema: ");
  Serial.println(
    alarmaGeneral ? "!!! EN ALERTA !!!" : "NORMAL"
  );

  Serial.print("Armado: ");
  Serial.println(
    sistemaArmado ? "SI" : "NO"
  );

  // ----------------------------------------------------------
  // 2. SENSOR MQ-2
  // ----------------------------------------------------------

  Serial.println("\n[2] SENSOR DE GAS MQ-2");

  Serial.print("Lectura analogica ADC: ");
  Serial.print(valorGas);
  Serial.println(" / 4095");

  Serial.print("Umbral analogico: ");
  Serial.println(GAS_ADC_UMBRAL);

  Serial.print("Salida digital DO: ");
  Serial.println(
    estadoDigitalGas == LOW
      ? "LOW - DETECCION"
      : "HIGH - NORMAL"
  );

  Serial.print("Deteccion actual: ");
  Serial.println(
    gasDetectado ? "GAS DETECTADO" : "SIN DETECCION"
  );

  Serial.print("Alarma de gas: ");
  Serial.println(
    alarmaGas ? "ACTIVADA" : "DESACTIVADA"
  );

  // ----------------------------------------------------------
  // 3. SENSOR DE TEMPERATURA
  // ----------------------------------------------------------

  Serial.println("\n[3] SENSOR DE TEMPERATURA DS18B20");

  Serial.print("Temperatura actual: ");

  if (temperaturaValida) {

    Serial.print(temperaturaActual, 2);
    Serial.println(" grados C");

    Serial.print("Umbral de incendio: ");
    Serial.print(TEMPERATURA_INCENDIO);
    Serial.println(" grados C");

    Serial.print("Estado del sensor: ");

    Serial.println(
      temperaturaActual >= TEMPERATURA_INCENDIO
        ? "TEMPERATURA CRITICA"
        : "NORMAL"
    );

  } else {

    Serial.println("LECTURA NO DISPONIBLE");
  }

  Serial.print("Alarma de incendio: ");
  Serial.println(
    alarmaIncendio ? "ACTIVADA" : "DESACTIVADA"
  );

  // ----------------------------------------------------------
  // 4. SENSOR SISMICO MPU6050
  // ----------------------------------------------------------

  Serial.println("\n[4] SENSOR SISMICO MPU6050");

  Serial.print("Conexion: ");
  Serial.println(
    mpuDisponible ? "CONECTADO" : "DESCONECTADO"
  );

  Serial.print("RMS dinamico: ");
  Serial.print(rmsActual, 3);
  Serial.println(" m/s2");

  Serial.print("Umbral sismo leve: ");
  Serial.println(UMBRAL_SISMO_LEVE);

  Serial.print("Umbral sismo fuerte: ");
  Serial.println(UMBRAL_SISMO_FUERTE);

  Serial.print("Clasificacion del movimiento: ");

  if (rmsActual >= UMBRAL_SISMO_FUERTE) {

    Serial.println("FUERTE");

  } else if (rmsActual >= UMBRAL_SISMO_LEVE) {

    Serial.println("LEVE");

  } else {

    Serial.println("NORMAL");
  }

  Serial.print("Alarma sismica fuerte: ");
  Serial.println(
    alarmaSismo ? "ACTIVADA" : "DESACTIVADA"
  );

  // ----------------------------------------------------------
  // 5. ESTADO DE LOS ACTUADORES
  // ----------------------------------------------------------

  Serial.println("\n[5] ACTUADORES");

  Serial.print("Buzzer: ");

  if (frecuenciaActual > 0) {

    Serial.print("SONANDO - ");
    Serial.print(frecuenciaActual);
    Serial.println(" Hz");

  } else {

    Serial.println("SILENCIO");
  }

  Serial.print("LED verde: ");
  Serial.println(
    alarmaGeneral ? "APAGADO" : "ENCENDIDO"
  );

  Serial.print("LED rojo: ");
  Serial.println(
    alarmaGeneral ? "ENCENDIDO" : "APAGADO"
  );

  Serial.print("Rele: ");
  Serial.println(
    alarmaGeneral ? "ACTIVADO" : "DESACTIVADO"
  );

  Serial.print("Servo 1: ");
  Serial.println(
    alarmaGeneral ? "ABIERTO - 90 grados" : "CERRADO - 0 grados"
  );

  Serial.print("Servo 2: ");
  Serial.println(
    alarmaGeneral ? "ABIERTO - 90 grados" : "CERRADO - 0 grados"
  );

  Serial.print("Servo 3: ");
  Serial.println(
    alarmaGeneral ? "ABIERTO - 90 grados" : "CERRADO - 0 grados"
  );

  // ----------------------------------------------------------
  // 6. RESUMEN DE ALARMAS
  // ----------------------------------------------------------

  Serial.println("\n[6] RESUMEN DE SEGURIDAD");

  Serial.print("Gas:       ");
  Serial.println(alarmaGas ? "ALERTA" : "NORMAL");

  Serial.print("Incendio:  ");
  Serial.println(alarmaIncendio ? "ALERTA" : "NORMAL");

  Serial.print("Sismo:     ");
  Serial.println(alarmaSismo ? "ALERTA" : "NORMAL");

  Serial.println("------------------------------------------------");

  if (alarmaGeneral) {

    Serial.println("ATENCION: SISTEMA EN ESTADO DE EMERGENCIA");

  } else {

    Serial.println("SISTEMA OPERANDO CORRECTAMENTE");
  }

  Serial.println("------------------------------------------------");
  Serial.println("Comandos: R = Rearmar | E = Estado | T = Test");
  Serial.println("================================================");
  Serial.println();
}

// ------------------------------------------------------------

void procesarComandosSerial() {

  if (!Serial.available()) {
    return;
  }

  char comando = Serial.read();

  switch (comando) {

    case 'r':
    case 'R':

      rearmarSistema();

      break;

    case 'e':
    case 'E':

      imprimirEstado();

      break;

    case 'h':
    case 'H':

      Serial.println();
      Serial.println("COMANDOS DISPONIBLES:");
      Serial.println("R = Rearmar sistema");
      Serial.println("E = Mostrar estado");
      Serial.println("H = Mostrar ayuda");
      Serial.println("T = Probar bocina");

      break;

    case 't':
    case 'T':

      Serial.println("Prueba de bocina iniciada.");

      iniciarAvisoSismo(1, millis());

      break;
  }
}

// ============================================================
// 18. INICIALIZACIÓN DE SERVOMOTORES
// ============================================================

void inicializarServos() {

  configurarPWMServo(
    SERVO_1_PIN,
    SERVO_1_CH
  );

  configurarPWMServo(
    SERVO_2_PIN,
    SERVO_2_CH
  );

  configurarPWMServo(
    SERVO_3_PIN,
    SERVO_3_CH
  );

  delay(100);

  moverServo(
    SERVO_1_PIN,
    SERVO_1_CH,
    SERVO_CERRADO
  );

  moverServo(
    SERVO_2_PIN,
    SERVO_2_CH,
    SERVO_CERRADO
  );

  moverServo(
    SERVO_3_PIN,
    SERVO_3_CH,
    SERVO_CERRADO
  );

  Serial.println(
    "[OK] Servomotores inicializados."
  );
}

// ============================================================
// 19. SETUP
// ============================================================

void setup() {

  Serial.begin(115200);

  delay(1000);

  Serial.println();
  Serial.println("========================================");
  Serial.println("       INICIANDO SAFECORE v3.0");
  Serial.println("========================================");

  // ----------------------------------------------------------
  // CONFIGURAR PINES
  // ----------------------------------------------------------

  pinMode(LED_VERDE, OUTPUT);
  pinMode(LED_ROJO, OUTPUT);

  pinMode(RELE_PIN, OUTPUT);

  pinMode(MQ2_DO, INPUT);
  pinMode(MQ2_AO, INPUT);

  analogReadResolution(12);

  analogSetPinAttenuation(
    MQ2_AO,
    ADC_11db
  );

  // ----------------------------------------------------------
  // ESTADO INICIAL
  // ----------------------------------------------------------

  digitalWrite(LED_VERDE, LOW);
  digitalWrite(LED_ROJO, LOW);

  // Relé desactivado
  digitalWrite(RELE_PIN, HIGH);

  // ----------------------------------------------------------
  // BUZZER
  // ----------------------------------------------------------

  iniciarBuzzer();

  ponerTono(0);

  Serial.println(
    "[OK] Buzzer inicializado."
  );

  // ----------------------------------------------------------
  // SERVOMOTORES
  // ----------------------------------------------------------

  inicializarServos();

  // ----------------------------------------------------------
  // SENSOR DS18B20
  // ----------------------------------------------------------

  sensorTemperatura.begin();

  // Conversión más rápida que la resolución de 12 bits
  sensorTemperatura.setResolution(10);

  // Lectura no bloqueante
  sensorTemperatura.setWaitForConversion(false);

  Serial.println(
    "[OK] DS18B20 inicializado."
  );

  // ----------------------------------------------------------
  // SENSOR MPU6050
  // ----------------------------------------------------------

  mpuDisponible = inicializarMPU6050();

  if (mpuDisponible) {

    mpuDisponible = calibrarMPU6050();
  }

  // ----------------------------------------------------------
  // INICIALIZAR VENTANA RMS
  // ----------------------------------------------------------

  for (
    int i = 0;
    i < TAMANO_VENTANA_RMS;
    i++
  ) {

    ventanaRMS[i] = 0;
  }

  // ----------------------------------------------------------
  // SOLICITAR PRIMERA LECTURA DE TEMPERATURA
  // ----------------------------------------------------------

  sensorTemperatura.requestTemperatures();

  inicioConversionTemperatura = millis();
  ultimaSolicitudTemperatura = millis();

  conversionTemperaturaPendiente = true;

  // ----------------------------------------------------------
  // ESTADO FINAL
  // ----------------------------------------------------------

  sistemaArmado = true;

  digitalWrite(LED_VERDE, HIGH);
  digitalWrite(LED_ROJO, LOW);

  actualizarSalidas();

  Serial.println();
  Serial.println("========================================");
  Serial.println("       SAFECORE INICIADO");
  Serial.println("========================================");

  Serial.println("Estado: NORMAL");
  Serial.println("Comando R: Rearmar");
  Serial.println("Comando E: Consultar estado");
  Serial.println("Comando H: Ayuda");
  Serial.println("Comando T: Probar bocina");

  Serial.println();

  // EDGE: iniciar el envío al gateway en una tarea del núcleo 0
  edgeBegin();
}

// ============================================================
// 20. LOOP PRINCIPAL
// ============================================================

void loop() {

  unsigned long ahora = millis();

  // ----------------------------------------------------------
  // LEER COMANDOS DEL MONITOR SERIAL
  // ----------------------------------------------------------

  procesarComandosSerial();

  // ----------------------------------------------------------
  // LEER SENSOR MQ-2
  // ----------------------------------------------------------

  actualizarSensorGas(ahora);

  // ----------------------------------------------------------
  // LEER SENSOR DS18B20
  // ----------------------------------------------------------

  actualizarSensorTemperatura(ahora);

  // ----------------------------------------------------------
  // DETECCIÓN SÍSMICA
  // ----------------------------------------------------------

  detectarSismo(ahora);

  // ----------------------------------------------------------
  // ACTUALIZAR BOCINA
  // ----------------------------------------------------------

  actualizarBocina(ahora);

  // ----------------------------------------------------------
  // ACTUALIZAR SALIDAS
  // ----------------------------------------------------------

  if (
    ahora - ultimaActualizacionSalidas >= 100
  ) {

    actualizarSalidas();

    ultimaActualizacionSalidas = ahora;
  }

  // ----------------------------------------------------------
  // MOSTRAR ESTADO AUTOMÁTICAMENTE
  // ----------------------------------------------------------

  if (
    ahora - ultimaImpresionEstado >=
    INTERVALO_ESTADO
  ) {

    imprimirEstado();

    ultimaImpresionEstado = ahora;
  }

  // ----------------------------------------------------------
  // EDGE: COPIAR LECTURAS A LA COLA DEL GATEWAY
  // ----------------------------------------------------------

  // Sin lectura todavía (NAN o 85 °C de arranque): no se envía.
  // Sonda desconectada (-127 °C): se envía para registrar la falla.
  bool sondaDesconectada =
    temperaturaActual == DEVICE_DISCONNECTED_C;

  edgePublish(
    temperaturaValida || sondaDesconectada,
    temperaturaValida ? temperaturaActual : DEVICE_DISCONNECTED_C,
    ultimoGasADC,
    ultimoGasDigital,
    mpuDisponible,
    ultimoRawX,
    ultimoRawY,
    ultimoRawZ,
    hayAlarmaGeneral()
  );
}