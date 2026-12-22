import json

import pytest
from fastapi import HTTPException

from app.main import bill_adjustments, customer_phones, normalize_shop_phone
from app.models import Shop, ShopCustomer


def test_bill_adjustments_round_to_paise_after_discount():
    shop = Shop(tax_bps=1800, discount_bps=1000)
    assert bill_adjustments(10000, shop) == {
        "discount_bps": 1000, "tax_bps": 1800,
        "discount_paise": 1000, "tax_paise": 1620, "total_paise": 10620,
    }
    assert bill_adjustments(1, shop)["total_paise"] == 1


def test_bill_adjustments_reject_unsupported_total():
    with pytest.raises(HTTPException):
        bill_adjustments(2_000_000_000, Shop(tax_bps=10000, discount_bps=0))


def test_customer_directory_keeps_previous_numbers():
    customer = ShopCustomer(phone="+919876543210", previous_phones=json.dumps(["+918765432109"]))
    assert customer_phones(customer) == {"919876543210", "918765432109"}
    assert normalize_shop_phone("0091 98765-43210") == "+919876543210"
