Q96 = 1 << 96
Q128 = 1 << 128
MAX_UINT256 = (1 << 256) - 1


def mul_div(a: int, b: int, denominator: int) -> int:
    """Full precision multiplication/division equivalent to Solidity's FullMath.mulDiv."""
    if denominator == 0:
        raise ZeroDivisionError("denominator is zero")
    return (a * b) // denominator


def mul_div_rounding_up(a: int, b: int, denominator: int) -> int:
    result = mul_div(a, b, denominator)
    if (a * b) % denominator != 0:
        result += 1
    return result
