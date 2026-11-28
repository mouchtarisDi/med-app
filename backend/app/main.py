from fastapi import FastAPI, Depends
from sqlalchemy.orm import Session
from sqlalchemy import text
from app.db.session import get_db
from app.api.appointments import router as appointments_router
from app.api.billing import router as billing_router
from app.api.auth import router as auth_router
from app.api.dashboard import router as dashboard_router
from app.api.medical_visits import router as medical_visits_router
from app.api.patients import router as patients_router
from app.core.access_logging import configure_access_log_privacy

configure_access_log_privacy()

app = FastAPI(title="Medical Practice Management API")

# Include routing module for authentication endpoints
app.include_router(auth_router)
app.include_router(patients_router)
app.include_router(appointments_router)
app.include_router(medical_visits_router)
app.include_router(billing_router)
app.include_router(dashboard_router)

@app.get("/")
def read_root():
    return {"message": "API is running"}

@app.get("/health/db")
def test_db_connection(db: Session = Depends(get_db)):
    result = db.execute(text("SELECT 1")).scalar()
    return {"database_connected": bool(result)}
