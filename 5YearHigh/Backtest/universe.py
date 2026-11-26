from pathlib import Path

# Substrings that mark a non-equity instrument (indices, ETFs, cash funds).
_BLOCK_SUBSTRINGS = ("NIFTY", "SENSEX", "VIX", "ETF", "BEES", "LIQUID")


def is_tradeable_equity(symbol: str) -> bool:
    s = symbol.upper()
    if any(tok in s for tok in _BLOCK_SUBSTRINGS):
        return False
    if "-" in s:              # bond/series codes e.g. 971SCL28I-BC
        return False
    if s.replace(" ", "").isdigit():   # BSE numeric scrip codes e.g. 531301
        return False
    return True


def list_equity_symbols(data_dir: Path) -> list[str]:
    symbols = []
    for f in Path(data_dir).glob("*_daily.parquet"):
        sym = f.name[: -len("_daily.parquet")]
        if is_tradeable_equity(sym):
            symbols.append(sym)
    return sorted(symbols)
