"""Explicit, strict resource-unit parsing helpers (Python 2.7/3.6+)."""
import decimal
import re

_NUMBER = r'(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)'
try:
    text_types = (basestring,)
    integer_types = (int, long)
except NameError:
    text_types = (str,)
    integer_types = (int,)


def _number(value, label):
    if isinstance(value, bool):
        raise ValueError('%s must be a number, not bool' % label)
    if isinstance(value, integer_types):
        result = value
    elif isinstance(value, (float, decimal.Decimal)):
        result = value
        if not decimal.Decimal(str(result)).is_finite():
            raise ValueError('%s must be finite' % label)
    else:
        raise TypeError('%s must be a number' % label)
    if result < 0:
        raise ValueError('%s must not be negative' % label)
    return result


def _parse(value, factors, label):
    if isinstance(value, bool):
        raise ValueError('%s must not be boolean' % label)
    if isinstance(value, integer_types + (float, decimal.Decimal)):
        return _number(value, label)
    if not isinstance(value, text_types):
        raise TypeError('%s must be text or numeric' % label)
    text = value.strip()
    match = re.match(r'^(' + _NUMBER + r')\s*([A-Za-z/%]+)$', text)
    if not match:
        raise ValueError('ambiguous or invalid %s: %r' % (label, value))
    unit = match.group(2)
    if unit not in factors:
        raise ValueError('unsupported %s unit: %s' % (label, unit))
    number = decimal.Decimal(match.group(1))
    factor = decimal.Decimal(str(factors[unit]))
    # Decimal's default precision (28) would silently round otherwise exact
    # large quantities. Reserve enough significant digits for both operands.
    with decimal.localcontext() as context:
        context.prec = max(28, len(number.as_tuple().digits) + len(factor.as_tuple().digits) + 2)
        result = number * factor
    if not result.is_finite():
        raise ValueError('%s is out of range' % label)
    return result


_BYTE_FACTORS = {'B': 1, 'kB': 1000, 'MB': 1000 ** 2, 'GB': 1000 ** 3,
                 'TB': 1000 ** 4, 'KiB': 1024, 'MiB': 1024 ** 2,
                 'GiB': 1024 ** 3, 'TiB': 1024 ** 4}
_RATE_FACTORS = dict((key + '/s', value) for key, value in _BYTE_FACTORS.items())
_RATE_FACTORS.update({'bps': decimal.Decimal(1) / 8})
_CPU_FACTORS = {'core': 1, 'cores': 1, 'cpu': 1, 'cpus': 1,
                'm': decimal.Decimal('0.001'), 'millicore': decimal.Decimal('0.001'),
                'millicores': decimal.Decimal('0.001'), '%': decimal.Decimal('0.01'), 'percent': decimal.Decimal('0.01')}


def _clean(result):
    if not isinstance(result, decimal.Decimal):
        return result
    if result == result.to_integral_value():
        return int(result)
    return float(result)


def parse_bytes(value):
    """Return exact whole bytes; numeric inputs mean bytes, kB is SI and KiB IEC."""
    result = _parse(value, _BYTE_FACTORS, 'byte quantity')
    if isinstance(result, decimal.Decimal):
        if result != result.to_integral_value():
            raise ValueError('byte quantity must resolve to a whole byte')
        return int(result)
    if isinstance(result, float) and not result.is_integer():
        raise ValueError('byte quantity must resolve to a whole byte')
    return int(result)


def parse_rate(value):
    """Return byte/second; bps means bits per second, numeric inputs mean B/s."""
    return _clean(_parse(value, _RATE_FACTORS, 'rate'))


def parse_cpu(value):
    """Return core count; percentage is relative to one core (100% = 1 core)."""
    return _clean(_parse(value, _CPU_FACTORS, 'CPU quantity'))


def format_bytes(value):
    """Format non-negative integral bytes using IEC units."""
    amount = _number(value, 'byte quantity')
    if amount != int(amount):
        raise ValueError('byte quantity must be integral')
    amount = int(amount)
    for suffix, factor in (('TiB', 1024 ** 4), ('GiB', 1024 ** 3),
                           ('MiB', 1024 ** 2), ('KiB', 1024)):
        if amount >= factor:
            return '%.2f %s' % (float(amount) / factor, suffix)
    return '%d B' % amount
