# Narrative Provider V2

这一版把正式叙事分析扩展成了两层：

- `heuristic`：本地启发式归纳，零外部依赖，始终可用
- `openai_compatible`：兼容 OpenAI Chat Completions 接口的真实模型 provider，可接本地 vLLM / MindIE 兼容网关 / 其他兼容服务

## 配置方式

编辑 `config/settings.yaml`：

```yaml
observe:
  narrative_provider: openai_compatible
  narrative_llm:
    openai_compatible:
      base_url: http://127.0.0.1:8000/v1
      model: Qwen/Qwen2.5-7B-Instruct
      api_key_env: OPENAI_API_KEY
      timeout: 60
      temperature: 0.2
      max_tokens: 900
      fallback_to_heuristic: true
      save_raw_response: true
```

如果你的兼容服务不需要 API Key，可以不设置环境变量。

## 命令

```bash
trade-view observe-analyze-narrative --symbol 000001 --provider openai_compatible
trade-view observe-analyze-narrative --all-watch --provider openai_compatible
```

如果不传 `--provider`，会自动使用 `settings.yaml` 中的 `observe.narrative_provider`。

## 回退逻辑

当 `openai_compatible` 调用失败时：

- 如果 `fallback_to_heuristic: true`，则自动回退到 heuristic
- 正式叙事仍会写入数据库
- `outputs/narrative_llm_logs/` 会保留请求/响应日志，方便排查

## 输出日志

当 `save_raw_response: true` 时，会保存：

- 请求 payload
- 原始响应文本
- 解析后的响应 JSON
- 报错信息（若有）

路径：

```text
outputs/narrative_llm_logs/
```
