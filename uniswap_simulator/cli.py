from decimal import Decimal
from typing import Optional

import typer
from rich import box
from rich.console import Console
from rich.table import Table
from sqlalchemy import select

from .config import get_database_url
from .constants import FEE_TIER_TO_SPACING
from .db import Base, engine, session_scope
from .models import Pool, Token, TransactionLog, Wallet, WalletBalance
from .services import pools, tokens, wallets
from .utils import format_token_amount, parse_token_amount, sqrt_price_x96_to_price

app = typer.Typer(add_completion=False)
console = Console()


@app.command("init-db")
def init_db():
    """Create database schema."""
    Base.metadata.create_all(engine)
    console.print(f"[green]Database initialized at {get_database_url()}[/green]")


@app.command("token-add")
def token_add(
    symbol: str = typer.Option(...),
    name: str = typer.Option(...),
    decimals: int = typer.Option(...),
    display_decimals: int = typer.Option(None, help="Optional display precision"),
):
    token = tokens.create_token(symbol, name, decimals, display_decimals)
    console.print(
        f"[green]Token created:[/green] {token.symbol} ({token.name}) address={token.address} decimals={token.decimals} "
        f"display_decimals={token.display_decimals}"
    )


@app.command("wallet-create")
def wallet_create(name: str):
    wallet = wallets.create_wallet(name)
    console.print(f"[green]Wallet created:[/green] {wallet.name} (id={wallet.id})")


@app.command("wallet-airdrop")
def wallet_airdrop(wallet_name: str, token_symbol: str, amount: str):
    with session_scope() as session:
        wallet = wallets.get_wallet_by_name(session, wallet_name)
        token = session.scalar(select(Token).where(Token.symbol == token_symbol.upper()))
        if not token:
            raise typer.BadParameter(f"Token {token_symbol} not found")
        amount_raw = parse_token_amount(token, amount)
        wallets.adjust_balance(session, wallet, token, amount_raw)
        console.print(f"Credited {format_token_amount(token, amount_raw)} to {wallet.name}")


@app.command("wallet-balances")
def wallet_balances(wallet_name: str):
    with session_scope() as session:
        wallet = wallets.get_wallet_by_name(session, wallet_name)
        balances = session.scalars(select(WalletBalance).where(WalletBalance.wallet_id == wallet.id)).all()
        table = Table(title=f"Balances for {wallet.name}", box=box.MINIMAL_DOUBLE_HEAD)
        table.add_column("Token")
        table.add_column("Balance")
        for bal in balances:
            table.add_row(bal.token.symbol, format_token_amount(bal.token, int(bal.amount)))
        console.print(table)


@app.command("pool-create")
def pool_create(
    wallet_name: str = typer.Option(..., help="Wallet providing initial liquidity"),
    token_a: str = typer.Option(..., help="First token symbol"),
    token_b: str = typer.Option(..., help="Second token symbol"),
    fee: int = typer.Option(..., help="Fee tier (100/500/3000/10000)"),
    price: str = typer.Option(..., help="Start price token1 per token0"),
    tick_lower: int = typer.Option(...),
    tick_upper: int = typer.Option(...),
    amount0: str = typer.Option(..., help="Amount of token0 to deposit"),
    amount1: str = typer.Option(..., help="Amount of token1 to deposit"),
):
    with session_scope() as session:
        token_a_obj = session.scalar(select(Token).where(Token.symbol == token_a.upper()))
        token_b_obj = session.scalar(select(Token).where(Token.symbol == token_b.upper()))
        if not token_a_obj or not token_b_obj:
            raise typer.BadParameter("Token not found")
        token0, token1 = (token_a_obj, token_b_obj) if str(token_a_obj.id) < str(token_b_obj.id) else (token_b_obj, token_a_obj)
        amount0_raw = parse_token_amount(token0, amount0)
        amount1_raw = parse_token_amount(token1, amount1)
        start_price = Decimal(price)
    pool = pools.create_pool(
        wallet_name=wallet_name,
        token_a=token_a_obj,
        token_b=token_b_obj,
        fee=fee,
        start_price=start_price,
        tick_lower=tick_lower,
        tick_upper=tick_upper,
        amount0=amount0_raw,
        amount1=amount1_raw,
    )
    console.print(f"[green]Pool created:[/green] {pool.id} token0={pool.token0.symbol} token1={pool.token1.symbol}")


