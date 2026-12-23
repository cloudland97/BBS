def none_if_exc(value, default=None):
    return default if isinstance(value, Exception) else value
