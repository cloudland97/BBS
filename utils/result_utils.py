"""Tiny helpers for working with asyncio.gather(..., return_exceptions=True) results."""


def none_if_exc(value, default=None):
    """Return value unless it is an Exception (from gather), then return default."""
    return default if isinstance(value, Exception) else value
