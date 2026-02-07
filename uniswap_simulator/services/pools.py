from dataclasses import dataclass
from decimal import Decimal
from typing import Optional, Tuple

from sqlalchemy import and_, select

from ..constants import FEE_TIER_TO_SPACING
from ..db import session_scope
from ..math import liquidity_amounts
from ..math.sqrt_price_math import get_amount0_delta, get_amount1_delta
from ..math.swap_math import compute_swap_step
from ..math.tick_math import MAX_TICK, MIN_TICK, get_sqrt_ratio_at_tick, get_tick_at_sqrt_ratio
from ..math.utils import Q128, Q96, mul_div, mul_div_rounding_up
from ..models import Pool, Position, Tick, Token, TransactionLog, Wallet
from ..utils import format_token_amount, price_to_sqrt_price_x96, sort_tokens
from .wallets import adjust_balance, get_or_create_balance, get_wallet_by_name


@dataclass
class MintResult:
    liquidity: int
    amount0: int
    amount1: int


def amount0_for_liquidity_at_price(sqrt_price_x96: int, sqrt_lower: int, sqrt_upper: int, liquidity: int) -> int:
    """Amount of token0 represented by liquidity at given price within [lower, upper]."""
    if sqrt_price_x96 <= sqrt_lower:
        return get_amount0_delta(sqrt_lower, sqrt_upper, liquidity, True)
    if sqrt_price_x96 < sqrt_upper:
        return get_amount0_delta(sqrt_price_x96, sqrt_upper, liquidity, True)
    return 0


def amount1_for_liquidity_at_price(sqrt_price_x96: int, sqrt_lower: int, sqrt_upper: int, liquidity: int) -> int:
    """Amount of token1 represented by liquidity at given price within [lower, upper]."""
    if sqrt_price_x96 >= sqrt_upper:
        return get_amount1_delta(sqrt_lower, sqrt_upper, liquidity, True)
    if sqrt_price_x96 > sqrt_lower:
        return get_amount1_delta(sqrt_lower, sqrt_price_x96, liquidity, True)
    return 0


def pool_balances(session, pool: Pool) -> Tuple[int, int]:
    """Compute current pool token balances from all positions (includes fees owed)."""
    sqrt_price_x96 = int(pool.sqrt_price_x96)
    amount0 = 0
    amount1 = 0
    # Cache tick sqrt ratios so we do not recompute repeatedly for the same bounds.
    sqrt_cache = {}

    for pos in session.scalars(select(Position).where(Position.pool_id == pool.id)).all():
        if pos.tick_lower not in sqrt_cache:
            sqrt_cache[pos.tick_lower] = get_sqrt_ratio_at_tick(pos.tick_lower)
        if pos.tick_upper not in sqrt_cache:
            sqrt_cache[pos.tick_upper] = get_sqrt_ratio_at_tick(pos.tick_upper)
        sqrt_lower = sqrt_cache[pos.tick_lower]
        sqrt_upper = sqrt_cache[pos.tick_upper]

        amount0 += amount0_for_liquidity_at_price(sqrt_price_x96, sqrt_lower, sqrt_upper, int(pos.liquidity))
        amount1 += amount1_for_liquidity_at_price(sqrt_price_x96, sqrt_lower, sqrt_upper, int(pos.liquidity))
        amount0 += int(pos.tokens_owed0)
        amount1 += int(pos.tokens_owed1)

    return amount0, amount1


def _get_tick(session, pool: Pool, idx: int, create: bool = False) -> Tick:
    tick = session.scalar(select(Tick).where(Tick.pool_id == pool.id, Tick.index == idx))
    if tick:
        return tick
    if not create:
        raise ValueError(f"Tick {idx} not initialized")
    tick = Tick(
        pool_id=pool.id,
        index=idx,
        liquidity_gross=0,
        liquidity_net=0,
        fee_growth_outside0_x128=0,
        fee_growth_outside1_x128=0,
        initialized=False,
    )
    session.add(tick)
    session.flush()
    return tick


