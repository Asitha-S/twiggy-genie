"""REST routes. Thin: each one reads its input, calls a service and returns the result."""

from typing import Annotated, Literal

from fastapi import APIRouter, Cookie, Depends, Header, Request, Response
from pydantic import BaseModel, Field

from app.config import settings
from app.db import transaction
from app.errors import AppError
from app.services import auth, cart, orders, rate_limit, search

router = APIRouter(prefix="/api")
COOKIE = "twiggy_session"

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
Allergens = Annotated[list[Annotated[str, Field(max_length=40)]], Field(max_length=20)]
Budget = Annotated[int | None, Field(ge=0, le=1_000_000)]


class Profile(BaseModel):
    diet: Diet
    allergens: Allergens = []
    city: str = Field(max_length=40)
    budget: Budget = None


class ProfileUpdate(Profile):
    address_line: str = Field("", max_length=200)


class Signup(ProfileUpdate):
    email: str = Field(max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=200)


class Login(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


class AddItem(BaseModel):
    dish_id: str = Field(max_length=20)
    quantity: int = 1
    mode: Literal["add", "set"] = "add"
    replace_cart: bool = False


class PlaceOrder(BaseModel):
    confirmation_id: str = Field(max_length=100)
    acknowledgements: list[Literal["HIGH_VALUE", "OVER_BUDGET"]] = []


def raw_token(
    authorization: Annotated[str, Header()] = "",
    twiggy_session: Annotated[str, Cookie()] = "",
) -> str:
    scheme, _, value = authorization.partition(" ")
    return value.strip() if scheme.lower() == "bearer" else twiggy_session


def current_user_id(token: Annotated[str, Depends(raw_token)]) -> int:
    """The user always comes from the token, never from the request body."""
    with transaction() as db:
        row = auth.find_token(db, token) if token else None
    if row is None:
        raise AppError("UNAUTHORIZED", "Log in first.")
    return row.user_id


UserId = Annotated[int, Depends(current_user_id)]


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def start_session(db, response: Response, user_id: int) -> None:
    response.set_cookie(
        COOKIE,
        auth.issue_token(db, user_id, "web"),
        max_age=int(auth.TOKEN_LIFE["web"].total_seconds()),
        httponly=True,
        samesite="strict",
        secure=settings.base_url.startswith("https://"),
    )


@router.get("/cities")
def cities() -> list[str]:
    with transaction() as db:
        return auth.cities(db)


@router.post("/auth/signup", status_code=201)
def signup(body: Signup, request: Request, response: Response) -> dict:
    rate_limit.check(f"signup:{client_ip(request)}", settings.login_limit_per_minute)
    with transaction() as db:
        user = auth.create_user(db, **body.model_dump())
        start_session(db, response, user.id)
        return auth.profile(db, user.id)


@router.post("/auth/login")
def login(body: Login, request: Request, response: Response) -> dict:
    rate_limit.check(f"login:{client_ip(request)}", settings.login_limit_per_minute)
    rate_limit.check(f"login:{body.email.lower()}", settings.login_limit_per_minute)
    with transaction() as db:
        user = auth.login(db, body.email, body.password)
        start_session(db, response, user.id)
        return auth.profile(db, user.id)


@router.post("/auth/logout", status_code=204)
def logout(response: Response, token: Annotated[str, Depends(raw_token)]) -> None:
    with transaction() as db:
        auth.revoke_token(db, token)
    response.delete_cookie(COOKIE)


@router.post("/eval/token")
def eval_token(body: Profile, request: Request) -> dict:
    rate_limit.check(f"eval:{client_ip(request)}", settings.eval_token_limit_per_minute)
    with transaction() as db:
        user = auth.create_user(db, **body.model_dump())
        return {"token": auth.issue_token(db, user.id, "mcp")}


@router.post("/mcp-token")
def mcp_token(user_id: UserId) -> dict:
    """A token for this user's own MCP client, such as Claude Desktop."""
    with transaction() as db:
        return {"token": auth.issue_token(db, user_id, "mcp")}


@router.get("/profile")
def get_profile(user_id: UserId) -> dict:
    with transaction() as db:
        return auth.profile(db, user_id)


@router.put("/profile")
def put_profile(body: ProfileUpdate, user_id: UserId) -> dict:
    with transaction() as db:
        return auth.update_profile(db, user_id, **body.model_dump())


@router.get("/restaurants")
def restaurants(
    user_id: UserId,
    query: str = "",
    cuisine: str = "",
    veg_only: bool = False,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    limit: int = 5,
) -> dict:
    with transaction() as db:
        return search.search_restaurants(
            db,
            user_id,
            query=query,
            cuisine=cuisine,
            veg_only=veg_only,
            max_price=max_price,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
            min_spice=min_spice,
            max_spice=max_spice,
            limit=limit,
        )


@router.get("/restaurants/{restaurant_id}/menu")
def menu(
    restaurant_id: str, user_id: UserId, query: str = "", max_price: int | None = None
) -> dict:
    with transaction() as db:
        return search.get_menu(db, user_id, restaurant_id, query, max_price)


@router.get("/cart")
def get_cart(user_id: UserId) -> dict:
    with transaction() as db:
        return cart.view_cart(db, user_id)


@router.post("/cart/items")
def add_item(body: AddItem, user_id: UserId) -> dict:
    with transaction() as db:
        return cart.add_to_cart(db, user_id, **body.model_dump())


@router.post("/orders/preview")
def preview(user_id: UserId) -> dict:
    with transaction() as db:
        return orders.preview_order(db, user_id)


@router.post("/orders", status_code=201)
def place(body: PlaceOrder, user_id: UserId) -> dict:
    with transaction() as db:
        return orders.place_order(db, user_id, body.confirmation_id, list(body.acknowledgements))


@router.get("/orders")
def order_list(user_id: UserId) -> list[dict]:
    with transaction() as db:
        return orders.list_orders(db, user_id)


@router.get("/orders/{order_id}")
def order_detail(order_id: int, user_id: UserId) -> dict:
    with transaction() as db:
        return orders.track_order(db, user_id, order_id)


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: int, user_id: UserId) -> dict:
    with transaction() as db:
        return orders.cancel_order(db, user_id, order_id)
