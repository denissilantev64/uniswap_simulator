import math
from decimal import Decimal

import questionary
from questionary import Choice
from rich import box
from rich.console import Console
from rich.table import Table
from sqlalchemy import select

from .constants import FEE_TIER_TO_SPACING
from .db import session_scope, engine
from .models import Pool, Position, Token, TransactionLog, Wallet, WalletBalance
from .db import Base
from .services import pools as pool_service
from .services import tokens as token_service
from .services import wallets as wallet_service
from .utils import (
    format_token_amount,
    parse_token_amount,
    price_to_sqrt_price_x96,
    sort_tokens,
    sqrt_price_x96_to_price,
    tick_from_price,
)
from .math.tick_math import get_sqrt_ratio_at_tick, get_tick_at_sqrt_ratio
from .math import liquidity_amounts
from .math.sqrt_price_math import get_amount0_delta, get_amount1_delta


console = Console()

FEE_DISPLAY = {
    100: "0.01%",
    500: "0.05%",
    3000: "0.3%",
    10_000: "1%",
}


def _format_fee(fee: int) -> str:
    label = FEE_DISPLAY.get(fee)
    return f"{label} ({fee})" if label else str(fee)


def _tick_from_price(price: Decimal, token0: Token, token1: Token, spacing: int, direction: str) -> int:
    raw_tick = tick_from_price(price, token0, token1)
    ratio = raw_tick / spacing
    if direction == "up":
        return int(math.ceil(ratio) * spacing)
    return int(math.floor(ratio) * spacing)


def _price_from_tick(tick: int, token0: Token, token1: Token, display0: Token | None = None, display1: Token | None = None) -> Decimal:
    sqrt_ratio = get_sqrt_ratio_at_tick(tick)
    price = sqrt_price_x96_to_price(sqrt_ratio, token0, token1)  # token1 per token0
    if display0 and display1 and display0.id != token0.id:
        if price == 0:
            return Decimal("Infinity")
        return Decimal(1) / price
    return price


def _format_price(price: Decimal) -> str:
    if price == 0:
        return "0"
    # show 8 significant digits, switch to exp for very small/large
    return f"{price:.8g}"


def _format_liquidity(liq: int) -> str:
    if liq == 0:
        return "0"
    return f"{liq:,}"


def _format_amount(token: Token, amount: int) -> str:
    return format_token_amount(token, amount)


def _format_token_amount_from_liq(pool: Pool, tick_lower: int, tick_upper: int, liquidity: int, token0: bool) -> str:
    # Rough estimation based on current price position
    sqrt_lower = get_sqrt_ratio_at_tick(tick_lower)
    sqrt_upper = get_sqrt_ratio_at_tick(tick_upper)
    sqrt_price = int(pool.sqrt_price_x96)
    if token0:
        # amount0 delta across relevant range
        amt = pool_service.amount0_for_liquidity_at_price(sqrt_price, sqrt_lower, sqrt_upper, liquidity)
        return _format_amount(pool.token0, amt)
    amt = pool_service.amount1_for_liquidity_at_price(sqrt_price, sqrt_lower, sqrt_upper, liquidity)
    return _format_amount(pool.token1, amt)


def _pick_wallet(session, prompt: str = "Choose wallet"):
    wallets = session.scalars(select(Wallet).order_by(Wallet.name)).all()
    if not wallets:
        console.print("[red]No wallets found[/red]")
        return None
    choice = questionary.select(
        prompt, choices=[Choice(f"{w.name}", value=w) for w in wallets] + [Choice("Back", value=None)]
    ).ask()
    return choice


def _pick_token(session, prompt: str = "Choose token", exclude_ids=None):
    exclude_ids = set(exclude_ids or [])
    tokens = session.scalars(select(Token).order_by(Token.symbol)).all()
    tokens = [t for t in tokens if t.id not in exclude_ids]
    if not tokens:
        console.print("[red]No tokens found[/red]")
        return None
    choice = questionary.select(
        prompt, choices=[Choice(f"{t.symbol} ({t.name})", value=t) for t in tokens] + [Choice("Back", value=None)]
    ).ask()
    return choice


