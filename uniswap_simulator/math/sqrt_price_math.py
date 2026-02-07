from .utils import Q96, mul_div, mul_div_rounding_up


def get_amount0_delta(sqrt_ratio_ax96: int, sqrt_ratio_bx96: int, liquidity: int, round_up: bool) -> int:
    if sqrt_ratio_ax96 > sqrt_ratio_bx96:
        sqrt_ratio_ax96, sqrt_ratio_bx96 = sqrt_ratio_bx96, sqrt_ratio_ax96

    numerator1 = liquidity << 96
    numerator2 = sqrt_ratio_bx96 - sqrt_ratio_ax96
    if round_up:
        return mul_div_rounding_up(
            mul_div_rounding_up(numerator1, numerator2, sqrt_ratio_bx96), 1, sqrt_ratio_ax96
        )
    return mul_div(numerator1, numerator2, sqrt_ratio_bx96) // sqrt_ratio_ax96


def get_amount1_delta(sqrt_ratio_ax96: int, sqrt_ratio_bx96: int, liquidity: int, round_up: bool) -> int:
    if sqrt_ratio_ax96 > sqrt_ratio_bx96:
        sqrt_ratio_ax96, sqrt_ratio_bx96 = sqrt_ratio_bx96, sqrt_ratio_ax96
    numerator = liquidity * (sqrt_ratio_bx96 - sqrt_ratio_ax96)
    if round_up:
        return mul_div_rounding_up(numerator, 1, Q96)
    return mul_div(numerator, 1, Q96)


def get_next_sqrt_price_from_input(
    sqrt_price_x96: int, liquidity: int, amount_in: int, zero_for_one: bool
) -> int:
    if amount_in == 0:
        return sqrt_price_x96

    if zero_for_one:
        numerator1 = liquidity << 96
        product = amount_in * sqrt_price_x96
        denominator = numerator1 + product
        return mul_div_rounding_up(numerator1, sqrt_price_x96, denominator)

    return sqrt_price_x96 + mul_div(amount_in, Q96, liquidity)


def get_next_sqrt_price_from_output(
    sqrt_price_x96: int, liquidity: int, amount_out: int, zero_for_one: bool
) -> int:
    if amount_out == 0:
        return sqrt_price_x96

    if zero_for_one:
        numerator1 = liquidity << 96
        numerator2 = amount_out * sqrt_price_x96
        denominator = numerator1 - numerator2
        return mul_div_rounding_up(numerator1, sqrt_price_x96, denominator)

    return sqrt_price_x96 + mul_div_rounding_up(amount_out, Q96, liquidity)
