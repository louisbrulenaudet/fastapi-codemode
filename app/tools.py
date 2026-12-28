from typing import Annotated, Literal

from pydantic import Field

from app.catalog import Catalog

catalog = Catalog()

Cents = Annotated[int, Field(ge=0, le=1_000_000)]
Quantity = Annotated[int, Field(ge=1, le=100)]


@catalog.tool
def unit_price(product: Literal["coffee", "tea"]) -> Cents:
    """Look up a product's unit price in cents."""
    return {"coffee": 350, "tea": 225}[product]


@catalog.tool
def line_total(unit_cents: Cents, quantity: Quantity) -> int:
    """Calculate the total in cents for one order line."""
    return unit_cents * quantity
