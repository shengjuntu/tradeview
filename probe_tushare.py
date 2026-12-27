import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from trade_view.data.providers import TushareProvider


def main():
    token = sys.argv[1] if len(sys.argv) > 1 else None
    p = TushareProvider(token=token)
    df = p.get_stock_list()
    print("rows=", len(df))
    print(df.head(10).to_string(index=False))


if __name__ == "__main__":
    main()
