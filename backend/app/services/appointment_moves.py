"""Moving a booked appointment to another doctor, another time, or both."""
from datetime import datetime, timedelta

from fastapi import HTTPException

from app.models.encounter import Encounter
from app.models.patient import Appointment
from app.models.user import User
from app.services.clinic_closures import check_booking_day

CLOSED = ("Completed", "Cancelled", "No Show")


def next_token(db, day):
    """Tokens count through the whole clinic, one series per day."""
    start = datetime.combine(day, datetime.min.time())
    tokens = db.query(Appointment.token_number).filter(
        Appointment.appointment_time >= start,
        Appointment.appointment_time < start + timedelta(days=1),
        Appointment.token_number.isnot(None),
    )
    numbers = [int(token) for (token,) in tokens if token.isdecimal()]
    return f"{max(numbers, default=0) + 1:03d}"


def move_appointment(db, appointment_id, doctor_id=None, appointment_time=None):
    # Locked, so a consultation that starts at this moment is not missed.
    appointment = db.query(Appointment).filter(Appointment.id == appointment_id).with_for_update().first()
    if not appointment:
        raise HTTPException(404, "Appointment not found")
    if appointment.status in CLOSED:
        raise HTTPException(409, "This appointment is closed and can no longer be moved.")

    doctor_id = appointment.doctor_id if doctor_id is None else doctor_id
    appointment_time = appointment_time or appointment.appointment_time
    new_doctor = doctor_id != appointment.doctor_id
    new_time = appointment_time != appointment.appointment_time
    if not new_doctor and not new_time:
        return appointment

    if new_doctor:
        # The notes belong to the doctor who began them, and only that doctor can sign them.
        started = db.query(Encounter.id).filter(Encounter.appointment_id == appointment.id).first()
        if started or appointment.status == "Ongoing":
            raise HTTPException(409, "The consultation has already started, so this patient cannot be moved to another doctor.")
        doctor = db.query(User).filter(User.id == doctor_id).first()
        if not doctor or not doctor.role or doctor.role.name != "Doctor":
            raise HTTPException(422, "Choose a doctor of this clinic.")
        if not doctor.is_active:
            raise HTTPException(409, "This doctor no longer takes appointments. Choose another doctor.")

    new_day = appointment_time.date() != appointment.appointment_time.date()
    if new_day:
        check_booking_day(db, appointment_time.date())

    minute = appointment_time.replace(second=0, microsecond=0)
    duplicate = db.query(Appointment.id).filter(
        Appointment.id != appointment.id,
        Appointment.patient_id == appointment.patient_id,
        Appointment.doctor_id == doctor_id,
        Appointment.appointment_time >= minute,
        Appointment.appointment_time < minute + timedelta(minutes=1),
        Appointment.status != "Cancelled",
    ).first()
    if duplicate:
        raise HTTPException(409, "This patient already has an appointment with this doctor at this time.")

    # The patient keeps the token of the day. On another day that number may be taken.
    if new_day:
        appointment.token_number = next_token(db, appointment_time.date())
    appointment.doctor_id = doctor_id
    appointment.appointment_time = appointment_time
    return appointment
