"""Profitability Score and Strategy Score of the dashboard's Brazilian and US assets.

Computed at generation time from the drawdown payload (DD_DATA) and embedded as ``window.PROF_DATA``.
The methodology, its configuration and its limits are in ``profitability/README.md`` and ``config.json``.
"""
from .engine import build, load_config, load_cpi

__all__ = ["build", "load_config", "load_cpi"]