def _update_tick(session, pool: Pool, tick: Tick, liquidity_delta: int, upper: bool):
    liquidity_gross_before = int(tick.liquidity_gross)
    liquidity_gross_after = liquidity_gross_before + liquidity_delta
    if liquidity_gross_after < 0:
        raise ValueError("Liquidity gross underflow")

    if not tick.initialized:
        tick.fee_growth_outside0_x128 = int(pool.fee_growth_global0_x128)
        tick.fee_growth_outside1_x128 = int(pool.fee_growth_global1_x128)
        tick.initialized = True

    tick.liquidity_gross = liquidity_gross_after
    tick.liquidity_net = int(tick.liquidity_net) - liquidity_delta if upper else int(tick.liquidity_net) + liquidity_delta
    session.add(tick)


def _fee_growth_inside(pool: Pool, tick_lower: Tick, tick_upper: Tick) -> Tuple[int, int]:
    tick_current = pool.tick_current

    if tick_current >= tick_lower.index:
        fee_growth_below0 = int(tick_lower.fee_growth_outside0_x128)
        fee_growth_below1 = int(tick_lower.fee_growth_outside1_x128)
    else:
        fee_growth_below0 = int(pool.fee_growth_global0_x128) - int(tick_lower.fee_growth_outside0_x128)
        fee_growth_below1 = int(pool.fee_growth_global1_x128) - int(tick_lower.fee_growth_outside1_x128)

    if tick_current < tick_upper.index:
        fee_growth_above0 = int(tick_upper.fee_growth_outside0_x128)
        fee_growth_above1 = int(tick_upper.fee_growth_outside1_x128)
    else:
        fee_growth_above0 = int(pool.fee_growth_global0_x128) - int(tick_upper.fee_growth_outside0_x128)
        fee_growth_above1 = int(pool.fee_growth_global1_x128) - int(tick_upper.fee_growth_outside1_x128)

    return (
        int(pool.fee_growth_global0_x128) - fee_growth_below0 - fee_growth_above0,
        int(pool.fee_growth_global1_x128) - fee_growth_below1 - fee_growth_above1,
    )


def _update_position_fees(pool: Pool, position: Position, tick_lower: Tick, tick_upper: Tick):
    fee_inside0, fee_inside1 = _fee_growth_inside(pool, tick_lower, tick_upper)

    tokens_owed0 = mul_div(int(position.liquidity), fee_inside0 - int(position.fee_growth_inside0_last_x128), Q128)
    tokens_owed1 = mul_div(int(position.liquidity), fee_inside1 - int(position.fee_growth_inside1_last_x128), Q128)

    position.tokens_owed0 = int(position.tokens_owed0) + tokens_owed0
    position.tokens_owed1 = int(position.tokens_owed1) + tokens_owed1
    position.fee_growth_inside0_last_x128 = fee_inside0
    position.fee_growth_inside1_last_x128 = fee_inside1


def _get_or_create_position(session, pool: Pool, owner: Wallet, tick_lower: int, tick_upper: int) -> Position:
    position = session.scalar(
        select(Position).where(
            Position.pool_id == pool.id,
            Position.owner_id == owner.id,
            Position.tick_lower == tick_lower,
            Position.tick_upper == tick_upper,
        )
    )
    if not position:
        position = Position(
            pool_id=pool.id,
            owner_id=owner.id,
            tick_lower=tick_lower,
            tick_upper=tick_upper,
            liquidity=0,
        )
        session.add(position)
        session.flush()
    return position


def _apply_liquidity_delta(pool: Pool, tick_lower: Tick, tick_upper: Tick, liquidity_delta: int):
    if liquidity_delta == 0:
        return
    if pool.tick_current >= tick_lower.index and pool.tick_current < tick_upper.index:
        pool.liquidity = int(pool.liquidity) + liquidity_delta


