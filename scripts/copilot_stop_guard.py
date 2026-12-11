#!/usr/bin/env python3
"""兼容入口：全局 Hook 仍指向本文件，但 Copilot v11 不再承担任何 Hook 行为。

ZCode 的全局 Hook 配置（用户级 `~/.zcode/cli/config.json`）在本任务授权范围之外，
不能修改。为保证“配置不变、行为退场”，本文件保留为严格无副作用的空操作：

* 不读任务状态、不扫描工作区、不写文件、不调用模型、不输出任何内容；
* 无论 stdin 是否可读、子命令是什么、输入是否合法，一律 exit 0；
* `session-start` / `user-prompt` 与省略子命令都走同一路径。

宿主输入契约：ZCode 在 Hook 事件里把事件 JSON 写入 stdin，并在事件处理结束前关闭
该流；本入口读取到 EOF 后返回，因此 `read()` 的阻塞点等价于“事件输入已就绪/结束”，
不是等待用户输入。若宿主将来改为保持 stdin 常开，需要同时调整这里与全局 Hook
注册（注册当前不在本任务授权范围内）。

真正的工程安全约束由 ZCode 主代理按其规范执行；SOL 调用与最终裁定由
`copilot_sol.py` 完成。本文件没有业务逻辑；只有在用户把全局 Hook 配置改为不引用它
之后，才可以删除。
"""
from __future__ import annotations

import sys


def main() -> int:
    try:
        sys.stdin.buffer.read()
    except Exception:  # noqa: BLE001 - 兼容入口绝不因输入失败而阻断会话
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
