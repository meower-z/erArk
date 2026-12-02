# -*- coding: UTF-8 -*-
"""
静态层测试的基类
================
静态层不载入世界，测试之间没有要复原的状态。基类只用来登记：tests/registration.py 按它认出静态层的测试。
"""

import unittest


class StaticTestCase(unittest.TestCase):
    """静态层测试的基类"""
