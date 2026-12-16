"""普通单测默认隔离：禁止真实网络、清除真实 CPA 凭据并使用独立 HOME。

真实模型集成测试不在普通单测中以偶然方式触发；需要显式设置
`COPILOT_SOL_ALLOW_REAL_NETWORK=1`（且仅由专项集成验证使用）。
本地 HTTP 测试服务器只允许使用非 CPA 8317 端口，并通过显式上下文开启。
"""
from __future__ import annotations

import contextlib
import os
import tempfile

_ACTIVATED = False
_CREDENTIAL_ENVS = (
    "CUSTOM_127_API_KEY",
    "OPENAI_API_KEY",
    "COPILOT_SOL_API_KEY",
    "COPILOT_COGNITION_API_KEY",
)


def activate() -> None:
    global _ACTIVATED
    if _ACTIVATED:
        return
    os.environ["COPILOT_SOL_TEST_ISOLATION"] = "1"
    os.environ.pop("COPILOT_SOL_ALLOW_REAL_NETWORK", None)
    os.environ.pop("COPILOT_SOL_ALLOW_LOCAL_TEST_HTTP", None)
    for name in _CREDENTIAL_ENVS:
        os.environ.pop(name, None)
    if not os.environ.get("COPILOT_TEST_ISOLATED_HOME"):
        home = tempfile.mkdtemp(prefix="copilot-test-home-")
        os.environ["COPILOT_TEST_ISOLATED_HOME"] = home
        os.environ["HOME"] = home
        os.environ["XDG_STATE_HOME"] = os.path.join(home, ".local", "state")
    _ACTIVATED = True


@contextlib.contextmanager
def allow_local_test_http():
    """仅允许本地非 CPA 端口的测试 HTTP 服务器，不解除真实 CPA 网络限制。"""
    previous = os.environ.get("COPILOT_SOL_ALLOW_LOCAL_TEST_HTTP")
    os.environ["COPILOT_SOL_ALLOW_LOCAL_TEST_HTTP"] = "1"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("COPILOT_SOL_ALLOW_LOCAL_TEST_HTTP", None)
        else:
            os.environ["COPILOT_SOL_ALLOW_LOCAL_TEST_HTTP"] = previous
