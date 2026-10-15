# -*- coding: utf-8 -*-
"""工程环境从现有meta.json加载；协议定义和测试参数由各自库维护。"""
from pathlib import Path
from common import profile

CURRENT = profile.load_json(Path(__file__).with_name('ez315_fm33a0610.meta.json'))
profile.configure(CURRENT)