def _log(session, pool: Pool, kind: str, data: dict):
    log_entry = TransactionLog(pool_id=pool.id, kind=kind, data=data)
    session.add(log_entry)


def _normalize_tick(tick: int, spacing: int) -> int:
    # Round down to spacing multiple
    if tick % spacing == 0:
        return tick
    return tick - (tick % spacing)


def create_pool(
    wallet_name: str,
    token_a: Token,
    token_b: Token,
    fee: int,
    start_price: Decimal,
    tick_lower: int,
    tick_upper: int,
    amount0: int,
    amount1: int,
    display_token0: Token | None = None,
    display_token1: Token | None = None,
) -> Pool:
    if fee not in FEE_TIER_TO_SPACING:
        raise ValueError("Unsupported fee tier")

    token0, token1 = sort_tokens(token_a, token_b)
    tick_spacing = FEE_TIER_TO_SPACING[fee]

    with session_scope() as session:
        # Prevent duplicate pool for same pair/fee
        existing = session.scalar(
            select(Pool).where(Pool.token0_id == token0.id, Pool.token1_id == token1.id, Pool.fee == fee)
        )
        if existing:
            raise ValueError(f"Pool {token0.symbol}/{token1.symbol} with fee {fee} already exists (id={existing.id})")
        owner = get_wallet_by_name(session, wallet_name)
        sqrt_price_x96 = price_to_sqrt_price_x96(start_price, token0, token1)
        tick_current = get_tick_at_sqrt_ratio(sqrt_price_x96)
        tick_lower = _normalize_tick(tick_lower, tick_spacing)
        tick_upper = _normalize_tick(tick_upper, tick_spacing)

        # Display orientation: default to canonical token0/token1 unless user provided.
        if display_token0 is None or display_token1 is None:
            disp0, disp1 = token0, token1
        else:
            # must be exactly the two tokens, any order
            if {display_token0.id, display_token1.id} != {token0.id, token1.id}:
                raise ValueError("Display tokens must be the same pair")
            disp0, disp1 = display_token0, display_token1

        pool = Pool(
            token0_id=token0.id,
            token1_id=token1.id,
            display_token0_id=disp0.id,
            display_token1_id=disp1.id,
            fee=fee,
            tick_spacing=tick_spacing,
            sqrt_price_x96=sqrt_price_x96,
            tick_current=tick_current,
            liquidity=0,
            fee_growth_global0_x128=0,
            fee_growth_global1_x128=0,
        )
        session.add(pool)
        session.flush()

        mint_result = mint_liquidity(
            session,
            pool,
            owner,
            tick_lower=tick_lower,
            tick_upper=tick_upper,
            amount0=amount0,
            amount1=amount1,
        )
        _log(
            session,
            pool,
            "pool_create",
            {
                "owner": wallet_name,
            "token0": token0.symbol,
            "token1": token1.symbol,
            "display0": disp0.symbol,
            "display1": disp1.symbol,
            "fee": fee,
            "price": str(start_price),
            "tick_lower": tick_lower,
            "tick_upper": tick_upper,
            "amount0": amount0,
                "amount1": amount1,
                "liquidity": mint_result.liquidity,
            },
        )
        session.flush()
        return pool


