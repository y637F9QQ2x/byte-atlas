try:
    from .byte_atlas.plugin import register as _r
    _r()
except ImportError:
    pass
