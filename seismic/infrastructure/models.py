"""Eventos sísmicos persistidos con su estado de entrega al backend.

Estados:
- ``pending``: clasificado como sismo y en cola para el backend.
- ``delivered``: el backend confirmó el evento (201 o 200 idempotente).
- ``rejected``: el backend lo rechazó de forma permanente (4xx distinto de 401).
- ``discarded``: no alcanzó los umbrales del Edge; queda solo como registro local.
- ``merged``: repetición del mismo movimiento dentro de la ventana de agrupación.
"""
from datetime import datetime, timezone

from peewee import (AutoField, CharField, DateTimeField, FloatField, ForeignKeyField,
                    IntegerField, Model, TextField)

from iam.infrastructure.models import Device
from shared.infrastructure.database import db


class SeismicEvent(Model):
    id = AutoField()
    device = ForeignKeyField(Device, backref="seismic_events", column_name="device_id")
    event_id = CharField(max_length=128)
    fingerprint = CharField(max_length=64)
    level = CharField(max_length=10, null=True)
    local_level = IntegerField(null=True)
    rms_ms2 = FloatField()
    peak_ms2 = FloatField()
    duration_ms = IntegerField()
    sample_count = IntegerField()
    detected_at = DateTimeField()
    merged_into = IntegerField(null=True)
    payload = TextField(null=True)
    status = CharField(default="pending")
    attempts = IntegerField(default=0)
    next_attempt_at = DateTimeField(null=True)
    last_error = TextField(null=True)
    received_at = DateTimeField(default=lambda: datetime.now(timezone.utc))
    delivered_at = DateTimeField(null=True)

    class Meta:
        database = db
        table_name = "seismic_events"
        indexes = ((("device", "event_id"), True),)
