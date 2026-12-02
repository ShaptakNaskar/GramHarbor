# Contributing

Use a Python 3.12+ virtual environment and run `python -m pip install -e ".[test]"`. Check changes with `python -m ruff check .`, `python -m pytest -q`, and `python -m pip_audit --local`. Keep live account and storage tests opt-in. CI needs no live Telegram credentials, cloud credentials, or personal data.

Add focused tests for new handlers, path rules, task transitions and recovery behavior. Keep private configuration, sessions and downloads outside the checkout. Describe changes in a focused commit and update the command reference where behavior changes.
