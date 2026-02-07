# Uniswap v3 Simulator (CLI)

A CLI-based simulator of Uniswap v3 pools with wallet balances, tick-level liquidity, and swap logic using the exact Q64.96 math from Uniswap v3 core. State is stored in PostgreSQL.

## Setup

1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Configure `DATABASE_URL` (see `.env.example`) or rely on the default `postgresql+psycopg2://postgres:postgres@localhost:5432/uniswap_simulator`.
3. Create tables:
   ```bash
   python -m uniswap_simulator.cli init-db
   ```

## Common commands

- Add token: `python -m uniswap_simulator.cli token-add --symbol USDC --name "USD Coin" --decimals 6`
- Create wallet: `python -m uniswap_simulator.cli wallet-create alice`
- Airdrop funds: `python -m uniswap_simulator.cli wallet-airdrop alice USDC 1000000`
- Create pool with initial liquidity:
  ```bash
  python -m uniswap_simulator.cli pool-create \
    --wallet alice \
    --token-a ETH --token-b USDC \
    --fee 3000 \
    --price 3000 \
    --tick-lower -60000 --tick-upper 60000 \
    --amount0 1 \
    --amount1 3000
  ```
- Add liquidity: `python -m uniswap_simulator.cli liquidity-add --wallet alice --pool-id <id> --tick-lower -60000 --tick-upper 60000 --amount0 0.5 --amount1 1500`
- Burn liquidity: `python -m uniswap_simulator.cli liquidity-burn --wallet alice --pool-id <id> --tick-lower -60000 --tick-upper 60000 --liquidity 10000`
- Swap: `python -m uniswap_simulator.cli swap --wallet alice --pool-id <id> --amount 1 --token-in ETH` (add `--exact-output` and/or `--limit-price 2500` for limit/EXACT_OUT)
- Inspect pool: `python -m uniswap_simulator.cli pool-info --pool-id <id>`
- List pools: `python -m uniswap_simulator.cli pools-list`
- Collect fees from a position: `python -m uniswap_simulator.cli collect --wallet alice --pool-id <id> --tick-lower -60000 --tick-upper 60000`
- View recent tx logs: `python -m uniswap_simulator.cli tx-log --pool-id <id>`
- Launch interactive TUI menu (questionary-based): `python -m uniswap_simulator.cli tui`
- Burn via TUI: choose pool → wallet → pick an existing position from the list (no need to remember ticks).

Notes:
- Token ordering follows Uniswap rules (token0 = lexicographically lower id); `amount0/amount1` refer to token0/token1.
- Fee tiers supported: 0.01% (100), 0.05% (500), 0.3% (3000), 1% (10000).
- Swap and liquidity math uses integer Q64.96 and fee growth accounting per Uniswap v3; gas costs are not modeled.
