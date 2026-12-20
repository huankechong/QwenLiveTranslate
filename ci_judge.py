"""CI 测试裁决器：读 pytest 输出文件判定绿/红（退出码即裁决结果）。

背景：Windows runner 上 Qt offscreen 在解释器退出期的崩溃会把 shell
退出码污染成 1 / 0xC0000135 / 127 家族——shell 层（无论 pwsh 还是
bash + grep 管道）都可能带着这些码死去。因此把"pytest 全过即绿"的
判定放进独立的 python 进程：它不加载 Qt，退出码可信。

规则（G-审计 CI 细节：旧版用 re.search 全文找第一个 `^\\d+ passed`，
测试自身打印到 stdout 的同形文字会误判 GREEN）：
- 只看【最后一个非空行】——pytest -q 的汇总行（N passed in X.XXs）
- 该行必须匹配 "N passed"（N>0），其后不得跟 failed/error/xfailed 计数，
  全文不含 "no tests ran" → exit 0
- 其他 → exit 1 并回显关键行
"""
import re
import sys
from pathlib import Path

# R18 低-12：锚定 "in X.XXs" 收尾，避免"53 passed something"式误判；
# 允许尾随 "(x.xxs)" 形式（pytest 版本差异）与 warnings 汇总
_SUMMARY_RE = re.compile(
    r"^(\d+) passed(?:,([^\n]*?))? in \d+(?:\.\d+)?s(?: \([^)]*\))?$")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def main() -> int:
    out = Path("pytest_out.txt")
    if not out.exists():
        print("ci_judge: pytest_out.txt missing", file=sys.stderr)
        return 1
    text = out.read_text(encoding="utf-8", errors="replace")
    # 去 ANSI 颜色；\r 进度覆盖按换行处理（否则最后一行混进进度片段）
    clean = _ANSI_RE.sub("", text).replace("\r", "\n")
    lines = [ln.rstrip() for ln in clean.splitlines()]
    # 回显（截断防日志爆炸）
    for ln in lines[-25:]:
        print(ln)
    nonempty = [ln for ln in lines if ln.strip()]
    last = nonempty[-1].strip() if nonempty else ""
    m = _SUMMARY_RE.match(last)
    summary_extra = (m.group(2) or "") if m else ""   # R19：无逗号段时 group(2)=None
    bad = any(k in summary_extra for k in (" failed", " error", " xfailed"))
    # R19 低-20：只在汇总行内查 "no tests ran"（全文查会被测试 stdout
    # 打印的同形字面量误伤判红）
    if (m and int(m.group(1)) > 0 and not bad
            and "no tests ran" not in last):
        print(f"ci_judge: GREEN ({m.group(1)} passed)")
        return 0
    print("ci_judge: RED (last non-empty line is not a clean pass summary)")
    return 1


if __name__ == "__main__":
    sys.exit(main())
