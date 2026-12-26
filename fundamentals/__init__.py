"""Fundamentals quality rating (proof of concept).

Price-independent 1-5 star rating of business quality built from official
filings (CVM, SEC EDGAR) and regulatory data. This package is independent of
the dashboard: it reads the asset universe from ``finance_stocks.py`` without
importing it and writes only under ``.cache/fundamentals/``.
"""

__all__ = ["__version__"]
__version__ = "0.1.0-poc"