def mint_liquidity(
    session,
    pool: Pool,
    owner: Wallet,
    tick_lower: int,
    tick_upper: int,
    amount0: int,
    amount1: int,
) -> MintResult:
    if tick_lower >= tick_upper:
        raise ValueError("tickLower must be < tickUpper")
    if tick_lower < MIN_TICK or tick_upper > MAX_TICK:
        raise ValueError("Tick bounds out of range")
    if tick_lower % pool.tick_spacing != 0 or tick_upper % pool.tick_spacing != 0:
        raise ValueError("Ticks must align with spacing")

    token0 = pool.token0
    token1 = pool.token1

    sqrt_price_x96 = int(pool.sqrt_price_x96)
    sqrt_lower = get_sqrt_ratio_at_tick(tick_lower)
    sqrt_upper = get_sqrt_ratio_at_tick(tick_upper)

    liquidity_delta = liquidity_amounts.get_liquidity_for_amounts(
        sqrt_price_x96, sqrt_lower, sqrt_upper, amount0, amount1
    )
    if liquidity_delta <= 0:
        raise ValueError("Provided amounts result in zero liquidity")

    tick_lower_row = _get_tick(session, pool, tick_lower, create=True)
    tick_upper_row = _get_tick(session, pool, tick_upper, create=True)

    _update_tick(session, pool, tick_lower_row, liquidity_delta, upper=False)
    _update_tick(session, pool, tick_upper_row, liquidity_delta, upper=True)

    position = _get_or_create_position(session, pool, owner, tick_lower, tick_upper)
    _update_position_fees(pool, position, tick_lower_row, tick_upper_row)
    position.liquidity = int(position.liquidity) + liquidity_delta

    _apply_liquidity_delta(pool, tick_lower_row, tick_upper_row, liquidity_delta)

    if pool.tick_current < tick_lower:
        amount0_actual = get_amount0_delta(sqrt_lower, sqrt_upper, liquidity_delta, True)
        amount1_actual = 0
    elif pool.tick_current < tick_upper:
        amount0_actual = get_amount0_delta(sqrt_price_x96, sqrt_upper, liquidity_delta, True)
        amount1_actual = get_amount1_delta(sqrt_lower, sqrt_price_x96, liquidity_delta, True)
    else:
        amount0_actual = 0
        amount1_actual = get_amount1_delta(sqrt_lower, sqrt_upper, liquidity_delta, True)

    adjust_balance(session, owner, token0, -amount0_actual)
    adjust_balance(session, owner, token1, -amount1_actual)

    _log(
        session,
        pool,
        "mint",
        {
            "owner": owner.name,
            "tick_lower": tick_lower,
            "tick_upper": tick_upper,
            "liquidity": liquidity_delta,
            "amount0": amount0_actual,
            "amount1": amount1_actual,
        },
    )

    return MintResult(liquidity=liquidity_delta, amount0=amount0_actual, amount1=amount1_actual)


def burn_liquidity(session, pool: Pool, owner: Wallet, tick_lower: int, tick_upper: int, liquidity_amount: int):
    if liquidity_amount <= 0:
        raise ValueError("Burn amount must be > 0")
    position = _get_or_create_position(session, pool, owner, tick_lower, tick_upper)
    if liquidity_amount > position.liquidity:
        raise ValueError("Not enough liquidity in position")

    tick_lower_row = _get_tick(session, pool, tick_lower, create=False)
    tick_upper_row = _get_tick(session, pool, tick_upper, create=False)
    _update_position_fees(pool, position, tick_lower_row, tick_upper_row)

    position.liquidity = int(position.liquidity) - liquidity_amount
    _apply_liquidity_delta(pool, tick_lower_row, tick_upper_row, -liquidity_amount)
    _update_tick(session, pool, tick_lower_row, -liquidity_amount, upper=False)
    _update_tick(session, pool, tick_upper_row, -liquidity_amount, upper=True)

    sqrt_price_x96 = int(pool.sqrt_price_x96)
    sqrt_lower = get_sqrt_ratio_at_tick(tick_lower)
    sqrt_upper = get_sqrt_ratio_at_tick(tick_upper)

    if pool.tick_current < tick_lower:
        amount0 = get_amount0_delta(sqrt_lower, sqrt_upper, liquidity_amount, False)
        amount1 = 0
    elif pool.tick_current < tick_upper:
        amount0 = get_amount0_delta(sqrt_price_x96, sqrt_upper, liquidity_amount, False)
        amount1 = get_amount1_delta(sqrt_lower, sqrt_price_x96, liquidity_amount, False)
    else:
        amount0 = 0
        amount1 = get_amount1_delta(sqrt_lower, sqrt_upper, liquidity_amount, False)

    position.tokens_owed0 = int(position.tokens_owed0) + amount0
    position.tokens_owed1 = int(position.tokens_owed1) + amount1

    _log(
        session,
        pool,
        "burn",
        {"owner": owner.name, "tick_lower": tick_lower, "tick_upper": tick_upper, "liquidity": liquidity_amount},
    )
    return amount0, amount1


