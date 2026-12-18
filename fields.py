from decimal import Decimal, InvalidOperation
import re


def identifier(value):
    return re.fullmatch(r"[A-Za-z0-9-]{1,24}", value) is not None


def decimal_in_range(value, minimum, maximum):
    try:
        number = Decimal(value)
        if not number.is_finite() or not minimum <= number <= maximum:
            return None
        if number != number.quantize(Decimal(".01")):
            return None
        return float(number)
    except (InvalidOperation, ValueError):
        return None


def int_value(value):
    raw = str(value)
    return int(raw) if re.fullmatch(r"[0-9]{1,18}", raw) else None


def valid_term(value):
    return re.fullmatch(r"20[0-9]{2}-[12]", value) is not None



def page_window(total, requested, size):
    pages = max(1, (total + size - 1) // size)
    page = min(pages, max(1, requested))
    return page, pages, (page - 1) * size
