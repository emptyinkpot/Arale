# -*- coding: utf-8 -*-
"""EZ315 表项目配置入口。"""
from pathlib import Path
from common import profile

CURRENT = profile.load_json(Path(__file__).with_name('ez315_fm33a0610.meta.json'))
profile.configure(CURRENT)
