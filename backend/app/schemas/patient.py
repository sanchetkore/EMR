from pydantic import BaseModel, NaiveDatetime, field_validator
from typing import Optional, List
from datetime import date, datetime
from app.schemas.user import User, UserBasic

class PatientBase(BaseModel):
    first_name: str
    last_name: str
    dob: Optional[date] = None
    gender: str
    language: Optional[str] = None
    opd_number: Optional[str] = None
    contact_number: str
    email: Optional[str] = None
    blood_group: Optional[str] = None
    emergency_contact: Optional[str] = None
    emergency_phone: Optional[str] = None
    address: Optional[str] = None
    is_active: Optional[int] = 1

class PatientCreate(PatientBase):
    pass

class Patient(PatientBase):
    id: int

    @field_validator("gender", mode="before")
    @classmethod
    def format_missing_gender(cls, value):
        return "" if value is None else value

    class Config:
        from_attributes = True
        orm_mode = True

class AppointmentStatusConfigBase(BaseModel):
    name: str
    color: Optional[str] = None
    is_active: Optional[int] = 1

class AppointmentStatusConfigCreate(AppointmentStatusConfigBase):
    pass

class AppointmentStatusConfig(AppointmentStatusConfigBase):
    id: int
    class Config:
        from_attributes = True
        orm_mode = True

class AppointmentTypeConfigBase(BaseModel):
    name: str
    rate: float = 0.0
    is_active: Optional[int] = 1

class AppointmentTypeConfigCreate(AppointmentTypeConfigBase):
    pass

class AppointmentTypeConfig(AppointmentTypeConfigBase):
    id: int
    class Config:
        from_attributes = True
        orm_mode = True

class AppointmentBase(BaseModel):
    patient_id: int
    doctor_id: int
    appointment_type_id: Optional[int] = None
    appointment_time: datetime
    status: Optional[str] = "Scheduled"
    token_number: Optional[str] = None

class AppointmentCreate(AppointmentBase):
    pass

class AppointmentMove(BaseModel):
    """What is left out stays as it is."""
    doctor_id: Optional[int] = None
    # Clinic time, stored without a time zone.
    appointment_time: Optional[NaiveDatetime] = None

class Appointment(AppointmentBase):
    id: int
    patient: Optional[Patient] = None
    doctor: Optional[UserBasic] = None
    appointment_type: Optional[AppointmentTypeConfig] = None
    last_visit_date: Optional[datetime] = None
    encounter_id: Optional[int] = None
    encounter_status: Optional[str] = None
    class Config:
        from_attributes = True

class PatientAISummaryBase(BaseModel):
    summary_text: str

class PatientAISummaryCreate(PatientAISummaryBase):
    patient_id: int

class PatientAISummarySchema(PatientAISummaryBase):
    id: int
    patient_id: int
    last_updated_at: datetime
    class Config:
        from_attributes = True
        orm_mode = True
