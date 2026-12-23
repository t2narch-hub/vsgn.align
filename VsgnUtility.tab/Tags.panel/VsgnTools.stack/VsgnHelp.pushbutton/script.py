# -*- coding: utf-8 -*-
"""Open the Vsgn-Utility guide (README on GitHub)."""
__title__ = "Help"
__author__ = "Tu Thanh Nhan"

URL = "https://github.com/t2narch-hub/vsgn.utility#readme"
try:
    from pyrevit import script
    script.open_url(URL)
except Exception:
    import System
    System.Diagnostics.Process.Start(URL)
