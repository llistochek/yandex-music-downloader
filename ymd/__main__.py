import asyncio
import sys

from ymd import cli


def main():
    sys.exit(asyncio.run(cli.main()))


if __name__ == "__main__":
    main()