def _to_canonical_price(price: Decimal, display0: Token, display1: Token, token0: Token, token1: Token) -> Decimal:
    # Incoming price is display1 per display0. We need token1 per token0.
    if display0.id == token0.id and display1.id == token1.id:
        return price
    if price == 0:
        return Decimal("Infinity")
    return Decimal(1) / price


def _parse_amount_with_symbol(raw: str, token0: Token, token1: Token):
    """Parse input like '100 USDC' or '1e6 51p' returning (token, amount_raw)."""
    if not raw:
        return None, None
    parts = raw.strip().split()
    if len(parts) < 2:
        return None, None
    symbol = parts[-1].upper()
    amount_str = " ".join(parts[:-1])
    if symbol == token0.symbol.upper():
        token = token0
    elif symbol == token1.symbol.upper():
        token = token1
    else:
        return None, None
    amount_raw = parse_token_amount(token, amount_str)
    return token, amount_raw


def _pick_pool(session, prompt: str = "Choose pool"):
    pools = session.scalars(select(Pool)).all()
    if not pools:
        console.print("[red]No pools found[/red]")
        return None
    choices = [
        Choice(f"{p.id} :: {p.display_token0.symbol}/{p.display_token1.symbol} fee {_format_fee(p.fee)}", value=p)
        for p in pools
    ] + [Choice("Back", value=None)]
    return questionary.select(prompt, choices=choices).ask()


def _ask_int(prompt: str) -> int:
    value = questionary.text(prompt).ask()
    if value is None:
        return None
    return int(value)


def _ask_decimal(prompt: str) -> Decimal:
    value = questionary.text(prompt).ask()
    if value is None:
        return None
    return Decimal(value)


def _pick_position(session, pool: Pool, wallet: Wallet):
    positions = session.scalars(
        select(Position).where(Position.pool_id == pool.id, Position.owner_id == wallet.id)
    ).all()
    if not positions:
        console.print("[red]No positions found for this wallet in pool[/red]")
        return None
    choices = []
    for pos in positions:
        choices.append(
            Choice(
                f"[{pos.tick_lower}, {pos.tick_upper}] liq={int(pos.liquidity)}",
                value=pos,
            )
        )
    choices.append(Choice("Back", value=None))
    return questionary.select("Choose position", choices=choices).ask()


def tokens_menu():
    while True:
        action = questionary.select(
            "Tokens",
            choices=[
                Choice("Add token", "add"),
                Choice("List tokens", "list"),
                Choice("Back", "back"),
            ],
        ).ask()
        if action == "add":
            symbol = questionary.text("Symbol (e.g. USDC)").ask()
            name = questionary.text("Name").ask()
            decimals = _ask_int("Decimals")
            display_decimals = _ask_int("Display decimals (for UI)")
            try:
                token = token_service.create_token(symbol, name, decimals, display_decimals)
                console.print(
                    f"[green]Created token {token.symbol} ({token.name}) address={token.address} display_decimals={token.display_decimals}[/green]"
                )
            except Exception as exc:
                console.print(f"[red]{exc}[/red]")
        elif action == "list":
            with session_scope() as session:
                tokens = session.scalars(select(Token).order_by(Token.symbol)).all()
                table = Table(title="Tokens", box=box.MINIMAL_DOUBLE_HEAD)
                table.add_column("Symbol")
                table.add_column("Name")
                table.add_column("Decimals")
                table.add_column("Display")
                table.add_column("Address")
                for t in tokens:
                    table.add_row(t.symbol, t.name, str(t.decimals), str(getattr(t, "display_decimals", "")), t.address)
                console.print(table)
        else:
            return


