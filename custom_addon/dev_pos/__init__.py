import sys

# Odoo sebagai service Windows memakai encoding console cp1252: print() berisi emoji
# (mis. di controller sync) melempar UnicodeEncodeError dan menghentikan sync.
# Karakter yang tidak bisa ditulis diganti (\U0001f517 dst), bukan error.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors='backslashreplace')
    except (AttributeError, ValueError, OSError):
        pass  # stream tidak ada / bukan TextIOWrapper

from . import models
from . import controller
# from . import reports
