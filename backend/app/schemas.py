from datetime import date
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field, field_validator
import re

class CustomerIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    mobile_number: str = Field(min_length=10, max_length=16)
    address: str | None = Field(default=None, max_length=240)
    notes: str | None = None
    @field_validator("name")
    @classmethod
    def clean_name(cls, value):
        value = " ".join(value.split())
        if not value: raise ValueError("Enter the customer's name.")
        return value
    @field_validator("mobile_number")
    @classmethod
    def clean_mobile(cls, value):
        value = value.strip().replace(" ", "").replace("-", "")
        if value.startswith("00"): value = "+" + value[2:]
        if re.fullmatch(r"\+?[1-9]\d{9,14}", value) is None: raise ValueError("Enter a valid phone number with country code, such as +919876543210.")
        return value if value.startswith("+") else "+" + value

class CustomerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int; name: str; mobile_number: str; address: str | None; notes: str | None; status: str
    created_at: object; updated_at: object

class TransactionIn(BaseModel):
    customer_id: int
    transaction_type: str
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    reason: str = Field(min_length=1, max_length=240)
    transaction_date: date
    payment_method: str | None = None
    notes: str | None = None
    idempotency_key: str = Field(min_length=8, max_length=64)
    allow_credit: bool = False
    @field_validator("transaction_type")
    @classmethod
    def valid_type(cls, value):
        if value not in {"given", "received"}: raise ValueError("Choose Give or Receive.")
        return value
    @field_validator("reason")
    @classmethod
    def reason_present(cls, value):
        value = value.strip()
        if not value: raise ValueError("Add a reason for this transaction.")
        return value
    @field_validator("payment_method")
    @classmethod
    def valid_method(cls, value):
        if value is not None and value not in {"Cash", "UPI", "Bank Transfer", "Other"}: raise ValueError("Choose a valid payment method.")
        return value
