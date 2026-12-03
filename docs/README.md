# Documentación de SafeCore Edge

| Documento | Contenido |
|---|---|
| [Historias de usuario](historias-de-usuario.md) | Epics, user stories con criterios de aceptación y Product Backlog, con las historias que implementan el gateway Edge y el firmware. |
| [Diagramas](diagramas.md) | Diagramas C4 (landscape, context, container, component del Edge y deployment), diseño del nodo IoT, circuito en Wokwi y diagramas de clases y de base de datos de los bounded contexts. |

## Umbrales del firmware (v3.0)

| Sensor | Activa la alarma | Vuelve a normal |
|---|---|---|
| MPU-6050 (sismo) | Leve: 2.5 m/s² · Fuerte: 5.0 m/s² (movimiento sostenido de al menos 200 ms) | Espera de 8 s antes de aceptar otro evento |
| MQ-2 (gas y humo) | Lectura ADC ≥ 1800 (escala 0–4095) o salida digital activa | Lectura ADC < 1500 y salida digital inactiva |
| DS18B20 (temperatura) | ≥ 55 °C | < 45 °C |

Los valores de aceleración son el RMS de la aceleración dinámica medida en la maqueta, no magnitudes sísmicas reales. Están definidos en `firmware/SafeCoreEdgeGateway/SafeCoreEdgeGateway.ino` y el gateway usa los mismos valores en `config.py`.
