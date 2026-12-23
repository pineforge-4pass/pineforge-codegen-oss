"""Functions of constants, with the last digit TradingView gives them.

TradingView works a call like ``math.log(3.0)`` out before the script runs, with
the functions of a JavaScript engine. They don't always end in the digit that
today's library has: 1.0986122886681096 there, 1.0986122886681098 here.

Those functions take their steps, and the numbers in them, from fdlibm, and so
does this module: ``exp`` from e_exp.c, ``log`` from e_log.c, ``sin``, ``cos`` and
``tan`` from s_sin.c, s_cos.c, s_tan.c, e_rem_pio2.c, k_rem_pio2.c, k_sin.c,
k_cos.c and k_tan.c, ``asin`` from e_asin.c, ``acos`` from e_acos.c and ``atan``
from s_atan.c. The notice of all these files but e_exp.c and k_tan.c:

====================================================
Copyright (C) 1993 by Sun Microsystems, Inc. All rights reserved.

Developed at SunSoft, a Sun Microsystems, Inc. business.
Permission to use, copy, modify, and distribute this
software is freely granted, provided that this notice
is preserved.
====================================================

of e_exp.c:

====================================================
Copyright (C) 2004 by Sun Microsystems, Inc. All rights reserved.

Permission to use, copy, modify, and distribute this
software is freely granted, provided that this notice
is preserved.
====================================================

and of k_tan.c:

====================================================
Copyright 2004 Sun Microsystems, Inc.  All Rights Reserved.

Permission to use, copy, modify, and distribute this
software is freely granted, provided that this notice
is preserved.
====================================================
"""

from __future__ import annotations

import math
from struct import pack, unpack
from sys import float_info


# log(2) and pi / 2 in parts: the first ones so short that a whole number of them is exact.
_LOG2_HIGH, _LOG2_LOW = 6.93147180369123816490e-01, 1.90821492927058770002e-10
_PER_LOG2 = 1.44269504088896338700e+00
_QUARTER = 1.57079632679489655800e+00
_QUARTER_REST = 6.12323399573676603587e-17
_QUARTER_PARTS = (
    (1.57079632673412561417e+00, 6.07710050650619224932e-11),
    (6.07710050630396597660e-11, 2.02226624879595063154e-21),
    (2.02226624871116645580e-21, 8.47842766036889956997e-32),
)
_PER_QUARTER = 6.36619772367581382433e-01
_EIGHTH, _EIGHTH_REST = 7.85398163397448278999e-01, 3.06161699786838301793e-17

# pi / 2 in pieces of 24 bits, and the first 66 such pieces of 2 / pi in one number.
_QUARTER_WORDS = (1.57079625129699707031e+00, 7.54978941586159635335e-08,
                  5.39030252995776476554e-15, 3.28200341580791294123e-22,
                  1.27065575308067607349e-29)
_PER_QUARTER_DIGITS = int(
    "A2F9836E4E441529FC2757D1F534DDC0DB6295993C439041FE5163ABDEBBC561B7246E3A"
    "424DD2E006492EEA09D1921CFE1DEB1CB129A73EE88235F52EBB4484E99C7026B45F7E41"
    "3991D639835339F49C845F8BBDF9283B1FF897FFDE05980FEF2F118B5A0A6D1F6D367ECF"
    "27CB09B74F463F669E5FEA2D7527BAC7EBE5F17B3D0739F78A5292EA6BFB5FB11F8D5D08"
    "56033046FC7B6BABF0CFBC209AF4361DA9E391615EE61B086599855F14A068408DFFD880"
    "4D73273106061556CA73A8C960E27BC08C6B", 16)

_EXP = (1.66666666666666019037e-01, -2.77777777770155933842e-03, 6.61375632143793436117e-05,
        -1.65339022054652515390e-06, 4.13813679705723846039e-08)
_LOG = (6.666666666666735130e-01, 3.999999999940941908e-01, 2.857142874366239149e-01,
        2.222219843214978396e-01, 1.818357216161805012e-01, 1.531383769920937332e-01,
        1.479819860511658591e-01)
_SIN = (-1.66666666666666324348e-01, 8.33333333332248946124e-03, -1.98412698298579493134e-04,
        2.75573137070700676789e-06, -2.50507602534068634195e-08, 1.58969099521155010221e-10)
_COS = (4.16666666666666019037e-02, -1.38888888888741095749e-03, 2.48015872894767294178e-05,
        -2.75573143513906633035e-07, 2.08757232129817482790e-09, -1.13596475577881948265e-11)
_TAN = (3.33333333333334091986e-01, 1.33333333333201242699e-01, 5.39682539762260521377e-02,
        2.18694882948595424599e-02, 8.86323982359930005737e-03, 3.59207910759131235356e-03,
        1.45620945432529025516e-03, 5.88041240820264096874e-04, 2.46463134818469906812e-04,
        7.81794442939557092300e-05, 7.14072491382608190305e-05, -1.85586374855275456654e-05,
        2.59073051863633712884e-05)
