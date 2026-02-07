from uniswap_simulator.math.swap_math import compute_swap_step
from uniswap_simulator.math.tick_math import (
    MAX_SQRT_RATIO,
    MIN_SQRT_RATIO,
    MAX_TICK,
    MIN_TICK,
    get_sqrt_ratio_at_tick,
    get_tick_at_sqrt_ratio,
)


def test_tick_roundtrip():
    for tick in [MIN_TICK, -1000, -1, 0, 1, 10, 1000, MAX_TICK - 1]:
        sqrt = get_sqrt_ratio_at_tick(tick)
        recovered = get_tick_at_sqrt_ratio(sqrt)
        assert abs(recovered - tick) <= 1


def test_swap_math_basic():
    sqrt_price = get_sqrt_ratio_at_tick(0)
    target = get_sqrt_ratio_at_tick(-100)
    sqrt_next, amount_in, amount_out, fee = compute_swap_step(
        sqrt_price_current_x96=sqrt_price,
        sqrt_price_target_x96=target,
        liquidity=1_000_000,
        amount_remaining=10_000,
        fee_pips=3_000,
    )
    assert sqrt_next <= sqrt_price
    assert amount_in > 0
    assert amount_out > 0
    assert fee > 0
