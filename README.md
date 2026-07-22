# Codex PID Tuner

Codex skill — LLM-powered PID controller tuning. Codex itself performs the PID analysis and parameter recommendation; no external LLM API key required.

## What it does

Iteratively tunes P/I/D parameters for closed-loop control systems using Codex's reasoning. Supports:

- **Python thermal simulation** — a built-in `HeatingSimulator` for fast offline tuning
- **Hardware serial mode** — Arduino/ESP32 devices via UART (CSV protocol)
- **System identification** — step-response analysis for initial PID estimation
- **Safety guardrails** — per-round P/I/D limits and max-increase ratios
- **Rollback detection** — automatic regression detection and best-parameter tracking
- **CSV export** — full tuning history export

## Quickstart

```bash
# install deps
pip install pyserial textual numpy

# run one simulation round
python scripts/tune.py sim --p 1 --i 0 --d 0

# system identification (demo data)
python scripts/system_id.py --mode demo

# environment check
python scripts/doctor.py
```

## How it works

```
Codex session                          tune.py bridge
─────────────                          ──────────────
"tune my PID"  ──→  runs sim round  ──→  JSON metrics
                                          + convergence
                                          + stage guidance
                                          + guardrail limits
                                          + rollback check

reads JSON  ←──  stdout
analyzes metrics
applies 3-stage
methodology
outputs new PID  ──→  runs next round  ──→  ...
```

No API key. No network calls. Codex is the LLM.

## Skill structure

```
llm-pid-tuner/
├── SKILL.md                        # skill instructions + decision table
├── agents/openai.yaml              # UI metadata
├── scripts/
│   ├── tune.py                     # core bridge (sim/hw/validate/export)
│   ├── system_id.py                # system identification
│   ├── doctor.py                   # environment check
│   └── llm-pid-tuner-2.4.7/        # original tool source (94 files)
├── references/
│   ├── pid-tuning-methodology.md   # 3-stage tuning methodology
│   └── json-output-spec.md         # output JSON schema
└── assets/
    └── firmware.cpp                # Arduino/ESP32 reference firmware
```

## Credits

Built on [llm-pid-tuner](https://github.com/KINGSTON-115/llm-pid-tuner) by KINGSTON-115 & ApexGP, adapted as a Codex skill with the original external LLM API calls replaced by Codex-native reasoning.