_ATAN = (3.33333333333329318027e-01, -1.99999999998764832476e-01, 1.42857142725034663711e-01,
         -1.11111104054623557880e-01, 9.09088713343650656196e-02, -7.69187620504482999495e-02,
         6.66107313738753120669e-02, -5.83357013379057348645e-02, 4.97687799461593236017e-02,
         -3.65315727442169155270e-02, 1.62858201153657823623e-02)
# atan of 0.5, 1, 1.5 and infinity.
_ATAN_OF = ((4.63647609000806093515e-01, 2.26987774529616870924e-17),
            (_EIGHTH, _EIGHTH_REST),
            (9.82793723247329054082e-01, 1.39033110312309984516e-17),
            (_QUARTER, _QUARTER_REST))
_ASIN_ABOVE = (1.66666666666666657415e-01, -3.25565818622400915405e-01,
               2.01212532134862925881e-01, -4.00555345006794114027e-02,
               7.91534994289814532176e-04, 3.47933107596021167570e-05)
_ASIN_BELOW = (1.0, -2.40339491173441421878e+00, 2.02094576023350569471e+00,
               -6.88283971605453293030e-01, 7.70381505559019352791e-02)


def _high(x):
    """The upper half of a number's bits, as a whole number with its sign."""
    return unpack(">i", pack(">d", x)[:4])[0]


def _number(high, low=0):
    return unpack(">d", pack(">iI", high, low))[0]


def _short(x):
    """The number without the lower half of its bits."""
    return _number(_high(x))


def _sum(x, factors):
    """factors[0] + x * (factors[1] + x * ...), from the inside to the outside."""
    total = 0.0
    for factor in reversed(factors):
        total = factor + x * total
    return total


def exp(x):
    if x == 1.0:
        return math.e  # The one value a JavaScript engine has ready; the steps end higher.
    size = _high(abs(x))
    if size < 0x3E300000:
        return 1.0 + x
    times = 0
    if size > 0x3FD62E42:
        times = int(math.copysign(1.0, x) if size < 0x3FF0A2B2
                    else _PER_LOG2 * x + math.copysign(0.5, x))
    high, low = x - times * _LOG2_HIGH, times * _LOG2_LOW
    x = high - low
    t = x * x
    c = x - t * _sum(t, _EXP)
    if times == 0:
        return 1.0 - ((x * c) / (c - 2.0) - x)
    return math.ldexp(1.0 - ((low - (x * c) / (2.0 - c)) - high), times)


def log(x):
    if x <= 0.0:
        raise ValueError("no logarithm")
    times = 0
    if x < float_info.min:
        times, x = -54, x * 2.0 ** 54
    high, low = unpack(">iI", pack(">d", x))
    times += (high >> 20) - 1023
    high &= 0xFFFFF
    halved = (high + 0x95F64) & 0x100000
    times += halved >> 20
    f = _number(high | (halved ^ 0x3FF00000), low) - 1.0
    whole, rest = times * _LOG2_HIGH, times * _LOG2_LOW
    if (high + 2) & 0xFFFFF < 3:
        if f == 0.0:
            return whole + rest
        r = f * f * (0.5 - 0.33333333333333333 * f)
        return whole - ((r - rest) - f)
    s = f / (2.0 + f)
    z = s * s
    w = z * z
    r = z * _sum(w, _LOG[::2]) + w * _sum(w, _LOG[1::2])
    if (high - 0x6147A) | (0x6B851 - high) > 0:
        half = 0.5 * f * f
        return whole - ((half - (s * (half + r) + rest)) - f)
    return whole - ((s * (f - r) - rest) - f)


def log10(x):
    return log(x) / 2.302585092994046


def _quarter_turns(x):
    """How often pi / 2 goes into an angle, and what is left of it, in two parts."""
    size = _high(abs(x))
    if size <= 0x3FE921FB:
        return 0, x, 0.0
    if x < 0.0:
        turns, left, tail = _quarter_turns(-x)
        return -turns, -left, -tail
    if size > 0x413921FB:
        return _many_quarter_turns(x)
    turns = int(x * _PER_QUARTER + 0.5)
    part, rest = _QUARTER_PARTS[0]
    whole, lost = x - turns * part, turns * rest
    left = whole - lost
    if turns >= 32 or size == _high(turns * _QUARTER):
        for (part, rest), most in zip(_QUARTER_PARTS[1:], (16, 49)):
            if (size >> 20) - (_high(abs(left)) >> 20) <= most:
                break
            before, lost = whole, turns * part
            whole = before - lost
            lost = turns * rest - ((before - whole) - lost)
            left = whole - lost
    return turns, left, (whole - left) - lost