@app.command("pool-info")
def pool_info(pool_id: str):
    with session_scope() as session:
        pool = session.get(Pool, int(pool_id))
        if not pool:
            raise typer.BadParameter("Pool not found")
        data = pools.describe_pool(session, pool)
        table = Table(title=f"Pool {pool.id}", box=box.MINIMAL_DOUBLE_HEAD)
        table.add_column("Key")
        table.add_column("Value")
        table.add_row("Pair", f"{data['display0']}/{data['display1']}")
        table.add_row("Fee", str(data["fee"]))
        table.add_row("Tick", str(data["tick"]))
        table.add_row("Liquidity", str(data["liquidity"]))
        price = sqrt_price_x96_to_price(data["sqrt_price_x96"], pool.token0, pool.token1)
        if pool.display_token0.id != pool.token0.id:
            price = Decimal(1) / price if price != 0 else Decimal("Infinity")
        table.add_row(f"Price ({pool.display_token1.symbol}/{pool.display_token0.symbol})", f"{price}")
        console.print(table)

        tick_table = Table(title="Initialized ticks", box=box.MINIMAL_DOUBLE_HEAD)
        tick_table.add_column("Tick")
        tick_table.add_column("Liq gross")
        tick_table.add_column("Liq net")
        for t in data["ticks"]:
            tick_table.add_row(str(t["tick"]), str(t["liquidity_gross"]), str(t["liquidity_net"]))
        console.print(tick_table)

        pos_table = Table(title="Positions", box=box.MINIMAL_DOUBLE_HEAD)
        pos_table.add_column("Owner")
        pos_table.add_column("Lower")
        pos_table.add_column("Upper")
        pos_table.add_column("Liquidity")
        for p in data["positions"]:
            pos_table.add_row(p["owner"], str(p["tick_lower"]), str(p["tick_upper"]), str(p["liquidity"]))
        console.print(pos_table)


@app.command("liquidity-add")
def liquidity_add(
    wallet_name: str,
    pool_id: str,
    tick_lower: int,
    tick_upper: int,
    amount0: str,
    amount1: str,
):
    with session_scope() as session:
        pool = session.get(Pool, int(pool_id))
        if not pool:
            raise typer.BadParameter("Pool not found")
        wallet = wallets.get_wallet_by_name(session, wallet_name)
        token0 = pool.token0
        token1 = pool.token1
        amount0_raw = parse_token_amount(token0, amount0)
        amount1_raw = parse_token_amount(token1, amount1)
        result = pools.mint_liquidity(session, pool, wallet, tick_lower, tick_upper, amount0_raw, amount1_raw)
        console.print(
            f"Added liquidity {result.liquidity}. "
            f"Used {format_token_amount(token0, result.amount0)} and {format_token_amount(token1, result.amount1)}"
        )


@app.command("liquidity-burn")
def liquidity_burn(wallet_name: str, pool_id: str, tick_lower: int, tick_upper: int, liquidity: int):
    with session_scope() as session:
        pool = session.get(Pool, int(pool_id))
        if not pool:
            raise typer.BadParameter("Pool not found")
        wallet = wallets.get_wallet_by_name(session, wallet_name)
        amount0, amount1 = pools.burn_liquidity(session, pool, wallet, tick_lower, tick_upper, liquidity)
        console.print(
            f"Removed liquidity {liquidity}. Position now owes "
            f"{format_token_amount(pool.token0, amount0)} {format_token_amount(pool.token1, amount1)}"
        )