def collect_fees(session, pool: Pool, owner: Wallet, tick_lower: int, tick_upper: int):
    position = _get_or_create_position(session, pool, owner, tick_lower, tick_upper)
    tick_lower_row = _get_tick(session, pool, tick_lower, create=False)
    tick_upper_row = _get_tick(session, pool, tick_upper, create=False)
    _update_position_fees(pool, position, tick_lower_row, tick_upper_row)

    amount0 = int(position.tokens_owed0)
    amount1 = int(position.tokens_owed1)
    position.tokens_owed0 = 0
    position.tokens_owed1 = 0

    # Pool side guard: cannot collect more than the pool currently holds.
    pool_bal0, pool_bal1 = pool_balances(session, pool)
    if amount0 > pool_bal0 or amount1 > pool_bal1:
        raise ValueError("Pool does not have enough balance to collect fees")

    adjust_balance(session, owner, pool.token0, amount0)
    adjust_balance(session, owner, pool.token1, amount1)
    # If after collection the position has zero liquidity and owes nothing, remove it (simulating NFT burn)
    if position.liquidity == 0 and position.tokens_owed0 == 0 and position.tokens_owed1 == 0:
        session.delete(position)
    _log(
        session,
        pool,
        "collect",
        {"owner": owner.name, "tick_lower": tick_lower, "tick_upper": tick_upper, "amount0": amount0, "amount1": amount1},
    )
    return amount0, amount1


def _next_initialized_tick(session, pool: Pool, current_tick: int, zero_for_one: bool) -> Tuple[int, bool]:
    if zero_for_one:
        row = session.scalar(
            select(Tick)
            .where(and_(Tick.pool_id == pool.id, Tick.index < current_tick))
            .order_by(Tick.index.desc())
            .limit(1)
        )
        if row:
            return row.index, True
        return MIN_TICK, False
    row = session.scalar(
        select(Tick)
        .where(and_(Tick.pool_id == pool.id, Tick.index > current_tick))
        .order_by(Tick.index.asc())
        .limit(1)
    )
    if row:
        return row.index, True
    return MAX_TICK, False


