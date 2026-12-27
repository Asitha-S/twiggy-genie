from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

DIETS = ("veg", "jain", "eggetarian", "nonveg")


class Base(DeclarativeBase):
    type_annotation_map = {  # noqa: RUF012
        datetime: DateTime(timezone=True),
        dict: JSONB,
        list: JSONB,
        list[str]: ARRAY(String),
    }


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("diet in ('veg','jain','eggetarian','nonveg')", name="ck_users_diet"),
        CheckConstraint("budget_paise >= 0", name="ck_users_budget"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str | None] = mapped_column(unique=True)  # empty for eval users
    password_hash: Mapped[str | None]
    diet: Mapped[str]
    allergens: Mapped[list[str]]
    budget_paise: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Address(Base):
    __tablename__ = "addresses"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    line: Mapped[str]
    city: Mapped[str]
    lat: Mapped[float]
    lng: Mapped[float]


class AuthToken(Base):
    __tablename__ = "auth_tokens"
    __table_args__ = (CheckConstraint("purpose in ('web','mcp')", name="ck_tokens_purpose"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(unique=True)
    purpose: Mapped[str]
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]


class Restaurant(Base):
    __tablename__ = "restaurants"
    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    city: Mapped[str] = mapped_column(index=True)
    cuisine: Mapped[str]
    description: Mapped[str]  # untrusted text
    description_flagged: Mapped[bool]  # looks like a prompt injection, so never shown
    lat: Mapped[float]
    lng: Mapped[float]
    rating: Mapped[float]
    open_hours: Mapped[str]  # information only
    is_open: Mapped[bool]
    price_band: Mapped[int]
    dishes: Mapped[list["Dish"]] = relationship(back_populates="restaurant", order_by="Dish.id")


class Dish(Base):
    __tablename__ = "dishes"
    __table_args__ = (
        CheckConstraint("price_paise > 0", name="ck_dishes_price"),
        CheckConstraint("spice_level between 0 and 5", name="ck_dishes_spice"),
    )
    id: Mapped[str] = mapped_column(primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"), index=True)
    name: Mapped[str]
    veg_type: Mapped[str | None]
    jain_friendly: Mapped[bool]
    spice_level: Mapped[int]
    allergens: Mapped[list[str] | None]  # null: unknown. Empty: none declared.
    inferred_allergens: Mapped[dict]  # allergen -> reason
    data_flags: Mapped[list[str]]
    price_paise: Mapped[int]
    prep_minutes: Mapped[int]
    rating: Mapped[float]
    restaurant: Mapped[Restaurant] = relationship(back_populates="dishes")


class Cart(Base):
    __tablename__ = "carts"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    version: Mapped[int] = mapped_column(default=1)  # goes up on every change


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (
        UniqueConstraint("cart_id", "dish_id"),
        CheckConstraint("quantity between 1 and 50", name="ck_cart_items_quantity"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    cart_id: Mapped[int] = mapped_column(ForeignKey("carts.id", ondelete="CASCADE"))
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"))
    quantity: Mapped[int]


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    restaurant_name: Mapped[str]
    address_line: Mapped[str]
    items_paise: Mapped[int]
    delivery_fee_paise: Mapped[int]
    total_paise: Mapped[int]
    prep_minutes: Mapped[int]
    travel_minutes: Mapped[int]
    placed_at: Mapped[datetime]
    cancelled_at: Mapped[datetime | None]


class OrderItem(Base):
    __tablename__ = "order_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"))
    name: Mapped[str]
    price_paise: Mapped[int]
    quantity: Mapped[int]


class Confirmation(Base):
    __tablename__ = "confirmations"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    code_hash: Mapped[str] = mapped_column(unique=True)
    cart_version: Mapped[int]
    address: Mapped[dict]
    items: Mapped[list]  # [{dish_id, quantity, price_paise}]
    total_paise: Mapped[int]
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]
    # Unique, so that even a bug could not attach two orders to one confirmation.
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), unique=True)


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    pending_preview: Mapped[dict | None]  # the preview last shown to the user
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    body: Mapped[dict]  # one chat message in the LLM's format
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AgentRun(Base):
    __tablename__ = "agent_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    model: Mapped[str]
    tool_calls: Mapped[int]
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    latency_ms: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