def wallets_menu():
    while True:
        action = questionary.select(
            "Wallets",
            choices=[
                Choice("Create wallet", "create"),
                Choice("Airdrop token to wallet", "airdrop"),
                Choice("Show balances", "balances"),
                Choice("Back", "back"),
            ],
        ).ask()
        if action == "create":
            name = questionary.text("Wallet name").ask()
            if not name:
                continue
            try:
                wallet_service.create_wallet(name)
                console.print(f"[green]Wallet {name} created[/green]")
            except Exception as exc:
                console.print(f"[red]{exc}[/red]")
        elif action == "airdrop":
            with session_scope() as session:
                wallet = _pick_wallet(session, "Select wallet to credit")
                if not wallet:
                    continue
                token = _pick_token(session, "Select token")
                if not token:
                    continue
                amount_str = questionary.text("Amount (human units)").ask()
                try:
                    amount_raw = parse_token_amount(token, amount_str)
                    wallet_service.adjust_balance(session, wallet, token, amount_raw)
                    console.print(f"Credited {format_token_amount(token, amount_raw)} to {wallet.name}")
                except Exception as exc:
                    console.print(f"[red]{exc}[/red]")
        elif action == "balances":
            with session_scope() as session:
                wallet = _pick_wallet(session)
                if not wallet:
                    continue
                balances = session.scalars(select(WalletBalance).where(WalletBalance.wallet_id == wallet.id)).all()
                table = Table(title=f"Balances for {wallet.name}", box=box.MINIMAL_DOUBLE_HEAD)
                table.add_column("Token")
                table.add_column("Balance")
                for bal in balances:
                    table.add_row(bal.token.symbol, format_token_amount(bal.token, int(bal.amount)))
                console.print(table)
        else:
            return


def _display_pool_info(pool: Pool):
    with session_scope() as session:
        pool = session.get(Pool, pool.id)
        data = pool_service.describe_pool(session, pool)
        table = Table(title=f"Pool {pool.id}", box=box.MINIMAL_DOUBLE_HEAD)
        table.add_column("Key")
        table.add_column("Value")
        table.add_row("Pair", f"{data['display0']}/{data['display1']}")
        table.add_row("Fee", _format_fee(data["fee"]))
        table.add_row("Tick", str(data["tick"]))
        table.add_row(
            "Position amounts (current price)",
            f"{format_token_amount(pool.token0, data['amount0_current'])} | {format_token_amount(pool.token1, data['amount1_current'])}",
        )
        price = sqrt_price_x96_to_price(data["sqrt_price_x96"], pool.token0, pool.token1)
        if pool.display_token0.id != pool.token0.id:
            price = Decimal(1) / price if price != 0 else Decimal("Infinity")
        table.add_row(f"Price ({pool.display_token1.symbol}/{pool.display_token0.symbol})", _format_price(price))
        console.print(table)

        tick_table = Table(title="Initialized ticks", box=box.MINIMAL_DOUBLE_HEAD)
        tick_table.add_column("Range")
        tick_table.add_column(f"Price ({pool.display_token1.symbol}/{pool.display_token0.symbol}) range")
        tick_table.add_column(f"Amount {pool.display_token0.symbol}")
        tick_table.add_column(f"Amount {pool.display_token1.symbol}")
        ticks_sorted = data["ticks"]
        if ticks_sorted:
            sqrt_price = int(pool.sqrt_price_x96)
            # Liquidity per band using cumulative liquidity_net
            run_liq = 0
            for i in range(len(ticks_sorted) - 1):
                run_liq += ticks_sorted[i]["liquidity_net"]
                lower = ticks_sorted[i]["tick"]
                upper = ticks_sorted[i + 1]["tick"]
                sqrt_lower = get_sqrt_ratio_at_tick(lower)
                sqrt_upper = get_sqrt_ratio_at_tick(upper)
                if run_liq == 0:
                    amt0 = amt1 = 0
                elif sqrt_price <= sqrt_lower:
                    amt0 = get_amount0_delta(sqrt_lower, sqrt_upper, run_liq, True)
                    amt1 = 0
                elif sqrt_price >= sqrt_upper:
                    amt0 = 0
                    amt1 = get_amount1_delta(sqrt_lower, sqrt_upper, run_liq, True)
                else:
                    amt0 = get_amount0_delta(sqrt_price, sqrt_upper, run_liq, True)
                    amt1 = get_amount1_delta(sqrt_lower, sqrt_price, run_liq, True)
                disp_amt0, disp_amt1 = (amt0, amt1)
                if pool.display_token0.id != pool.token0.id:
                    disp_amt0, disp_amt1 = amt1, amt0
                price_lower = _format_price(_price_from_tick(lower, pool.token0, pool.token1, pool.display_token0, pool.display_token1))
                price_upper = _format_price(_price_from_tick(upper, pool.token0, pool.token1, pool.display_token0, pool.display_token1))
                tick_table.add_row(
                    f"{lower}..{upper}",
                    f"{price_lower} .. {price_upper}",
                    format_token_amount(pool.display_token0, disp_amt0),
                    format_token_amount(pool.display_token1, disp_amt1),
                )
        console.print(tick_table)

        pos_table = Table(title="Positions", box=box.MINIMAL_DOUBLE_HEAD)
        pos_table.add_column("Owner")
        pos_table.add_column("Lower")
        pos_table.add_column("Upper")
        pos_table.add_column(f"Price ({pool.display_token1.symbol}/{pool.display_token0.symbol}) range")
        pos_table.add_column(f"Amount {pool.display_token0.symbol}")
        pos_table.add_column(f"Amount {pool.display_token1.symbol}")
        for p in data["positions"]:
            price_lower = _format_price(_price_from_tick(p["tick_lower"], pool.token0, pool.token1, pool.display_token0, pool.display_token1))
            price_upper = _format_price(_price_from_tick(p["tick_upper"], pool.token0, pool.token1, pool.display_token0, pool.display_token1))
            amt0 = p.get("amount0_current", 0)
            amt1 = p.get("amount1_current", 0)
            disp_amt0, disp_amt1 = (amt0, amt1) if pool.display_token0.id == pool.token0.id else (amt1, amt0)
            amount0 = format_token_amount(pool.display_token0, disp_amt0)
            amount1 = format_token_amount(pool.display_token1, disp_amt1)
            pos_table.add_row(
                p["owner"],
                str(p["tick_lower"]),
                str(p["tick_upper"]),
                f"{price_lower} .. {price_upper}",
                amount0,
                amount1,
            )
        console.print(pos_table)


