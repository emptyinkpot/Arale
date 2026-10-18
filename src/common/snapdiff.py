# -*- coding: utf-8 -*-
"""两份字节快照逐块求差；输入快照与块定义，输出变化标志并打印差异。"""

__all__ = ["snap_diff"]


def snap_diff(pre, post, blocks):
    """两快照逐块字节 diff → changed(任意一块有字节变). 打印差异; 单块前/后读失败则跳过该块. 佐证用, 不作检查."""
    changed_any = False
    for name, _, _ in blocks:
        a, b = pre.get(name), post.get(name)
        if a is None or b is None:
            print("   %-22s 前后读取失败, 无法 diff" % name)
            continue
        if a == b:
            print("   %-22s diff: 无变化" % name)
            continue
        changed_any = True
        diffs = [(i, a[i] if i < len(a) else 0, b[i] if i < len(b) else 0)
                 for i in range(max(len(a), len(b))) if (i >= len(a) or i >= len(b) or a[i] != b[i])]
        print("   %-22s diff: 有变化(%d字节) 例 %s" % (
            name, len(diffs), " ".join("@%X:%02X→%02X" % d for d in diffs[:6])))
    return changed_any
