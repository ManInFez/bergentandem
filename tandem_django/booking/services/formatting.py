def as_phone_number(phone_number):
    if not phone_number:
        return phone_number or ""
    return f"+{phone_number}"


def as_weight(weight):
    if weight is None or weight == "":
        return ""
    return f"{weight}kg"


def as_time(time_slot):
    from ..models import TIME_SLOTS

    try:
        index = int(time_slot)
    except (TypeError, ValueError):
        return "Timeslot error"
    return TIME_SLOTS[index] if 0 <= index < len(TIME_SLOTS) else "Timeslot error"
