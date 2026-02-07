import secrets
from sqlalchemy import select

from ..db import session_scope
from ..models import Token


def _random_address() -> str:
    # Mimic an EVM-like address for ordering purposes.
    return "0x" + secrets.token_hex(20)


def _validate_address(address: str) -> str:
    addr = address.lower()
    if not addr.startswith("0x") or len(addr) != 42:
        raise ValueError("Address must be 0x-prefixed 20-byte hex (e.g. 0x1234...abcd)")
    try:
        int(addr[2:], 16)
    except ValueError:
        raise ValueError("Address must be hex")
    return addr


def create_token(symbol: str, name: str, decimals: int, display_decimals: int | None = None, address: str | None = None) -> Token:
    symbol = symbol.upper()
    if decimals is None or decimals < 0:
        raise ValueError("Decimals must be a non-negative integer")
    if display_decimals is None:
        display_decimals = min(decimals, 6)
    if display_decimals < 0:
        raise ValueError("Display decimals must be non-negative")
    if display_decimals > decimals:
        raise ValueError("Display decimals cannot exceed token decimals")
    with session_scope() as session:
        if session.scalar(select(Token).where(Token.symbol == symbol)):
            raise ValueError(f"Token {symbol} already exists")
        addr = _validate_address(address) if address else _random_address()
        # regenerate if collision
        while session.scalar(select(Token).where(Token.address == addr)):
            addr = _random_address()
        token = Token(address=addr, symbol=symbol, name=name, decimals=decimals, display_decimals=display_decimals)
        session.add(token)
        session.flush()
        session.refresh(token)
        return token


def get_token_by_symbol(symbol: str) -> Token:
    symbol = symbol.upper()
    with session_scope() as session:
        token = session.scalar(select(Token).where(Token.symbol == symbol))
        if not token:
            raise ValueError(f"Token {symbol} not found")
        return token
