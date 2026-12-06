import argparse

from modules.formatter.formatter import format_label
from modules.normalizer.normalizer import normalize


def make_label(text: str) -> str:
    return format_label(normalize(text))


def main() -> None:
    parser = argparse.ArgumentParser(description="Render a label from text.")
    parser.add_argument("text")
    args = parser.parse_args()
    print(make_label(args.text))


if __name__ == "__main__":
    main()
