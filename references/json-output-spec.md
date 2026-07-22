# Codex PID 建议输出 JSON 规范

## 单控制器输出

```json
{
  "thought_process": "详细推理过程。说明当前轮数据与历史记录的对比、为什么选择当前调整方向、符合调参方法论哪个阶段。（必填）",
  "analysis_summary": "分析总结。一句话概括本轮发现的要点和建议的调整方向。（必填）",
  "tuning_action": "ADJUST_PID",
  "p": 50.0,
  "i": 0.5,
  "d": 0.0,
  "status": "TUNING"
}
```

## 双控制器输出

```json
{
  "thought_process": "详细推理过程，需分别说明两个控制器的调参依据。（必填）",
  "analysis_summary": "分析总结。（必填）",
  "tuning_action": "ADJUST_PID",
  "controller_1": {"p": 50.0, "i": 0.5, "d": 0.0},
  "controller_2": {"p": 10.0, "i": 0.2, "d": 0.0},
  "status": "TUNING"
}
```

## 字段说明

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `thought_process` | string | 是 | 详细推理过程 |
| `analysis_summary` | string | 是 | 分析总结 |
| `tuning_action` | string | 是 | 调参动作类型，见下表 |
| `p` | number | 单控制器时 | 比例增益 |
| `i` | number | 单控制器时 | 积分增益 |
| `d` | number | 单控制器时 | 微分增益 |
| `controller_1` | object | 双控制器时 | 主控 PID |
| `controller_2` | object | 双控制器时 | 副控 PID |
| `status` | string | 是 | "TUNING" 或 "DONE" |

## tuning_action 取值

| 值 | 含义 |
|----|------|
| `ADJUST_PID` | 标准 PID 调整 |
| `DAMP_OSCILLATION` | 检测到震荡，降低 P/I 增加 D |
| `REDUCE_OVERSHOOT` | 检测到超调，降低 P/I |
| `BOOST_RESPONSE` | 响应过慢，增大 P |
| `REDUCE_STEADY_ERROR` | 系统基本稳定但有稳态误差，微增 I |
| `FINE_TUNE` | 接近目标，进行小步微调 |

## 验证规则

与 `response_parser.py` 的 `sanitize_result()` 对齐：

1. `p`/`i`/`d` 必须是有限非负浮点数（`math.isfinite() == True` 且 `>= 0`）
2. `controller_1`/`controller_2` 中的 `p`/`i`/`d` 同理
3. `status` 只能是 `"TUNING"` 或 `"DONE"`
4. `analysis_summary` 和 `thought_process` 不可为空字符串
5. 若 `tuning_action` 未提供，默认为 `"ADJUST_PID"`

## 收敛标记

当本轮性能指标满足 `good_enough` 标准且稳定轮数达到 `REQUIRED_STABLE_ROUNDS`：

- 输出 `status: "DONE"`
- 在 `analysis_summary` 中说明收敛原因
- 推荐的 PID 参数应为当前最佳稳定参数，无需再做大幅调整
