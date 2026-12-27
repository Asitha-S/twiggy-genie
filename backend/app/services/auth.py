import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import DIETS, Address, AuthToken, Cart, Restaurant, User
from app.services.rules import normalize_allergens, unverifiable

hasher = PasswordHasher()
# Checked when the email is unknown, so both failures take about the same time.
DUMMY_HASH = hasher.hash("not a real password")
TOKEN_LIFE = {"web": timedelta(days=7), "mcp": timedelta(days=45)}


def hash_token(token: str) -> str:
    """Tokens are long and random, so a fast hash is enough. Only the hash is stored."""
    return hashlib.sha256(token.encode()).hexdigest()


def city_center(db: Session, city: str) -> tuple[str, float, float]:
    row = db.execute(
        select(Restaurant.city, func.avg(Restaurant.lat), func.avg(Restaurant.lng))
        .where(func.lower(Restaurant.city) == city.strip().lower())
        .group_by(Restaurant.city)
    ).first()
    if row is None:
        raise AppError(
            "INVALID_INPUT", f"We do not deliver in {city[:40]!r}.", "Pick a listed city."
        )
    return row[0], float(row[1]), float(row[2])


def cities(db: Session) -> list[str]:
    return list(db.scalars(select(Restaurant.city).distinct().order_by(Restaurant.city)))


def _budget_paise(budget: int | None) -> int | None:
    return None if budget is None else budget * 100


def create_user(
    db: Session,
    *,
    diet: str,
    allergens: list[str],
    city: str,
    budget: int | None,
    address_line: str = "",
    email: str | None = None,
    password: str | None = None,
) -> User:
    if diet not in DIETS:
        raise AppError("INVALID_INPUT", "Unknown diet.", f"Use one of {', '.join(DIETS)}.")
    name, lat, lng = city_center(db, city)
    user = User(
        email=email.strip().lower() if email else None,
        password_hash=hasher.hash(password) if password else None,
        diet=diet,
        allergens=normalize_allergens(allergens),
        budget_paise=_budget_paise(budget),
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError as error:  # the unique email also stops two sign-ups at the same moment
        raise AppError("EMAIL_TAKEN", "An account with this email already exists.") from error
    line = address_line.strip() or f"Central {name}"
    db.add(Address(user_id=user.id, line=line, city=name, lat=lat, lng=lng))
    db.add(Cart(user_id=user.id))
    db.flush()
    return user


def login(db: Session, email: str, password: str) -> User:
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    stored = user.password_hash if user and user.password_hash else DUMMY_HASH
    try:
        hasher.verify(stored, password)
    except (Argon2Error, InvalidHashError):
        user = None
    if user is None or not user.password_hash:
        raise AppError("LOGIN_FAILED", "Wrong email or password.")
    return user


def issue_token(
    db: Session,
    user_id: int,
    purpose: str,
    life: timedelta | None = None,
    now: datetime | None = None,
) -> str:
    token = secrets.token_urlsafe(32)
    expires = (now or datetime.now(UTC)) + (life or TOKEN_LIFE[purpose])
    db.add(
        AuthToken(
            user_id=user_id, token_hash=hash_token(token), purpose=purpose, expires_at=expires
        )
    )
    return token


def find_token(
    db: Session, token: str, purpose: str | None = None, now: datetime | None = None
) -> AuthToken | None:
    """Return the live token row, or None if it is unknown, expired, revoked or the wrong kind."""
    row = db.scalar(select(AuthToken).where(AuthToken.token_hash == hash_token(token)))
    if row is None or row.revoked_at or row.expires_at <= (now or datetime.now(UTC)):
        return None
    if purpose and row.purpose != purpose:
        return None
    return row


def revoke_token(db: Session, token: str) -> None:
    row = db.scalar(select(AuthToken).where(AuthToken.token_hash == hash_token(token)))
    if row:
        row.revoked_at = datetime.now(UTC)


def get_user(db: Session, user_id: int) -> User:
    return db.get_one(User, user_id)


def get_address(db: Session, user_id: int) -> Address:
    return db.scalars(select(Address).where(Address.user_id == user_id)).one()


def profile(db: Session, user_id: int) -> dict:
    user, address = get_user(db, user_id), get_address(db, user_id)
    return {
        "email": user.email,
        "diet": user.diet,
        "allergens": user.allergens,
        "allergens_not_fully_verifiable": unverifiable(user.allergens),
        "budget_rupees": None if user.budget_paise is None else user.budget_paise / 100,
        "city": address.city,
        "address_line": address.line,
    }


def update_profile(
    db: Session,
    user_id: int,
    *,
    diet: str,
    allergens: list[str],
    city: str,
    budget: int | None,
    address_line: str,
) -> dict:
    if diet not in DIETS:
        raise AppError("INVALID_INPUT", "Unknown diet.", f"Use one of {', '.join(DIETS)}.")
    user, address = get_user(db, user_id), get_address(db, user_id)
    name, lat, lng = city_center(db, city)
    user.diet, user.allergens = diet, normalize_allergens(allergens)
    user.budget_paise = _budget_paise(budget)
    address.city, address.lat, address.lng = name, lat, lng
    address.line = address_line.strip() or f"Central {name}"
    db.flush()
    return profile(db, user_id)
