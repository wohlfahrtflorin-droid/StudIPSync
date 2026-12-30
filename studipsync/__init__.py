"""StudIPSync application package."""

__version__ = "1.6"

__all__ = ["__version__", "synchronize"]


def __getattr__(name):
    if name == "synchronize":
        from .sync import synchronize

        return synchronize
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
