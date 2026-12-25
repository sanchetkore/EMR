"""Moving an appointment to another doctor or time, over HTTP with a private in-memory database."""
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@127.0.0.1:1/emr_test")
os.environ.setdefault("SECRET_KEY", "isolated-move-test-key-not-for-production")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.api import appointments
from app.api.deps import get_current_active_user
from app.core.database import Base, get_db
from app.models.encounter import Encounter
from app.models.patient import Appointment, Patient
from app.models.settings import SystemSetting
from app.models.user import Permission, Role, User

MEERA, ARVIND, GONE, DESK = 2, 3, 4, 5


class AppointmentMoveTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine, expire_on_commit=False)
        with self.sessions() as db:
            doctor = Role(name="Doctor", permissions=[Permission(name="manage_clinical")])
            desk = Role(name="Frontdesk", permissions=[Permission(name="manage_appointments")])
            db.add_all([
                User(id=MEERA, username="meera", email="m@example.com", hashed_password="x", role=doctor, is_active=True),
                User(id=ARVIND, username="arvind", email="a@example.com", hashed_password="x", role=doctor, is_active=True),
                User(id=GONE, username="gone", email="g@example.com", hashed_password="x", role=doctor, is_active=False),
                User(id=DESK, username="desk", email="d@example.com", hashed_password="x", role=desk, is_active=True),
                Patient(id=1, first_name="Test", last_name="Patient", contact_number="5550000", is_active=1),
                Patient(id=2, first_name="Other", last_name="Patient", contact_number="5550000", is_active=1),
                Appointment(id=1, patient_id=1, doctor_id=MEERA, appointment_time=datetime(2026, 12, 25, 10, 30), status="Waiting", token_number="002"),
            ])
            db.commit()

        app = FastAPI()
        app.include_router(appointments.router, prefix="/api/appointments")
        def database():
            with self.sessions() as db:
                yield db
        def signed_in():
            with self.sessions() as db:
                user = db.get(User, self.person)
                user.role.permissions
                return user
        app.dependency_overrides[get_db] = database
        app.dependency_overrides[get_current_active_user] = signed_in
        self.person = DESK
        self.broadcast = patch.object(appointments.manager, "broadcast", AsyncMock())
        self.sent = self.broadcast.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.broadcast.stop()
        self.engine.dispose()

    def add(self, *rows):
        with self.sessions() as db:
            db.add_all(rows)
            db.commit()

    def stored(self, id=1):
        with self.sessions() as db:
            return db.get(Appointment, id)

    def move(self, id=1, **change):
        return self.client.put(f"/api/appointments/{id}/move", json=change)

    def refused(self, response, status, words):
        self.assertEqual(response.status_code, status, response.text)
        self.assertIn(words, response.json()["detail"])
        row = self.stored()
        self.assertEqual((row.doctor_id, row.appointment_time), (MEERA, datetime(2026, 12, 25, 10, 30)))

    def test_another_doctor_keeps_time_token_and_status(self):
        response = self.move(doctor_id=ARVIND)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["doctor"]["username"], "arvind")
        row = self.stored()
        self.assertEqual((row.doctor_id, row.appointment_time, row.token_number, row.status), (ARVIND, datetime(2026, 12, 25, 10, 30), "002", "Waiting"))
        self.sent.assert_awaited_once()

    def test_doctor_and_time_together_and_back(self):
        self.assertEqual(self.move(doctor_id=ARVIND, appointment_time="2026-12-25T15:00:00").status_code, 200)
        row = self.stored()
        self.assertEqual((row.doctor_id, row.appointment_time.hour, row.token_number), (ARVIND, 15, "002"))
        self.assertEqual(self.move(doctor_id=MEERA, appointment_time="2026-12-25T10:30:00").status_code, 200)
        self.assertEqual(self.stored().doctor_id, MEERA)

    def test_another_day_gets_the_next_token_of_that_day(self):
        self.add(Appointment(id=2, patient_id=2, doctor_id=ARVIND, appointment_time=datetime(2026, 12, 28, 9), status="Scheduled", token_number="9"),
                 Appointment(id=3, patient_id=2, doctor_id=ARVIND, appointment_time=datetime(2026, 12, 28, 10), status="Scheduled", token_number="010"))
        self.assertEqual(self.move(appointment_time="2026-12-28T11:00:00").status_code, 200)
        self.assertEqual(self.stored().token_number, "011")

    def test_started_consultation_stays_with_its_doctor(self):
        self.add(Encounter(id=1, patient_id=1, doctor_id=MEERA, appointment_id=1, status="Open"))
        self.refused(self.move(doctor_id=ARVIND), 409, "already started")
        # Another time with the same doctor is still fine.
        self.assertEqual(self.move(appointment_time="2026-12-25T16:00:00").status_code, 200)

    def test_ongoing_stays_with_its_doctor(self):
        with self.sessions() as db:
            db.get(Appointment, 1).status = "Ongoing"
            db.commit()
        self.refused(self.move(doctor_id=ARVIND), 409, "already started")

    def test_closed_appointments_do_not_move(self):
        for status in ("Completed", "Cancelled", "No Show"):
            with self.sessions() as db:
                db.get(Appointment, 1).status = status
                db.commit()
            self.refused(self.move(doctor_id=ARVIND), 409, "closed")

    def test_only_to_a_working_doctor(self):
        self.refused(self.move(doctor_id=DESK), 422, "Choose a doctor")
        self.refused(self.move(doctor_id=999), 422, "Choose a doctor")
        self.refused(self.move(doctor_id=GONE), 409, "no longer takes appointments")

    def test_no_second_booking_with_the_same_doctor_and_time(self):
        self.add(Appointment(id=2, patient_id=1, doctor_id=ARVIND, appointment_time=datetime(2026, 12, 25, 10, 30), status="Scheduled"))
        self.refused(self.move(doctor_id=ARVIND), 409, "already has an appointment")

    def test_holidays_block_another_day_but_not_another_doctor(self):
        self.add(SystemSetting(key="clinic_closures", value='{"weekly_days_off":[],"holidays":[{"date":"2026-12-25","name":"Christmas"},{"date":"2026-12-26","name":"Holiday"}]}'))
        self.refused(self.move(appointment_time="2026-12-26T10:00:00"), 409, "Clinic closed")
        self.assertEqual(self.move(doctor_id=ARVIND).status_code, 200)

    def test_needs_the_right_to_manage_appointments(self):
        self.person = MEERA
        response = self.move(doctor_id=ARVIND)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.stored().doctor_id, MEERA)

    def test_unknown_appointment_and_time_with_a_zone(self):
        self.assertEqual(self.move(id=99, doctor_id=ARVIND).status_code, 404)
        self.assertEqual(self.move(appointment_time="2026-12-25T15:00:00Z").status_code, 422)

    def test_saving_a_status_keeps_the_token(self):
        response = self.client.put("/api/appointments/1", json={"patient_id": 1, "doctor_id": MEERA, "appointment_time": "2026-12-25T10:30:00", "status": "Scheduled"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((self.stored().token_number, self.stored().status), ("002", "Scheduled"))


if __name__ == "__main__":
    unittest.main()
