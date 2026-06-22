#!/usr/bin/env python3
"""Compatibility launcher for the modular DhaneyBot trading agent."""

try:
    from .bot import DhaneyBot, check, startup_prompt
except ImportError:
    from bot import DhaneyBot, check, startup_prompt


def main():
    check()
    run_mode, budget = startup_prompt()
    DhaneyBot(budget=budget, run_mode=run_mode).run()


if __name__ == "__main__":
    main()
