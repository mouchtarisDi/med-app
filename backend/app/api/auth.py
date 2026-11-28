# Authentication API endpoints

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload
from app.api.deps import get_current_user
from app.db.session import get_db
from app.core.permissions import get_permissions_for_roles
from app.db.models import ClinicMembership, User
from app.schemas.errors import ErrorRead
from app.schemas.user import StaffClinic, UserCreate, UserOut
from app.schemas.token import Token
from app.core.security import get_password_hash, verify_password, create_access_token

class AuthenticationRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                response = await original(request)
            except RequestValidationError:
                response = JSONResponse(status_code=422, content={"detail": "Invalid authentication request"})
            except HTTPException as error:
                response = JSONResponse(status_code=error.status_code, content={"detail": error.detail},
                                        headers=error.headers)
            except Exception:
                response = JSONResponse(status_code=500, content={"detail": "Authentication operation failed"})
            response.headers["Cache-Control"] = "no-store"
            return response

        return handler


router = APIRouter(prefix="/auth", tags=["Authentication"], route_class=AuthenticationRoute,
                   responses={422: {"model": ErrorRead}})

@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def register_user(user_in: UserCreate, db: Session = Depends(get_db)):
    existing_user = db.query(User).filter(User.email == user_in.email).first()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered"
        )

    hashed_pw = get_password_hash(user_in.password)
    new_user = User(
        email=user_in.email,
        hashed_password=hashed_pw,
        full_name=user_in.full_name
    )

    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    return new_user

# Authenticates credentials and returns a JWT access token
@router.post("/login", response_model=Token)
def login_for_access_token(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db)
):
    # OAuth2 specification uses 'username' field to transport the user identifier (email)
    user = db.query(User).filter(User.email == form_data.username).first()
    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token = create_access_token(data={"sub": str(user.id)})
    return {"access_token": access_token, "token_type": "bearer"}


@router.get("/me", response_model=UserOut)
def read_current_user(
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    return current_user


@router.get("/clinics", response_model=list[StaffClinic])
def list_my_clinics(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    memberships = db.scalars(
        select(ClinicMembership).where(ClinicMembership.user_id == current_user.id)
        .options(joinedload(ClinicMembership.clinic), selectinload(ClinicMembership.roles))
        .order_by(ClinicMembership.clinic_id)
    )
    clinics = []
    for membership in memberships:
        roles = sorted(role.role for role in membership.roles)
        clinics.append(StaffClinic(
            id=membership.clinic_id, name=membership.clinic.name, roles=roles,
            permissions=sorted(get_permissions_for_roles(roles)),
        ))
    return clinics
