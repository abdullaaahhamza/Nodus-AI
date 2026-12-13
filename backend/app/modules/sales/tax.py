"""Deterministic GST arithmetic for MRP-inclusive retail pricing. No LLM ever touches this.

Indian retail convention: the selling price printed/charged is GST-inclusive. For a line:
    gross      = unit_price * qty
    discount   = gross * discount_percent / 100
    net        = gross - discount                (GST inclusive)
    taxable    = net / (1 + rate/100)
    tax        = net - taxable
Intra-state supply splits tax equally into CGST + SGST; inter-state uses IGST.
The rate itself comes from the batch/medicine configuration, which must be verified against CBIC
notifications (see docs/07-compliance.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.core.india import money

HUNDRED = Decimal("100")


@dataclass(frozen=True)
class LineTax:
    gross: Decimal
    discount: Decimal
    taxable: Decimal
    tax: Decimal
    cgst: Decimal
    sgst: Decimal
    igst: Decimal
    total: Decimal


def line_tax(
    unit_price: Decimal, quantity: Decimal, gst_rate: Decimal, discount_percent: Decimal, inter_state: bool
) -> LineTax:
    gross = money(unit_price * quantity)
    discount = money(gross * discount_percent / HUNDRED)
    net = gross - discount
    taxable = money(net / (Decimal(1) + gst_rate / HUNDRED))
    tax = net - taxable
    if inter_state:
        cgst = sgst = Decimal("0.00")
        igst = tax
    else:
        cgst = money(tax / 2)
        sgst = tax - cgst
        igst = Decimal("0.00")
    return LineTax(gross=gross, discount=discount, taxable=taxable, tax=tax, cgst=cgst, sgst=sgst, igst=igst, total=net)


def round_off(amount: Decimal) -> tuple[Decimal, Decimal]:
    """Round the invoice total to the nearest rupee; returns (rounded_total, round_off)."""
    rounded = amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return money(rounded), money(rounded - amount)
