from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    text,
    func,
    Index,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


# Numeric precision sized for Q128 and token amounts while keeping integer scale.
UINT_256_NUMERIC = Numeric(78, 0)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class Token(TimestampMixin, Base):
    __tablename__ = "tokens"
    __table_args__ = (
        CheckConstraint("decimals >= 0", name="chk_token_decimals_nonneg"),
        CheckConstraint("display_decimals >= 0", name="chk_token_display_decimals_nonneg"),
        CheckConstraint("display_decimals <= decimals", name="chk_token_display_le_decimals"),
        CheckConstraint("address ~* '^0x[0-9a-f]{40}$'", name="chk_token_address_format"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    address: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    decimals: Mapped[int] = mapped_column(Integer, nullable=False)
    display_decimals: Mapped[int] = mapped_column(Integer, nullable=False, default=4)

    balances: Mapped[list["WalletBalance"]] = relationship(back_populates="token")


class Wallet(TimestampMixin, Base):
    __tablename__ = "wallets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)

    balances: Mapped[list["WalletBalance"]] = relationship(back_populates="wallet")


class WalletBalance(TimestampMixin, Base):
    __tablename__ = "wallet_balances"
    __table_args__ = (UniqueConstraint("wallet_id", "token_id", name="uq_balance"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    wallet_id: Mapped[int] = mapped_column(ForeignKey("wallets.id"), nullable=False)
    token_id: Mapped[int] = mapped_column(ForeignKey("tokens.id"), nullable=False)
    amount: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False, default=0)

    wallet: Mapped[Wallet] = relationship(back_populates="balances")
    token: Mapped[Token] = relationship(back_populates="balances")


class Pool(TimestampMixin, Base):
    __tablename__ = "pools"
    __table_args__ = (
        UniqueConstraint("token0_id", "token1_id", "fee", name="uq_pool_pair_fee"),
        CheckConstraint("token0_id <> token1_id", name="chk_tokens_different"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token0_id: Mapped[int] = mapped_column(ForeignKey("tokens.id"), nullable=False)
    token1_id: Mapped[int] = mapped_column(ForeignKey("tokens.id"), nullable=False)
    display_token0_id: Mapped[int] = mapped_column(ForeignKey("tokens.id"), nullable=False)
    display_token1_id: Mapped[int] = mapped_column(ForeignKey("tokens.id"), nullable=False)
    fee: Mapped[int] = mapped_column(Integer, nullable=False)
    tick_spacing: Mapped[int] = mapped_column(Integer, nullable=False)
    sqrt_price_x96: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False)
    tick_current: Mapped[int] = mapped_column(Integer, nullable=False)
    liquidity: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False, default=0)
    fee_growth_global0_x128: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False, default=0)
    fee_growth_global1_x128: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False, default=0)
    protocol_fee0: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False, default=0)
    protocol_fee1: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False, default=0)

    token0: Mapped[Token] = relationship(foreign_keys=[token0_id])
    token1: Mapped[Token] = relationship(foreign_keys=[token1_id])
    display_token0: Mapped[Token] = relationship(foreign_keys=[display_token0_id])
    display_token1: Mapped[Token] = relationship(foreign_keys=[display_token1_id])
    ticks: Mapped[list["Tick"]] = relationship(back_populates="pool", cascade="all, delete-orphan")
    positions: Mapped[list["Position"]] = relationship(back_populates="pool", cascade="all, delete-orphan")


class Tick(TimestampMixin, Base):
    __tablename__ = "ticks"
    __table_args__ = (UniqueConstraint("pool_id", "index", name="uq_pool_tick"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    pool_id: Mapped[int] = mapped_column(ForeignKey("pools.id"), nullable=False)
    index: Mapped[int] = mapped_column(Integer, nullable=False)
    liquidity_gross: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False)
    liquidity_net: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False)
    fee_growth_outside0_x128: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False, default=0)
    fee_growth_outside1_x128: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False, default=0)
    initialized: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    pool: Mapped[Pool] = relationship(back_populates="ticks")


class Position(TimestampMixin, Base):
    __tablename__ = "positions"
    __table_args__ = (
        UniqueConstraint("pool_id", "owner_id", "tick_lower", "tick_upper", name="uq_position_range"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pool_id: Mapped[int] = mapped_column(ForeignKey("pools.id"), nullable=False)
    owner_id: Mapped[int] = mapped_column(ForeignKey("wallets.id"), nullable=False)
    tick_lower: Mapped[int] = mapped_column(Integer, nullable=False)
    tick_upper: Mapped[int] = mapped_column(Integer, nullable=False)
    liquidity: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False)
    fee_growth_inside0_last_x128: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False, default=0)
    fee_growth_inside1_last_x128: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False, default=0)
    tokens_owed0: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False, default=0)
    tokens_owed1: Mapped[int] = mapped_column(UINT_256_NUMERIC, nullable=False, default=0)

    pool: Mapped[Pool] = relationship(back_populates="positions")
    owner: Mapped[Wallet] = relationship()


class TransactionLog(Base):
    __tablename__ = "tx_logs"
    __table_args__ = (Index("ix_tx_logs_pool_id", "pool_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pool_id: Mapped[int | None] = mapped_column(ForeignKey("pools.id"), nullable=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    data: Mapped[dict] = mapped_column(JSONB)

    pool: Mapped[Pool] = relationship()
