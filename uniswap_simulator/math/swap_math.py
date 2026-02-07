from .sqrt_price_math import (
    get_amount0_delta,
    get_amount1_delta,
    get_next_sqrt_price_from_input,
    get_next_sqrt_price_from_output,
)
from .utils import mul_div_rounding_up


def compute_swap_step(
    sqrt_price_current_x96: int,
    sqrt_price_target_x96: int,
    liquidity: int,
    amount_remaining: int,
    fee_pips: int,
) -> tuple[int, int, int, int]:
    """
    Mirrors Uniswap v3 SwapMath.computeSwapStep.
    Returns (sqrt_price_next_x96, amount_in, amount_out, fee_amount).
    """
    zero_for_one = sqrt_price_current_x96 >= sqrt_price_target_x96
    exact_input = amount_remaining >= 0

    if exact_input:
        amount_remaining_less_fee = (amount_remaining * (1_000_000 - fee_pips)) // 1_000_000
        if zero_for_one:
            amount_in_max = get_amount0_delta(sqrt_price_target_x96, sqrt_price_current_x96, liquidity, True)
        else:
            amount_in_max = get_amount1_delta(sqrt_price_current_x96, sqrt_price_target_x96, liquidity, True)

        if amount_remaining_less_fee >= amount_in_max:
            sqrt_price_next_x96 = sqrt_price_target_x96
        else:
            sqrt_price_next_x96 = get_next_sqrt_price_from_input(
                sqrt_price_current_x96, liquidity, amount_remaining_less_fee, zero_for_one
            )
    else:
        amount_remaining_abs = -amount_remaining
        if zero_for_one:
            amount_out_max = get_amount1_delta(sqrt_price_target_x96, sqrt_price_current_x96, liquidity, False)
        else:
            amount_out_max = get_amount0_delta(sqrt_price_current_x96, sqrt_price_target_x96, liquidity, False)

        if amount_remaining_abs >= amount_out_max:
            sqrt_price_next_x96 = sqrt_price_target_x96
        else:
            sqrt_price_next_x96 = get_next_sqrt_price_from_output(
                sqrt_price_current_x96, liquidity, amount_remaining_abs, zero_for_one
            )

    max_target_reached = sqrt_price_target_x96 == sqrt_price_next_x96

    if zero_for_one:
        if max_target_reached:
            amount_in = get_amount0_delta(sqrt_price_target_x96, sqrt_price_current_x96, liquidity, True)
        else:
            amount_in = get_amount0_delta(sqrt_price_next_x96, sqrt_price_current_x96, liquidity, True)
        amount_out = get_amount1_delta(sqrt_price_next_x96, sqrt_price_current_x96, liquidity, False)
    else:
        if max_target_reached:
            amount_in = get_amount1_delta(sqrt_price_current_x96, sqrt_price_target_x96, liquidity, True)
        else:
            amount_in = get_amount1_delta(sqrt_price_current_x96, sqrt_price_next_x96, liquidity, True)
        amount_out = get_amount0_delta(sqrt_price_current_x96, sqrt_price_next_x96, liquidity, False)

    if exact_input:
        fee_amount = mul_div_rounding_up(amount_in, fee_pips, 1_000_000 - fee_pips)
        amount_in += fee_amount
    else:
        fee_amount = mul_div_rounding_up(amount_out, fee_pips, 1_000_000 - fee_pips)
        amount_out += fee_amount

    return sqrt_price_next_x96, amount_in, amount_out, fee_amount
