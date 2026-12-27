"""HTTP server package; application construction is deliberately lazy."""

def create_app(*args, **kwargs):
    from .app import create_app as factory
    return factory(*args, **kwargs)