def _many_quarter_turns(x):
    """The same for an angle above 800,000, with as many digits of 2 / pi as it takes."""
    size = math.frexp(x)[1] - 24
    whole = int(math.ldexp(x, 48 - size))
    pieces = whole >> 48, whole >> 24 & 0xFFFFFF, whole & 0xFFFFFF
    first = max((size - 3) // 24, 0)
    last = first + 4
    while True:
        product = 0
        for at in range(first, last + 1):
            product <<= 24
            for back, piece in enumerate(pieces[:at + 1]):
                product += piece * (_PER_QUARTER_DIGITS >> 1560 - 24 * (at - back) & 0xFFFFFF)
        places = 24 * (last + 1) - size
        turns, rest = divmod(product, 1 << places)
        above = rest >> places - 1
        if above:
            turns, rest = turns + 1, (1 << places) - rest
        parts = []
        while rest:
            parts.append(math.ldexp(rest & 0xFFFFFF, 24 * len(parts) - places))
            rest >>= 24
        if len(parts) > 4:
            break
        last += 5 - len(parts)
    products = []
    for at in range(len(parts)):
        total = 0.0
        for factor, part in zip(_QUARTER_WORDS, parts[-1 - at:]):
            total += factor * part
        products.append(total)
    left = 0.0
    for part in reversed(products):
        left += part
    tail = products[0] - left
    for part in products[1:]:
        tail += part
    return (turns, -left, -tail) if above else (turns, left, tail)


def _sin(x, tail, turned):
    z = x * x
    v = z * x
    r = _sum(z, _SIN[1:])
    if not turned:
        return x + v * (_SIN[0] + z * r)
    return x - ((z * (0.5 * tail - v * r) - tail) - v * _SIN[0])


def _cos(x, tail):
    size = _high(abs(x))
    z = x * x
    r = z * _sum(z, _COS)
    if size < 0x3FD33333:
        return 1.0 - (0.5 * z - (z * r - x * tail))
    part = 0.28125 if size > 0x3FE90000 else _number(size - 0x200000)
    half = 0.5 * z - part
    return (1.0 - part) - (half - (z * r - x * tail))


def sin(x):
    if x == 0.0:
        return x  # With its sign.
    turns, x, tail = _quarter_turns(x)
    result = _cos(x, tail) if turns & 1 else _sin(x, tail, turns != 0)
    return -result if turns & 2 else result


def cos(x):
    turns, x, tail = _quarter_turns(x)
    result = _sin(x, tail, True) if turns & 1 else _cos(x, tail)
    return -result if (turns + 1) & 2 else result


def tan(x):
    if x == 0.0:
        return x
    turns, x, tail = _quarter_turns(x)
    sign = -1.0 if turns & 1 else 1.0
    below = x < 0.0
    large = _high(abs(x)) >= 0x3FE59428
    if large:
        if below:
            x, tail = -x, -tail
        x, tail = (_EIGHTH - x) + (_EIGHTH_REST - tail), 0.0
    z = x * x
    w = z * z
    r = _sum(w, _TAN[1::2])
    v = z * _sum(w, _TAN[2::2])
    s = z * x
    r = tail + z * (s * (r + v) + tail)
    r += _TAN[0] * s
    w = x + r
    if large:
        result = sign - 2.0 * (x - (w * w / (w + sign) - r))
        return -result if below else result
    if sign > 0.0:
        return w
    # -1 / (x + r), with all its digits.
    z = _short(w)
    v = r - (z - x)
    a = -1.0 / w
    t = _short(a)
    return t + a * ((1.0 + t * z) + t * v)


def _asin_part(t):
    return t * _sum(t, _ASIN_ABOVE) / _sum(t, _ASIN_BELOW)


def asin(x):
    size = _high(abs(x))
    if size < 0x3FE00000:
        return x + x * _asin_part(x * x)
    t = (1.0 - abs(x)) * 0.5
    r = _asin_part(t)
    s = math.sqrt(t)
    if size >= 0x3FEF3333:
        t = _QUARTER - (2.0 * (s + s * r) - _QUARTER_REST)
    else:
        w = _short(s)
        c = (t - w * w) / (s + w)
        t = _EIGHTH - ((2.0 * s * r - (_QUARTER_REST - 2.0 * c)) - (_EIGHTH - 2.0 * w))
    return math.copysign(t, x)


def acos(x):
    if x == 1.0:
        return 0.0
    if _high(abs(x)) < 0x3FE00000:
        return _QUARTER - (x - (_QUARTER_REST - x * _asin_part(x * x)))
    z = (1.0 - abs(x)) * 0.5
    r = _asin_part(z)
    s = math.sqrt(z)
    if x < 0.0:
        return math.pi - 2.0 * (s + (r * s - _QUARTER_REST))
    w = _short(s)
    return 2.0 * (w + (r * s + (z - w * w) / (s + w)))


def atan(x):
    size = _high(abs(x))
    t, of = abs(x), None
    if size >= 0x40038000:
        t, of = -1.0 / t, _ATAN_OF[3]
    elif size >= 0x3FF30000:
        t, of = (t - 1.5) / (1.0 + 1.5 * t), _ATAN_OF[2]
    elif size >= 0x3FE60000:
        t, of = (t - 1.0) / (t + 1.0), _ATAN_OF[1]
    elif size >= 0x3FDC0000:
        t, of = (2.0 * t - 1.0) / (2.0 + t), _ATAN_OF[0]
    z = t * t
    w = z * z
    r = t * (z * _sum(w, _ATAN[::2]) + w * _sum(w, _ATAN[1::2]))
    if of is None:
        return math.copysign(t - r, x)
    return math.copysign(of[0] - ((r - of[1]) - t), x)
