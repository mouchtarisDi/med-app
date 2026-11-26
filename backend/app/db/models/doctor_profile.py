from sqlalchemy import Boolean, Column, ForeignKey, Index, Integer, UniqueConstraint, true
from sqlalchemy.orm import relationship

from app.db.session import Base


class DoctorProfile(Base):
    __tablename__ = "doctor_profiles"
    __table_args__ = (
        UniqueConstraint("clinic_id", "user_id", name="uq_doctor_profiles_clinic_user"),
        UniqueConstraint("clinic_id", "id", name="uq_doctor_profiles_clinic_id"),
        Index("ix_doctor_profiles_user_id", "user_id"),
    )

    id = Column(Integer, primary_key=True)
    clinic_id = Column(Integer, ForeignKey("clinics.id", name="fk_doctor_profiles_clinic", ondelete="RESTRICT"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", name="fk_doctor_profiles_user", ondelete="RESTRICT"), nullable=False)
    is_active = Column(Boolean, nullable=False, server_default=true())

    clinic = relationship("Clinic")
    user = relationship("User")
