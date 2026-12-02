"""Held-out vault. The DMS runtime does not import this package.

Gold SQL is loaded only by the eval CLI. Importing the gold or fetch modules
from the API or a package raises ImportError.
"""
