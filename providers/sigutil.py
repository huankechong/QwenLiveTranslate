"""回调签名兼容工具：判断回调能否接受第 N 个位置参数（utt_id 扩展用）。

G-审计 H6：分离式管线为每句原文分配递增 utt_id 贯穿 source→submit→
translation，console 按 ID 配对原文/译文。但历史调用方（第三方脚本、
老测试）的回调仍是 2/3 元签名——直接多传一个参数会 TypeError。
这里在构造期探测一次签名，按需走带 ID / 不带 ID 两条调用路径，
避免用 try/except TypeError 兜底（会把回调内部真 TypeError 吞掉）。
"""

from __future__ import annotations

import inspect


def accepts_positional(fn, n: int) -> bool:
    """fn 是否可被传入至少 n 个位置参数（含 *args 视为无限）。"""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False  # 内建/无法探测：按最保守的少参处理
    cnt = 0
    for p in sig.parameters.values():
        if p.kind == p.VAR_POSITIONAL:
            return True
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD):
            cnt += 1
    return cnt >= n