def swap(
    wallet_name: str,
    pool: Pool,
    zero_for_one: bool,
    amount_specified: int,
    sqrt_price_limit_x96: Optional[int] = None,
) -> Tuple[int, int]:
    if sqrt_price_limit_x96 is None:
        sqrt_price_limit_x96 = MIN_TICK if zero_for_one else MAX_TICK
        sqrt_price_limit_x96 = get_sqrt_ratio_at_tick(sqrt_price_limit_x96)

    with session_scope() as session:
        wallet = get_wallet_by_name(session, wallet_name)
        pool = session.get(Pool, pool.id, with_for_update=True)
        pool_bal0, pool_bal1 = pool_balances(session, pool)
        if sqrt_price_limit_x96 is not None:
            if zero_for_one and sqrt_price_limit_x96 >= pool.sqrt_price_x96:
                raise ValueError("Limit price must be below current price for token0->token1 swap")
            if not zero_for_one and sqrt_price_limit_x96 <= pool.sqrt_price_x96:
                raise ValueError("Limit price must be above current price for token1->token0 swap")
        amount_specified_remaining = amount_specified
        amount_calculated = 0
        sqrt_price_x96 = int(pool.sqrt_price_x96)
        tick_current = pool.tick_current
        liquidity = int(pool.liquidity)

        while amount_specified_remaining != 0 and sqrt_price_x96 != sqrt_price_limit_x96:
            next_tick_index, initialized = _next_initialized_tick(session, pool, tick_current, zero_for_one)
            sqrt_price_next_tick = get_sqrt_ratio_at_tick(next_tick_index)

            target_price = (
                sqrt_price_next_tick if zero_for_one else sqrt_price_next_tick
            )  # both directions use same in this simplified lookup
            if zero_for_one and target_price < sqrt_price_limit_x96:
                target_price = sqrt_price_limit_x96
            elif not zero_for_one and target_price > sqrt_price_limit_x96:
                target_price = sqrt_price_limit_x96

            sqrt_price_x96, amount_in, amount_out, fee_amount = compute_swap_step(
                sqrt_price_x96, target_price, liquidity, amount_specified_remaining, pool.fee
            )

            if amount_specified_remaining > 0:
                amount_specified_remaining -= amount_in
                amount_calculated -= amount_out
            else:
                amount_specified_remaining += amount_out
                amount_calculated += amount_in

            if liquidity > 0:
                if zero_for_one:
                    pool.fee_growth_global0_x128 = int(pool.fee_growth_global0_x128) + mul_div(
                        fee_amount, Q128, liquidity
                    )
                else:
                    pool.fee_growth_global1_x128 = int(pool.fee_growth_global1_x128) + mul_div(
                        fee_amount, Q128, liquidity
                    )

            if sqrt_price_x96 == target_price and initialized:
                crossing_tick = _get_tick(session, pool, next_tick_index)
                if zero_for_one:
                    liquidity = liquidity - int(crossing_tick.liquidity_net)
                else:
                    liquidity = liquidity + int(crossing_tick.liquidity_net)

                crossing_tick.fee_growth_outside0_x128 = int(pool.fee_growth_global0_x128) - int(
                    crossing_tick.fee_growth_outside0_x128
                )
                crossing_tick.fee_growth_outside1_x128 = int(pool.fee_growth_global1_x128) - int(
                    crossing_tick.fee_growth_outside1_x128
                )
                session.add(crossing_tick)
                tick_current = next_tick_index - 1 if zero_for_one else next_tick_index
            else:
                tick_current = get_tick_at_sqrt_ratio(sqrt_price_x96)

        pool.sqrt_price_x96 = sqrt_price_x96
        pool.tick_current = tick_current
        pool.liquidity = liquidity
        session.add(pool)

        if zero_for_one:
            amount0_delta = amount_specified - amount_specified_remaining  # pool receives token0
            amount1_delta = amount_calculated  # negative: pool sends token1
        else:
            amount0_delta = amount_calculated  # negative: pool sends token0
            amount1_delta = amount_specified - amount_specified_remaining  # pool receives token1

        # If we could not consume/provide the full specified amount, fail for strict behavior.
        if amount_specified > 0 and amount_specified_remaining != 0:
            used_raw = amount_specified - amount_specified_remaining
            used_msg = format_token_amount(pool.token0 if zero_for_one else pool.token1, used_raw)
            want_msg = format_token_amount(pool.token0 if zero_for_one else pool.token1, amount_specified)
            raise ValueError(f"Not enough liquidity/price reached: used {used_msg} of requested {want_msg}")
        if amount_specified < 0 and amount_specified_remaining != 0:
            delivered_raw = -amount_calculated
            want_msg = format_token_amount(pool.token1 if zero_for_one else pool.token0, -amount_specified)
            got_msg = format_token_amount(pool.token1 if zero_for_one else pool.token0, delivered_raw)
            raise ValueError(f"Could not deliver requested output: got {got_msg} of desired {want_msg}")

        # Pool side guard: cannot send more tokens than the pool currently holds.
        if zero_for_one:
            amount_out = -amount1_delta if amount1_delta < 0 else 0
            if amount_out > pool_bal1:
                raise ValueError(f"Insufficient pool balance of {pool.token1.symbol} for swap")
        else:
            amount_out = -amount0_delta if amount0_delta < 0 else 0
            if amount_out > pool_bal0:
                raise ValueError(f"Insufficient pool balance of {pool.token0.symbol} for swap")

        adjust_balance(session, wallet, pool.token0, -amount0_delta)
        adjust_balance(session, wallet, pool.token1, -amount1_delta)

        _log(
            session,
            pool,
            "swap",
            {
                "trader": wallet.name,
                "zero_for_one": zero_for_one,
                "amount_specified": amount_specified,
                "amount0_delta": amount0_delta,
                "amount1_delta": amount1_delta,
                "sqrt_price_x96": sqrt_price_x96,
                "tick": tick_current,
                "liquidity": liquidity,
            },
        )
        return amount0_delta, amount1_delta


