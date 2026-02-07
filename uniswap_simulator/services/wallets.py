from sqlalchemy import select

from ..db import session_scope
from ..models import Token, Wallet, WalletBalance
from ..utils import format_token_amount


def create_wallet(name: str) -> Wallet:
    with session_scope() as session:
        existing = session.scalar(select(Wallet).where(Wallet.name == name))
        if existing:
            raise ValueError("Wallet already exists")
        wallet = Wallet(name=name)
        session.add(wallet)
        session.flush()
        session.refresh(wallet)
        return wallet


def get_wallet_by_name(session, name: str) -> Wallet:
    wallet = session.scalar(select(Wallet).where(Wallet.name == name))
    if not wallet:
        raise ValueError(f"Wallet {name} not found")
    return wallet


def get_or_create_balance(session, wallet: Wallet, token: Token) -> WalletBalance:
    balance = session.scalar(
        select(WalletBalance).where(WalletBalance.wallet_id == wallet.id, WalletBalance.token_id == token.id)
    )
    if not balance:
        balance = WalletBalance(wallet_id=wallet.id, token_id=token.id, amount=0)
        session.add(balance)
        session.flush()
    return balance


def adjust_balance(session, wallet: Wallet, token: Token, delta: int):
    balance = get_or_create_balance(session, wallet, token)
    new_amount = int(balance.amount) + delta
    if new_amount < 0:
        need_human = format_token_amount(token, -delta)
        have_human = format_token_amount(token, balance.amount)
        raise ValueError(f"Insufficient balance for {token.symbol}: need {need_human}, have {have_human}")
    balance.amount = new_amount
    session.add(balance)
    return balance


def list_balances(session, wallet: Wallet):
    return session.scalars(select(WalletBalance).where(WalletBalance.wallet_id == wallet.id)).all()
