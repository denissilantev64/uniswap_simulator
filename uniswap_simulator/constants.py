from decimal import Decimal, getcontext

FEE_TIER_TO_SPACING: dict[int, int] = {
    100: 1,     # 0.01%
    500: 10,    # 0.05%
    3000: 60,   # 0.3%
    10_000: 200,  # 1%
}

getcontext().prec = 80
