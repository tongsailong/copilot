# model-inference/v1 最小示例

请求体是**合成数据**，不含真实用户、健康数值、位置或设备标识。

```bash
export COPILOT_MODEL_INFERENCE_CALLERS=app-growth-engine
copilot_dispatch.py model infer --input-file request.json > response.json
echo "exit=$?"
```

- `exit=0` 且 `status=success`：输出通过 Schema 校验，`identity_verified=true`。
- 其它退出码：`response.json` 仍有完整响应；按 `error.code` 与 `status` 处理。
- 默认严格模式（`require_exact_model=true`）不会 fallback；主模型不可用时返回真实失败。
- 调用记录默认写入 `~/.zcode/skills/copilot/.audit/model-inference.jsonl`，只含元数据与
  摘要，不含请求/响应正文。

完整协议、状态码、Schema 子集与安全边界见
[`references/model-inference.md`](../../references/model-inference.md)。
