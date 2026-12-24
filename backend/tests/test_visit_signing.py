"""Signing a visit must succeed and send the prescription, whatever happens to the patient summary."""
import os
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@127.0.0.1:1/emr_test")
os.environ.setdefault("SECRET_KEY", "isolated-signing-test-key-not-for-production")

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.api import patient_brain, visits
from app.api.deps import get_current_active_user
from app.core.database import Base, get_db
from app.models.encounter import Encounter
from app.models.patient import Patient
from app.models.patient_brain import BrainSnapshot, OpenLoop
from app.models.user import Role, User


class VisitSigningTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        with self.sessions() as db:
            db.add(User(id=2, username="doctor", email="doctor@example.test", hashed_password="x", is_active=1, role=Role(name="Admin")))
            db.add(Patient(id=1, first_name="Test", last_name="Patient", is_active=1))
            db.add(Encounter(id=1, patient_id=1, doctor_id=2, status="Open"))
            db.commit()

        app = FastAPI()
        app.include_router(visits.router, prefix="/api/visits")
        app.include_router(patient_brain.router, prefix="/api")

        def database():
            with self.sessions() as db:
                yield db

        def doctor():
            with self.sessions() as db:
                user = db.get(User, 2)
                user.role
                return user

        app.dependency_overrides[get_db] = database
        app.dependency_overrides[get_current_active_user] = doctor
        self.client = TestClient(app, raise_server_exceptions=False)

        # Nothing may leave the machine: no WhatsApp, no SMS, no AI request.
        self.whatsapp = self.stand_in("app.services.whatsapp_service.send_prescription_whatsapp")
        self.sms = self.stand_in("app.services.sms_service.send_prescription_sms")
        self.stand_in("app.services.ai_summary_service.background_ai_summary_task")

    def stand_in(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def tearDown(self):
        self.client.close()
        self.engine.dispose()

    def add_open_item(self, **fields):
        with self.sessions() as db:
            db.add(OpenLoop(patient_id=1, type="lab", description="HbA1c", target_code="HBA1C", **fields))
            db.commit()

    def sign(self):
        return self.client.put("/api/visits/1", json={
            "expected_version": 1, "status": "Completed", "prescriptions": [{"name": "Metformin 500 mg", "morning": "1"}],
        })

    def assert_signed_and_sent(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        with self.sessions() as db:
            visit = db.get(Encounter, 1)
            self.assertEqual(visit.status, "Completed")
            self.assertIsNotNone(visit.signed_at)
        self.whatsapp.assert_called_once()
        self.sms.assert_called_once()

    def test_signing_with_a_dated_open_item(self):
        due = date.today() - timedelta(days=5)
        self.add_open_item(expected_date=due)

        self.assert_signed_and_sent(self.sign())

        with self.sessions() as db:
            self.assertEqual(db.query(BrainSnapshot).count(), 1)
        stored = self.client.get("/api/patients/1/brain")
        self.assertEqual(stored.status_code, 200, stored.text)
        self.assertEqual(stored.json()["open_loops"][0]["expected_date"], due.isoformat())
        fresh = self.client.get("/api/patients/1/brain", params={"refresh": True})
        self.assertEqual(fresh.status_code, 200, fresh.text)
        self.assertEqual(fresh.json()["open_loops"], stored.json()["open_loops"])

    def test_signing_with_an_open_item_without_a_due_date(self):
        self.add_open_item()
        self.assert_signed_and_sent(self.sign())
        self.assertEqual(self.client.get("/api/patients/1/brain").status_code, 200)

    def test_signing_survives_a_summary_that_cannot_be_stored(self):
        def broken_summary(db, patient_id, force_refresh=False):
            db.add(BrainSnapshot(patient_id=patient_id, snapshot_json={"secret diagnosis": datetime.now()}))
            db.commit()

        self.stand_in("app.services.patient_brain_service.get_or_build_patient_brain", new=broken_summary)
        with self.assertLogs("app.api.visits", level="ERROR") as logs:
            response = self.sign()

        self.assert_signed_and_sent(response)
        self.assertIn("visit 1", logs.output[0])
        self.assertNotIn("secret diagnosis", "".join(logs.output))


if __name__ == "__main__":
    unittest.main()
