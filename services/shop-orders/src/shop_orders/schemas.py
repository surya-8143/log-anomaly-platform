"""Request and answer shapes of the orders API (ADR 0015).

`POST /orders` receives what the storefront's checkout sends
(services/shop-storefront/src/orders.ts). The shapes move to `contracts/` in task 4.4.
"""

import uuid
from datetime import datetime
from typing import Annotated, Self

from pydantic import BaseModel, Field, StringConstraints, model_validator

from shop_orders.models import Order

Id = Annotated[str, StringConstraints(min_length=1, max_length=64)]
# strict: a number only; "2", 2.0 and true are refused instead of converted.
Count = Annotated[int, Field(strict=True, ge=1, le=100)]
Cents = Annotated[int, Field(strict=True, ge=0, le=100_000_000)]


class OrderLine(BaseModel):
    product_id: Id
    quantity: Count
    unit_price_cents: Cents


class OrderRequest(BaseModel):
    cart_id: Id
    items: Annotated[list[OrderLine], Field(min_length=1, max_length=100)]
    total_cents: Cents
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]

    @model_validator(mode="after")
    def check_items(self) -> Self:
        products = [line.product_id for line in self.items]
        if len(set(products)) != len(products):
            raise ValueError("each product may appear only once")
        total = sum(line.quantity * line.unit_price_cents for line in self.items)
        if total != self.total_cents:
            raise ValueError(f"total_cents is {self.total_cents}, but the items add up to {total}")
        return self


class OrderOut(BaseModel):
    order_id: uuid.UUID
    cart_id: str
    status: str
    items: list[OrderLine]
    total_cents: int
    currency: str
    payment_id: str | None
    created_at: datetime

    @classmethod
    def of(cls, order: Order) -> Self:
        return cls(
            order_id=order.id,
            cart_id=order.cart_id,
            status=order.status,
            items=[
                OrderLine(
                    product_id=item.product_id,
                    quantity=item.quantity,
                    unit_price_cents=item.unit_price_cents,
                )
                for item in order.items
            ],
            total_cents=order.total_cents,
            currency=order.currency,
            payment_id=order.payment_id,
            created_at=order.created_at,
        )
