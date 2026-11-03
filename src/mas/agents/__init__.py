"""各 worker agent 的构建函数（C：searcher / filer；D：coder）。"""
from .coder import build_coder
from .filer import build_filer
from .searcher import build_searcher

BUILDERS = {"searcher": build_searcher, "coder": build_coder, "filer": build_filer}

__all__ = ["BUILDERS", "build_searcher", "build_coder", "build_filer"]
