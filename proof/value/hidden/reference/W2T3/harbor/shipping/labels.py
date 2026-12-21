def label_ref(order_id, parcel_no):
    return f"HBR-{order_id.upper().replace('_', '-')}-{parcel_no}"[:32]
