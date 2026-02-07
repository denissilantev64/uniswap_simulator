from .sqrt_price_math import get_amount0_delta, get_amount1_delta
from .utils import Q96, mul_div, mul_div_rounding_up


def get_liquidity_for_amount0(sqrt_ratio_ax96: int, sqrt_ratio_bx96: int, amount0: int) -> int:
    if sqrt_ratio_ax96 > sqrt_ratio_bx96:
        sqrt_ratio_ax96, sqrt_ratio_bx96 = sqrt_ratio_bx96, sqrt_ratio_ax96
    intermediate = mul_div(sqrt_ratio_ax96, sqrt_ratio_bx96, Q96)
    return mul_div(amount0, intermediate, sqrt_ratio_bx96 - sqrt_ratio_ax96)


def get_liquidity_for_amount1(sqrt_ratio_ax96: int, sqrt_ratio_bx96: int, amount1: int) -> int:
    if sqrt_ratio_ax96 > sqrt_ratio_bx96:
        sqrt_ratio_ax96, sqrt_ratio_bx96 = sqrt_ratio_bx96, sqrt_ratio_ax96
    return mul_div(amount1, Q96, sqrt_ratio_bx96 - sqrt_ratio_ax96)


def get_liquidity_for_amounts(
    sqrt_price_x96: int, sqrt_ratio_ax96: int, sqrt_ratio_bx96: int, amount0: int, amount1: int
) -> int:
    if sqrt_ratio_ax96 > sqrt_ratio_bx96:
        sqrt_ratio_ax96, sqrt_ratio_bx96 = sqrt_ratio_bx96, sqrt_ratio_ax96

    if sqrt_price_x96 <= sqrt_ratio_ax96:
        return get_liquidity_for_amount0(sqrt_ratio_ax96, sqrt_ratio_bx96, amount0)
    if sqrt_price_x96 < sqrt_ratio_bx96:
        liquidity0 = get_liquidity_for_amount0(sqrt_price_x96, sqrt_ratio_bx96, amount0)
        liquidity1 = get_liquidity_for_amount1(sqrt_ratio_ax96, sqrt_price_x96, amount1)
        return min(liquidity0, liquidity1)
    return get_liquidity_for_amount1(sqrt_ratio_ax96, sqrt_ratio_bx96, amount1)


def amount0_from_liquidity(sqrt_price_x96: int, sqrt_ratio_ax96: int, sqrt_ratio_bx96: int, liquidity: int) -> int:
    return get_amount0_delta(sqrt_ratio_ax96, sqrt_ratio_bx96, liquidity, True)


def amount1_from_liquidity(sqrt_price_x96: int, sqrt_ratio_ax96: int, sqrt_ratio_bx96: int, liquidity: int) -> int:
    return get_amount1_delta(sqrt_ratio_ax96, sqrt_ratio_bx96, liquidity, True)