def pools_menu():
    while True:
        action = questionary.select(
            "Pools",
            choices=[
                Choice("Create pool", "create"),
                Choice("List pools", "list"),
                Choice("Pool info", "info"),
                Choice("Add liquidity", "add_liq"),
                Choice("Burn liquidity", "burn_liq"),
                Choice("Swap", "swap"),
                Choice("Back", "back"),
            ],
        ).ask()

        if action == "create":
            with session_scope() as session:
                wallet = _pick_wallet(session, "Wallet providing initial liquidity")
                if not wallet:
                    continue
                token_a = _pick_token(session, "Token A")
                token_b = _pick_token(session, "Token B", exclude_ids=[token_a.id] if token_a else None)
                if not token_a or not token_b:
                    continue
                fee_choices = [Choice(_format_fee(f), value=f) for f in FEE_TIER_TO_SPACING]
                fee = questionary.select("Fee tier", choices=fee_choices).ask()
                if fee is None:
                    continue
            try:
                token0, token1 = sort_tokens(token_a, token_b)
                display_choice = questionary.select(
                    "Display pair order",
                    choices=[
                        Choice(f"{token0.symbol}/{token1.symbol}", (token0, token1)),
                        Choice(f"{token1.symbol}/{token0.symbol}", (token1, token0)),
                    ],
                ).ask()
                if not display_choice:
                    continue
                disp0, disp1 = display_choice
                start_price_disp = _ask_decimal(f"Start price ({disp1.symbol} per {disp0.symbol})")
                price_lower_disp = _ask_decimal(f"Lower price ({disp1.symbol} per {disp0.symbol})")
                price_upper_disp = _ask_decimal(f"Upper price ({disp1.symbol} per {disp0.symbol})")
                if None in (start_price_disp, price_lower_disp, price_upper_disp):
                    continue
                if price_lower_disp >= price_upper_disp:
                    console.print("[red]Lower price must be strictly less than upper price[/red]")
                    continue
                # convert display price to canonical token1 per token0
                start_price = _to_canonical_price(start_price_disp, disp0, disp1, token0, token1)
                price_lower = _to_canonical_price(price_lower_disp, disp0, disp1, token0, token1)
                price_upper = _to_canonical_price(price_upper_disp, disp0, disp1, token0, token1)
                if None in (start_price, price_lower, price_upper):
                    continue
                # If display order is inverted relative to canonical, canonical bounds will be reversed; normalize
                if price_lower >= price_upper:
                    price_lower, price_upper = price_upper, price_lower
                tick_lower = _tick_from_price(price_lower, token0, token1, FEE_TIER_TO_SPACING[int(fee)], "down")
                tick_upper = _tick_from_price(price_upper, token0, token1, FEE_TIER_TO_SPACING[int(fee)], "up")
                console.print(
                    f"Using ticks [{tick_lower}, {tick_upper}] derived from prices [{_format_price(price_lower_disp)}, {_format_price(price_upper_disp)}]"
                )
                # Warn if start price not inside provided range (will lead to zero active liquidity).
                tick_current = get_tick_at_sqrt_ratio(price_to_sqrt_price_x96(start_price, token0, token1))
                if tick_current < tick_lower or tick_current >= tick_upper:
                    warn = questionary.confirm(
                        "Start price is outside the provided range (active liquidity will be zero). Continue?",
                        default=False,
                    ).ask()
                    if not warn:
                        continue
                contrib = questionary.text(
                    f"Contribution (amount and symbol, e.g. '100 {disp0.symbol}' or '50 {disp1.symbol}')"
                ).ask()
                provided_token, provided_amount = _parse_amount_with_symbol(contrib, token0, token1)
                if not provided_token:
                    console.print("[red]Could not parse amount/token. Use format like '100 USDC'[/red]")
                    continue

                sqrt_price = price_to_sqrt_price_x96(start_price, token0, token1)
                sqrt_lower = get_sqrt_ratio_at_tick(tick_lower)
                sqrt_upper = get_sqrt_ratio_at_tick(tick_upper)

                # Derive counterpart amount based on which token user entered
                if provided_token.id == token0.id:
                    amount0_raw = provided_amount
                    if sqrt_price <= sqrt_lower:
                        amount1_raw = 0
                    elif sqrt_price >= sqrt_upper:
                        console.print("[red]Price is above upper bound: token0 alone cannot provide liquidity. Provide token1 amount.[/red]")
                        continue
                    else:
                        liq_from_amount0 = liquidity_amounts.get_liquidity_for_amount0(
                            sqrt_price, sqrt_upper, amount0_raw
                        )
                        amount1_raw = get_amount1_delta(sqrt_lower, sqrt_price, liq_from_amount0, True)
                else:
                    amount1_raw = provided_amount
                    if sqrt_price >= sqrt_upper:
                        amount0_raw = 0
                    elif sqrt_price <= sqrt_lower:
                        console.print("[red]Price is below lower bound: token1 alone cannot provide liquidity. Provide token0 amount.[/red]")
                        continue
                    else:
                        liq_from_amount1 = liquidity_amounts.get_liquidity_for_amount1(
                            sqrt_lower, sqrt_price, amount1_raw
                        )
                        amount0_raw = get_amount0_delta(sqrt_price, sqrt_upper, liq_from_amount1, True)

                # Preview actual liquidity and consumed amounts at start price
                liq_preview = liquidity_amounts.get_liquidity_for_amounts(
                    sqrt_price, sqrt_lower, sqrt_upper, amount0_raw, amount1_raw
                )
                if liq_preview <= 0:
                    console.print("[red]Provided amounts result in zero liquidity[/red]")
                    continue
                if tick_lower >= tick_upper:
                    console.print("[red]tickLower must be < tickUpper[/red]")
                    continue
                if sqrt_price < sqrt_lower:
                    amt0_use = get_amount0_delta(sqrt_lower, sqrt_upper, liq_preview, True)
                    amt1_use = 0
                elif sqrt_price < sqrt_upper:
                    amt0_use = get_amount0_delta(sqrt_price, sqrt_upper, liq_preview, True)
                    amt1_use = get_amount1_delta(sqrt_lower, sqrt_price, liq_preview, True)
                else:
                    amt0_use = 0
                    amt1_use = get_amount1_delta(sqrt_lower, sqrt_upper, liq_preview, True)
                console.print(
                    f"Will create pool with liquidity {_format_liquidity(liq_preview)} "
                    f"using {format_token_amount(token0, amt0_use)} and {format_token_amount(token1, amt1_use)}"
                )
                if not questionary.confirm("Proceed?").ask():
                    continue
                pool = pool_service.create_pool(
                    wallet_name=wallet.name,
                    token_a=token_a,
                    token_b=token_b,
                    fee=int(fee),
                    start_price=start_price,
                    tick_lower=tick_lower,
                    tick_upper=tick_upper,
                    amount0=amount0_raw,
                    amount1=amount1_raw,
                    display_token0=disp0,
                    display_token1=disp1,
                )
                console.print(f"[green]Created pool {pool.id}[/green]")
            except Exception as exc:
                console.print(f"[red]{exc}[/red]")
        elif action == "list":
            with session_scope() as session:
                pools = session.scalars(select(Pool)).all()
                table = Table(title="Pools", box=box.MINIMAL_DOUBLE_HEAD)
                table.add_column("ID")
                table.add_column("Pair")
                table.add_column("Fee")
                table.add_column("Tick")
                table.add_column("Liquidity")
                for p in pools:
                    table.add_row(
                        str(p.id),
                        f"{p.token0.symbol}/{p.token1.symbol}",
                        _format_fee(p.fee),
                        str(p.tick_current),
                        str(p.liquidity),
                    )
                console.print(table)
        elif action == "info":
            with session_scope() as session:
                pool = _pick_pool(session)
            if pool:
                _display_pool_info(pool)
        elif action == "add_liq":
            with session_scope() as session:
                pool = _pick_pool(session)
                if not pool:
                    continue
                wallet = _pick_wallet(session)
                if not wallet:
                    continue
                disp0 = pool.display_token0
                disp1 = pool.display_token1
                price_lower_disp = _ask_decimal(f"Lower price ({disp1.symbol} per {disp0.symbol})")
                price_upper_disp = _ask_decimal(f"Upper price ({disp1.symbol} per {disp0.symbol})")
                if None in (price_lower_disp, price_upper_disp):
                    continue
                if price_lower_disp >= price_upper_disp:
                    console.print("[red]Lower price must be strictly less than upper price[/red]")
                    continue
                price_lower = _to_canonical_price(price_lower_disp, disp0, disp1, pool.token0, pool.token1)
                price_upper = _to_canonical_price(price_upper_disp, disp0, disp1, pool.token0, pool.token1)
                if None in (price_lower, price_upper):
                    continue
                if price_lower >= price_upper:
                    price_lower, price_upper = price_upper, price_lower
                tick_lower = _tick_from_price(price_lower, pool.token0, pool.token1, pool.tick_spacing, "down")
                tick_upper = _tick_from_price(price_upper, pool.token0, pool.token1, pool.tick_spacing, "up")
                console.print(
                    f"Using ticks [{tick_lower}, {tick_upper}] derived from prices [{_format_price(price_lower_disp)}, {_format_price(price_upper_disp)}]"
                )
                contrib = questionary.text(
                    f"Contribution (amount and symbol, e.g. '100 {disp0.symbol}' or '50 {disp1.symbol}')"
                ).ask()
                provided_token, provided_amount = _parse_amount_with_symbol(contrib, pool.token0, pool.token1)
                if not provided_token:
                    console.print("[red]Could not parse amount/token. Use format like '100 USDC'[/red]")
                    continue

                sqrt_price = int(pool.sqrt_price_x96)
                sqrt_lower = get_sqrt_ratio_at_tick(tick_lower)
                sqrt_upper = get_sqrt_ratio_at_tick(tick_upper)

                if provided_token.id == pool.token0.id:
                    amount0_raw = provided_amount
                    if sqrt_price <= sqrt_lower:
                        amount1_raw = 0
                    elif sqrt_price >= sqrt_upper:
                        console.print("[red]Price is above upper bound: token0 alone cannot provide liquidity. Provide token1 amount.[/red]")
                        continue
                    else:
                        liq_from_amount0 = pool_service.liquidity_amounts.get_liquidity_for_amount0(
                            sqrt_price, sqrt_upper, amount0_raw
                        )
                        amount1_raw = get_amount1_delta(sqrt_lower, sqrt_price, liq_from_amount0, True)
                else:
                    amount1_raw = provided_amount
                    if sqrt_price >= sqrt_upper:
                        amount0_raw = 0
                    elif sqrt_price <= sqrt_lower:
                        console.print("[red]Price is below lower bound: token1 alone cannot provide liquidity. Provide token0 amount.[/red]")
                        continue
                    else:
                        liq_from_amount1 = pool_service.liquidity_amounts.get_liquidity_for_amount1(
                            sqrt_lower, sqrt_price, amount1_raw
                        )
                        amount0_raw = get_amount0_delta(sqrt_price, sqrt_upper, liq_from_amount1, True)

                # Preview liquidity before commit
                try:
                    liq_preview = pool_service.liquidity_amounts.get_liquidity_for_amounts(
                        sqrt_price, sqrt_lower, sqrt_upper, amount0_raw, amount1_raw
                    )
                    console.print(
                        f"Will mint liquidity: {_format_liquidity(liq_preview)} "
                        f"using {format_token_amount(pool.token0, amount0_raw)} and {format_token_amount(pool.token1, amount1_raw)}"
                    )
                    confirm = questionary.confirm("Proceed?").ask()
                    if not confirm:
                        continue
                except Exception as exc:
                    console.print(f"[red]{exc}[/red]")
                    continue
                try:
                    result = pool_service.mint_liquidity(
                        session, pool, wallet, tick_lower, tick_upper, amount0_raw, amount1_raw
                    )
                    console.print(
                        f"Added liquidity {result.liquidity}. "
                        f"Used {format_token_amount(pool.token0, result.amount0)} and {format_token_amount(pool.token1, result.amount1)}"
                    )
                except Exception as exc:
                    console.print(f"[red]{exc}[/red]")
        elif action == "burn_liq":
            with session_scope() as session:
                pool = _pick_pool(session)
                if not pool:
                    continue
                wallet = _pick_wallet(session)
                if not wallet:
                    continue
                position = _pick_position(session, pool, wallet)
                if not position:
                    continue
                tick_lower = position.tick_lower
                tick_upper = position.tick_upper
                liquidity_default = str(int(position.liquidity))
                liquidity_str = questionary.text("Liquidity to burn", default=liquidity_default).ask()
                if liquidity_str is None:
                    continue
                liquidity = int(liquidity_str)
                try:
                    amount0, amount1 = pool_service.burn_liquidity(
                        session, pool, wallet, tick_lower, tick_upper, liquidity
                    )
                    console.print(
                        f"Burned liquidity {liquidity}. Position now owes "
                        f"{format_token_amount(pool.token0, amount0)} and {format_token_amount(pool.token1, amount1)}"
                    )
                except Exception as exc:
                    console.print(f"[red]{exc}[/red]")
        elif action == "swap":
            with session_scope() as session:
                pool = _pick_pool(session)
                if not pool:
                    continue
                wallet = _pick_wallet(session)
                if not wallet:
                    continue
                direction = questionary.select(
                    "Swap direction (pay -> receive)",
                    choices=[
                        Choice(f"{pool.token0.symbol} -> {pool.token1.symbol}", "token0_to_token1"),
                        Choice(f"{pool.token1.symbol} -> {pool.token0.symbol}", "token1_to_token0"),
                    ],
                ).ask()
                if not direction:
                    continue
                exact_mode = questionary.select(
                    "Amount mode",
                    choices=[Choice("Exact input", "exact_in"), Choice("Exact output", "exact_out")],
                ).ask()
                if not exact_mode:
                    continue
                pay_token = pool.token0 if direction == "token0_to_token1" else pool.token1
                recv_token = pool.token1 if direction == "token0_to_token1" else pool.token0
                amount_label = "Amount to pay" if exact_mode == "exact_in" else "Amount to receive"
                amount_str = questionary.text(f"{amount_label} ({pay_token.symbol if exact_mode == 'exact_in' else recv_token.symbol})").ask()
                if amount_str is None:
                    continue
                limit_price_str = questionary.text("Optional limit price (token1 per token0, blank to skip)").ask()
            zero_for_one = direction == "token0_to_token1"
            try:
                if exact_mode == "exact_in":
                    amount_raw = parse_token_amount(pay_token, amount_str)
                    requested_pay_raw = amount_raw
                else:
                    amount_raw = -parse_token_amount(recv_token, amount_str)
                    requested_pay_raw = None
                sqrt_price_limit_x96 = None
                if limit_price_str:
                    price_dec = Decimal(limit_price_str)
                    sqrt_price_limit_x96 = price_to_sqrt_price_x96(price_dec, pool.token0, pool.token1)

                amount0_delta, amount1_delta = pool_service.swap(
                    wallet.name,
                    pool,
                    zero_for_one=zero_for_one,
                    amount_specified=amount_raw,
                    sqrt_price_limit_x96=sqrt_price_limit_x96,
                )
                pay_used_raw = amount0_delta if zero_for_one else amount1_delta
                recv_raw = -amount1_delta if zero_for_one else -amount0_delta
                pay_used = format_token_amount(pay_token, pay_used_raw)
                recv_amt = format_token_amount(recv_token, recv_raw)
                msg = f"Swap done. Paid {pay_used}, received {recv_amt}."
                if requested_pay_raw is not None and pay_used_raw < requested_pay_raw:
                    msg += (
                        f" [yellow]Note:[/yellow] used only "
                        f"{format_token_amount(pay_token, pay_used_raw)} of "
                        f"requested {format_token_amount(pay_token, requested_pay_raw)} "
                        f"(liquidity/price limit hit)."
                    )
                console.print(msg)
            except Exception as exc:
                console.print(f"[red]{exc}[/red]")
        else:
            return