@app.command("swap")
def swap(
    wallet_name: str,
    pool_id: str,
    amount: str,
    token_in: str = typer.Option(..., help="Symbol of token you are selling"),
    exact_output: bool = typer.Option(False, "--exact-output", help="Treat amount as exact output"),
    limit_price: Optional[str] = typer.Option(None, help="Optional limit price (token1 per token0)"),
):
    with session_scope() as session:
        pool = session.get(Pool, int(pool_id))
        if not pool:
            raise typer.BadParameter("Pool not found")
        token0 = pool.token0
        token1 = pool.token1

        token_in_symbol = token_in.upper()
        if token_in_symbol == token0.symbol:
            zero_for_one = True
            amount_raw = parse_token_amount(token0, amount)
        elif token_in_symbol == token1.symbol:
            zero_for_one = False
            amount_raw = parse_token_amount(token1, amount)
        else:
            raise typer.BadParameter("token_in must be one of the pool tokens")

    if exact_output:
        amount_raw = -amount_raw
    sqrt_price_limit_x96 = None
    if limit_price is not None:
        price_dec = Decimal(limit_price)
        sqrt_price_limit_x96 = price_to_sqrt_price_x96(price_dec, token0, token1)

    amount0_delta, amount1_delta = pools.swap(
        wallet_name, pool, zero_for_one=zero_for_one, amount_specified=amount_raw, sqrt_price_limit_x96=sqrt_price_limit_x96
    )
    console.print(
        f"Swap complete. dToken0={amount0_delta} ({format_token_amount(token0, -amount0_delta)}) "
        f"dToken1={amount1_delta} ({format_token_amount(token1, -amount1_delta)})"
    )


@app.command("pools-list")
def pools_list():
    with session_scope() as session:
        rows = session.scalars(select(Pool)).all()
        table = Table(title="Pools", box=box.MINIMAL_DOUBLE_HEAD)
        table.add_column("ID")
        table.add_column("Pair")
        table.add_column("Fee")
        table.add_column("Tick")
        table.add_column("Liquidity")
        for p in rows:
            table.add_row(str(p.id), f"{p.token0.symbol}/{p.token1.symbol}", str(p.fee), str(p.tick_current), str(p.liquidity))
        console.print(table)


@app.command("tx-log")
def tx_log(pool_id: Optional[str] = None, limit: int = 20):
    with session_scope() as session:
        stmt = select(TransactionLog).order_by(TransactionLog.id.desc()).limit(limit)
        if pool_id:
            stmt = stmt.where(TransactionLog.pool_id == int(pool_id))
        logs = session.scalars(stmt).all()
        table = Table(title="Transactions", box=box.MINIMAL_DOUBLE_HEAD)
        table.add_column("Time")
        table.add_column("Pool")
        table.add_column("Kind")
        table.add_column("Data")
        for entry in logs:
            table.add_row(str(entry.created_at), str(entry.pool_id), entry.kind, str(entry.data))
        console.print(table)


@app.command("tui")
def tui():
    """Start interactive TUI menu."""
    from .tui import run

    run()


@app.command("collect")
def collect(
    wallet_name: str,
    pool_id: str,
    tick_lower: int,
    tick_upper: int,
):
    """Collect fees/owed tokens for a position."""
    with session_scope() as session:
        pool = session.get(Pool, int(pool_id))
        if not pool:
            raise typer.BadParameter("Pool not found")
        wallet = wallets.get_wallet_by_name(session, wallet_name)
        amount0, amount1 = pools.collect_fees(session, pool, wallet, tick_lower, tick_upper)
        console.print(
            f"Collected {format_token_amount(pool.token0, amount0)} and {format_token_amount(pool.token1, amount1)} "
            f"for position [{tick_lower}, {tick_upper}]"
        )


@app.command("reset-db")
def reset_db():
    """Drop and recreate public schema (DANGER)."""
    confirm = typer.confirm("This will DROP SCHEMA public CASCADE. Continue?", default=False)
    if not confirm:
        typer.echo("Canceled.")
        raise typer.Abort()
    from sqlalchemy import text
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    Base.metadata.create_all(engine)
    typer.echo("Database schema reset.")


def main():
    app()


if __name__ == "__main__":
    main()
