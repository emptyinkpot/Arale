# -*- coding: utf-8 -*-
"""多型号表项目入口，默认激活 ez315。"""
import importlib
from common import profile
from project import ez315 as _default_model

CURRENT = _default_model.CURRENT  # 默认活动表配置


def use(model_name):
    """切换当前活动表型号并返回其 CURRENT 配置。"""
    global CURRENT
    mod = importlib.import_module(f'project.{model_name}')
    CURRENT = mod.CURRENT
    profile.configure(CURRENT)
    return CURRENT
