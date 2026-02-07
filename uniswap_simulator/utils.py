from decimal import Decimal, getcontext
from typing import Tuple

from .math.tick_math import get_sqrt_ratio_at_tick, get_tick_at_sqrt_ratio
from .math.utils import Q96
from .models import Token


getcontext().prec = 80


def sort_tokens(token_a: Token, token_b: Token) -> Tuple[Token, Token]:
    if token_a.address == token_b.address:
        raise ValueError("Tokens must be different")
    # Uniswap canonical order: ascending by address
    return (token_a, token_b) if token_a.address.lower() < token_b.address.lower() else (token_b, token_a)


def parse_token_amount(token: Token, human_amount: str) -> int:
    dec = Decimal(human_amount)
    scaled = dec * (Decimal(10) ** token.decimals)
    return int(scaled.to_integral_value(rounding="ROUND_FLOOR"))


def format_token_amount(token: Token, amount: int) -> str:
    # Use display_decimals when available for nicer output
    display_decimals = getattr(token, "display_decimals", min(token.decimals, 6))
    quantize_exp = Decimal(10) ** -display_decimals
    value = (Decimal(amount) / (Decimal(10) ** token.decimals)).quantize(
        quantize_exp, rounding="ROUND_HALF_UP"
    )
    value_str = f"{value:,.{display_decimals}f}" if display_decimals > 0 else f"{value:,.0f}"
    return f"{value_str} {token.symbol}"


def price_to_sqrt_price_x96(price: Decimal, token0: Token, token1: Token) -> int:
    # price is token1 per token0 in human decimals; convert to raw ratio
    ratio = price * (Decimal(10) ** token1.decimals) / (Decimal(10) ** token0.decimals)
    sqrt_ratio = ratio.sqrt()
    return int((sqrt_ratio * (Decimal(2) ** 96)).to_integral_value(rounding="ROUND_HALF_EVEN"))


def sqrt_price_x96_to_price(sqrt_price_x96: int, token0: Token, token1: Token) -> Decimal:
    sqrt_price = Decimal(sqrt_price_x96) / (Decimal(2) ** 96)
    price = (sqrt_price**2) * (Decimal(10) ** token0.decimals) / (Decimal(10) ** token1.decimals)
    return price


def tick_from_price(price: Decimal, token0: Token, token1: Token) -> int:
    sqrt_price_x96 = price_to_sqrt_price_x96(price, token0, token1)
    return get_tick_at_sqrt_ratio(sqrt_price_x96)
