"""Past shape: python-pptx treated as an optional extra."""

try:
    from pptx import Presentation
except ImportError:
    Presentation = None
