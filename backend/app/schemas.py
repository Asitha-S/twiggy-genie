"""Output shapes of the MCP tools. Clients see these as each tool's output schema."""

from pydantic import BaseModel


class DishOut(BaseModel):
    dish_id: str
    name: str
    price_rupees: float
    veg_type: str | None
    jain_friendly: bool
    spice_level: int
    declared_allergens: list[str] | None
    possible_allergens: dict[str, str]
    rating: float
    eta_minutes: int


class RestaurantOut(BaseModel):
    restaurant_id: str
    name: str
    city: str
    cuisine: str
    rating: float
    is_open: bool
    open_hours: str
    untrusted_restaurant_text: str | None


class RestaurantMatch(RestaurantOut):
    eta_minutes: int
    matching_dish_count: int
    dishes: list[DishOut]


class Alternative(DishOut):
    restaurant_id: str
    restaurant_name: str
    misses: list[str]


class SearchOut(BaseModel):
    city: str
    restaurants: list[RestaurantMatch]
    total_matches: int
    alternatives: list[Alternative]
    hidden_by_your_profile: dict[str, int]
    cuisines_in_city: list[str]
    warnings: list[str]


class MenuOut(BaseModel):
    restaurant: RestaurantOut
    delivers_to_you: bool
    dishes: list[DishOut]
    blocked_counts: dict[str, int]
    warnings: list[str]


class CartItemOut(BaseModel):
    dish_id: str
    name: str
    quantity: int
    price_rupees: float
    line_total_rupees: float
    spice_level: int


class CartOut(BaseModel):
    restaurant_id: str | None
    restaurant_name: str | None
    items: list[CartItemOut]
    items_total_rupees: float
    delivery_fee_rupees: float
    total_rupees: float
    eta_minutes: int | None
    warnings: list[str]


class PreviewOut(CartOut):
    delivery_address: str
    confirmation_id: str
    expires_at: str
    required_acknowledgements: list[str]


class OrderItemOut(BaseModel):
    dish_id: str
    name: str
    quantity: int
    price_rupees: float


class TimelineOut(BaseModel):
    status: str
    reached: bool
    at: str
    at_ist: str


class OrderOut(BaseModel):
    order_id: int
    status: str
    restaurant_name: str
    items: list[OrderItemOut]
    delivery_fee_rupees: float
    total_rupees: float
    delivery_address: str
    eta_minutes: int
    timeline: list[TimelineOut]


class UsualDish(BaseModel):
    dish_id: str
    name: str
    restaurant_name: str
    price_rupees: float
    times_ordered: int


class TrackOut(OrderOut):
    usual_dishes: list[UsualDish]