def tx_log_menu():
    with session_scope() as session:
        pool = _pick_pool(session, "Filter by pool (or Back)")
        stmt = select(TransactionLog).order_by(TransactionLog.id.desc()).limit(20)
        if pool:
            stmt = stmt.where(TransactionLog.pool_id == pool.id)
        entries = session.scalars(stmt).all()
        table = Table(title="Recent transactions", box=box.MINIMAL_DOUBLE_HEAD)
        table.add_column("ID")
        table.add_column("Pool")
        table.add_column("Kind")
        table.add_column("Data")
        for e in entries:
            table.add_row(str(e.id), str(e.pool_id), e.kind, str(e.data))
        console.print(table)


def run():
    while True:
        action = questionary.select(
            "Uniswap v3 simulator",
            choices=[
                Choice("Tokens", "tokens"),
                Choice("Wallets", "wallets"),
                Choice("Pools & liquidity", "pools"),
                Choice("Transactions log", "txlog"),
                Choice("Reset DB (DANGER)", "resetdb"),
                Choice("Exit", "exit"),
            ],
        ).ask()
        if action == "tokens":
            tokens_menu()
        elif action == "wallets":
            wallets_menu()
        elif action == "pools":
            pools_menu()
        elif action == "txlog":
            tx_log_menu()
        elif action == "resetdb":
            confirm = questionary.confirm("This will DROP SCHEMA public CASCADE and recreate tables. Continue?").ask()
            if confirm:
                from sqlalchemy import text
                with engine.begin() as conn:
                    conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
                Base.metadata.create_all(engine)
                console.print("[red]Database reset.[/red]")
        else:
            console.print("Bye!")
            break


if __name__ == "__main__":
    run()