def load_pool(session, pool_id) -> Pool:
    pool = session.get(Pool, pool_id)
    if not pool:
        raise ValueError("Pool not found")
    return pool


def describe_pool(session, pool: Pool) -> dict:
    ticks = session.scalars(select(Tick).where(Tick.pool_id == pool.id).order_by(Tick.index)).all()
    positions = session.scalars(select(Position).where(Position.pool_id == pool.id)).all()
    sqrt_price = int(pool.sqrt_price_x96)
    disp0 = pool.display_token0
    disp1 = pool.display_token1

    # Find active bounds around current tick for current liquidity split
    lower_tick = MIN_TICK
    upper_tick = MAX_TICK
    for t in ticks:
        if t.index <= pool.tick_current:
            lower_tick = t.index
        elif t.index > pool.tick_current:
            upper_tick = t.index
            break
    sqrt_lower_active = get_sqrt_ratio_at_tick(lower_tick)
    sqrt_upper_active = get_sqrt_ratio_at_tick(upper_tick)
    amt0_active = amount0_for_liquidity_at_price(sqrt_price, sqrt_lower_active, sqrt_upper_active, int(pool.liquidity))
    amt1_active = amount1_for_liquidity_at_price(sqrt_price, sqrt_lower_active, sqrt_upper_active, int(pool.liquidity))

    total_amount0 = 0
    total_amount1 = 0
    position_dicts = []
    for p in positions:
        sqrt_lower = get_sqrt_ratio_at_tick(p.tick_lower)
        sqrt_upper = get_sqrt_ratio_at_tick(p.tick_upper)
        amt0_current = amount0_for_liquidity_at_price(sqrt_price, sqrt_lower, sqrt_upper, int(p.liquidity))
        amt1_current = amount1_for_liquidity_at_price(sqrt_price, sqrt_lower, sqrt_upper, int(p.liquidity))
        total_amount0 += amt0_current
        total_amount1 += amt1_current
        position_dicts.append(
            {
                "owner": p.owner.name,
                "tick_lower": p.tick_lower,
                "tick_upper": p.tick_upper,
                "liquidity": int(p.liquidity),
                "tokens_owed0": int(p.tokens_owed0),
                "tokens_owed1": int(p.tokens_owed1),
                "amount0_current": amt0_current,
                "amount1_current": amt1_current,
            }
        )
    return {
        "token0": pool.token0.symbol,
        "token1": pool.token1.symbol,
        "display0": disp0.symbol,
        "display1": disp1.symbol,
        "fee": pool.fee,
        "tick": pool.tick_current,
        "sqrt_price_x96": int(pool.sqrt_price_x96),
        "liquidity": int(pool.liquidity),
        "amt0_active": amt0_active,
        "amt1_active": amt1_active,
        "amount0_current": total_amount0,
        "amount1_current": total_amount1,
        "ticks": [
            {
                "tick": t.index,
                "liquidity_gross": int(t.liquidity_gross),
                "liquidity_net": int(t.liquidity_net),
                "initialized": t.initialized,
            }
            for t in ticks
        ],
        "positions": position_dicts,
    }
