from harbor.shipping.errors import ShippingError
from harbor.shipping.weight import chargeable_weight_g
from harbor.shipping.zones import load


def quote(weight_g, dims_cm, zone):
    table = load()
    if zone not in table:
        raise ShippingError(f"unknown zone {zone}")
    cg = chargeable_weight_g(weight_g, dims_cm)
    z = table[zone]
    return {"zone": zone, "chargeable_g": cg,
            "price_cents": z["base_cents"] + z["per_half_kg_cents"] * max(0, (cg - 500) // 500)}
