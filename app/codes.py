"""盲号生成与规范化。

盲号只由数字与大写字母组成，并刻意排除了容易混淆的 0/O、1/I。
每个盲号一旦生成即写入数据库（含作废号），后续分配前都会查重，
所以“用过的号”不会被再次分配。
"""

from __future__ import annotations

import re
import secrets

# 32 个字符：去掉 0、1、I、O，避免人工抄写混淆
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8
CODE_PATTERN = re.compile(r"^[A-HJ-NP-Z2-9]{8}$")


def generate_code() -> str:
    """生成一个随机盲号（8 位，约 32^8 ≈ 1.1×10^12 种组合）。"""
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def normalize_code(raw: object) -> str:
    """规范实验室回传的盲号：去空白并转大写。

    数据库内盲号一律为大写；实验室手抄/Excel 转小写时仍可匹配。
    返回空串表示输入为空，由调用方给出逐行错误。
    """
    if raw is None:
        return ""
    return re.sub(r"\s+", "", str(raw)).upper()


def is_valid_code_shape(code: str) -> bool:
    """仅用于自检/测试：判断是否为系统生成格式的盲号。"""
    return bool(CODE_PATTERN.fullmatch(code))
