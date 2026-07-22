#!/usr/bin/env python3
"""Codex PID tuning bridge — complete single-round evaluation engine.

Subcommands:
  sim       Run one thermal simulation round with full evaluation
  hw        Capture one hardware data round with full evaluation
  validate  Apply safety guardrails to a PID suggestion
  export    Export tuning history to CSV

The sim/hw commands integrate ALL original tool logic:
  - is_good_enough (convergence check)
  - should_rollback_to_best (regression detection)
  - is_better_metrics (best-result tracking)
  - apply_pid_guardrails (safety bounds)
  - build_fallback_suggestion (when LLM is unavailable)
  - TuningHistory formatting
"""

from __future__ import annotations

import argparse, csv, json, math, os, sys, time

_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.join(_HERE, "llm-pid-tuner-2.4.7")
sys.path.insert(0, _SRC)
os.chdir(_SRC)

from sim.model import HeatingSimulator, SETPOINT
from core.buffer import AdvancedDataBuffer
from core.history import TuningHistory
from core.config import CONFIG
from pid_safety import (
    apply_pid_guardrails,
    build_fallback_suggestion,
    get_pid_limits,
    is_better_metrics,
    is_good_enough,
    should_rollback_to_best,
)

# ── helpers ────────────────────────────────────────────────────────────────

def _rise_time(samples, sp, lo=10, hi=90):
    lo_v, hi_v = sp * lo / 100, sp * hi / 100
    t_lo = t_hi = None
    for s in samples:
        v = float(s.get("input", 0))
        if t_lo is None and v >= lo_v:   t_lo = float(s.get("timestamp", 0))
        if t_lo is not None and v >= hi_v: t_hi = float(s.get("timestamp", 0)); break
    return round((t_hi - t_lo) / 1000, 3) if (t_lo and t_hi and t_hi > t_lo) else None

def _settling_time(samples, sp, band=5):
    band_v = sp * band / 100
    last = 0.0
    for s in samples:
        if abs(float(s.get("input", 0)) - sp) > band_v:
            last = float(s.get("timestamp", 0))
    return round(last / 1000, 3)

def _downsample(items, n=30):
    step = max(1, len(items) // n)
    return items[::step]

def _serialize(s):
    return {k: (float(v) if isinstance(v, (int, float)) and math.isfinite(float(v)) else v)
            for k, v in s.items()}

def _parse_serial_csv(line):
    line = str(line).strip()
    if not line: return None
    try:
        p = line.split(",")
        if len(p) < 4: return None
        d = {"timestamp": float(p[0]), "setpoint": float(p[1]),
             "input": float(p[2]), "pwm": float(p[3])}
        if len(p) > 4: d["error"] = float(p[4])
        if len(p) > 5: d["p"] = float(p[5])
        if len(p) > 6: d["i"] = float(p[6])
        if len(p) > 7: d["d"] = float(p[7])
        return d
    except (ValueError, IndexError): return None

# ── tuning stage detection ──────────────────────────────────────────────────

def _detect_stage(pid, metrics):
    """Determine which phase of the 3-stage PID tuning methodology we're in."""
    p, i, d = pid.get("p", 0), pid.get("i", 0), pid.get("d", 0)
    status = str(metrics.get("status", ""))
    ovs = float(metrics.get("overshoot", 0))
    sse = float(metrics.get("steady_state_error", 0))

    if status == "STABLE" and sse < 1.0 and ovs < 2.0:
        return "converged", "系统已接近收敛，仅需微调维持。满足 good_enough 后可标 DONE。"
    if d > 0.1:
        return "d_damping", "当前处于第三阶段(D整定)。D 用于抑制超调/振荡，从小值逐步增大。若 P+I 已理想则 D 可保持 0。"
    if i > 0.5 and status in ("STABLE", "SLOW_RESPONSE") and ovs < 5.0:
        return "i_introduction", "当前处于第二阶段(I整定)。P 已基本稳定，通过 I 消除稳态误差。若引入 I 后出现超调则减小 I。"
    return "p_exploration", "当前处于第一阶段(P整定)。I 和 D 应保持为 0，大步提升 P 直到响应速度满意且超调<5%。"

# ── evaluation engine ───────────────────────────────────────────────────────

def _evaluate_round(metrics, current_pid, args):
    """Full round evaluation: convergence, best-tracking, rollback, stage."""
    good_enough_rules = {
        "avg_error_threshold": CONFIG.get("GOOD_ENOUGH_AVG_ERROR", 0.1),
        "steady_state_error_threshold": CONFIG.get("GOOD_ENOUGH_STEADY_STATE_ERROR", 0.2),
        "overshoot_threshold": CONFIG.get("GOOD_ENOUGH_OVERSHOOT", 1.0),
        "require_avg_error_threshold": True,
    }
    required_stable = CONFIG.get("REQUIRED_STABLE_ROUNDS", 3)

    ge = is_good_enough(metrics, good_enough_rules)
    failed = []
    if str(metrics.get("status", "")).upper() != "STABLE":
        failed.append(f"status={metrics.get('status','UNKNOWN')} (need STABLE)")
    if metrics["avg_error"] > good_enough_rules["avg_error_threshold"]:
        failed.append(f"avg_error {metrics['avg_error']:.3f} > {good_enough_rules['avg_error_threshold']}")
    if metrics["steady_state_error"] > good_enough_rules["steady_state_error_threshold"]:
        failed.append(f"steady_state_error {metrics['steady_state_error']:.3f} > {good_enough_rules['steady_state_error_threshold']}")
    if metrics["overshoot"] > good_enough_rules["overshoot_threshold"]:
        failed.append(f"overshoot_pct {metrics['overshoot']:.1f}% > {good_enough_rules['overshoot_threshold']}%")

    stable_rounds = int(args.stable_rounds) if hasattr(args, 'stable_rounds') and args.stable_rounds else 0
    if ge:
        stable_rounds += 1
    else:
        stable_rounds = 0

    completed_reason = None
    if ge and stable_rounds >= required_stable:
        completed_reason = "stable_rounds_reached"
    elif not ge and metrics["avg_error"] < CONFIG.get("MIN_ERROR_THRESHOLD", 0.3) and str(metrics.get("status")).upper() == "STABLE":
        completed_reason = "low_error_converged"

    # best tracking & rollback detection
    better_than_best = None
    best_updated = False
    best_pid = None
    best_metrics = None
    rollback_rec = False
    rollback_pid = None
    rollback_reason = None

    if hasattr(args, 'best_metrics') and args.best_metrics and hasattr(args, 'best_pid') and args.best_pid:
        try:
            bm = json.loads(args.best_metrics) if isinstance(args.best_metrics, str) else args.best_metrics
            bp = json.loads(args.best_pid) if isinstance(args.best_pid, str) else args.best_pid
            bp = {k: float(v) for k, v in bp.items() if k in ("p", "i", "d")}

            # remap overshoot_pct -> overshoot for compatibility
            bm_mapped = dict(bm)
            if "overshoot_pct" in bm_mapped and "overshoot" not in bm_mapped:
                bm_mapped["overshoot"] = bm_mapped["overshoot_pct"]

            better_than_best = is_better_metrics(metrics, bm_mapped)

            if better_than_best and str(metrics.get("status")).upper() == "STABLE":
                best_updated = True
                best_pid = dict(current_pid)
                best_metrics = {
                    "avg_error": metrics["avg_error"],
                    "max_error": metrics["max_error"],
                    "overshoot": metrics["overshoot"],
                    "steady_state_error": metrics["steady_state_error"],
                    "zero_crossings": metrics["zero_crossings"],
                    "status": metrics["status"],
                }

            if should_rollback_to_best(metrics, bm_mapped):
                rollback_rec = True
                rollback_pid = bp
                rollback_reason = (
                    f"当前轮指标明显劣化(avg_error={metrics['avg_error']:.3f}, "
                    f"overshoot={metrics['overshoot']:.1f}%)，建议回滚到历史最佳 PID: "
                    f"P={bp['p']:.4f}, I={bp['i']:.4f}, D={bp['d']:.4f}"
                )
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            pass

    stage, stage_guidance = _detect_stage(current_pid, metrics)

    return {
        "good_enough": ge,
        "rules": good_enough_rules,
        "failed_rules": failed,
        "stable_rounds": stable_rounds,
        "required_stable_rounds": required_stable,
        "completed_reason": completed_reason,
        "better_than_best": better_than_best,
        "best_updated": best_updated,
        "best_pid": best_pid,
        "best_metrics": best_metrics,
        "rollback_recommended": rollback_rec,
        "rollback_target_pid": rollback_pid,
        "rollback_reason": rollback_reason,
        "tuning_stage": stage,
        "stage_guidance": stage_guidance,
    }

# ── simulation mode ─────────────────────────────────────────────────────────

def run_simulation(args):
    kp = float(args.p); ki = float(args.i); kd = float(args.d)
    sp = float(args.setpoint) if args.setpoint else SETPOINT
    steps = int(args.steps) if args.steps else 100
    seed = int(args.seed) if args.seed else 0

    sim = HeatingSimulator(kp=kp, ki=ki, kd=kd, setpoint=sp, random_seed=seed)
    buf = AdvancedDataBuffer(max_size=steps)
    for _ in range(steps):
        sim.compute_pid(); sim.update(); buf.add(sim.get_data())

    samples = list(buf.buffer)
    raw_metrics = buf.calculate_advanced_metrics()
    metrics = {
        "avg_error": round(float(raw_metrics.get("avg_error", 0)), 3),
        "max_error": round(float(raw_metrics.get("max_error", 0)), 3),
        "overshoot": round(float(raw_metrics.get("overshoot", 0)), 2),
        "steady_state_error": round(float(raw_metrics.get("steady_state_error", 0)), 3),
        "zero_crossings": int(raw_metrics.get("zero_crossings", 0)),
        "status": str(raw_metrics.get("status", "UNKNOWN")),
        "rise_time": _rise_time(samples, sp),
        "settling_time": _settling_time(samples, sp),
    }
    prompt_data = buf.to_prompt_data()
    limits = get_pid_limits("python_sim")
    current_pid = {"p": kp, "i": ki, "d": kd}

    # history formatting
    history_text = "无历史记录 (这是第一轮)"
    if hasattr(args, 'history') and args.history:
        try:
            hist = json.loads(args.history) if isinstance(args.history, str) else args.history
            th = TuningHistory(max_history=10)
            for rec in (hist if isinstance(hist, list) else []):
                th.add_record(rec.get("round", 0), rec.get("pid", {}),
                              rec.get("metrics", {}), rec.get("analysis", ""),
                              rec.get("thought", ""))
            history_text = th.to_prompt_text()
        except (json.JSONDecodeError, TypeError): pass

    conv = _evaluate_round(metrics, current_pid, args)

    return {
        "round": int(args.round) if hasattr(args, 'round') and args.round else 1,
        "mode": "python_sim",
        "current_pid": current_pid,
        "setpoint": sp,
        "metrics": metrics,
        "samples_count": len(samples),
        "sample_slice": [_serialize(s) for s in _downsample(samples)],
        "prompt_data": prompt_data,
        "prompt_data_json": {
            "current_pid": current_pid,
            "setpoint": sp,
            "metrics": metrics,
            "samples": [_serialize(s) for s in _downsample(samples)],
        },
        "guardrail_limits": {k: {ik: float(iv) for ik, iv in v.items()}
                             for k, v in (limits or {}).items()},
        "convergence": conv,
        "history": history_text,
    }

# ── hardware mode ───────────────────────────────────────────────────────────

def run_hardware(args):
    from hw.bridge import SerialBridge
    from hw.profiles import DEFAULT_HARDWARE_PROFILE, normalize_hardware_profile

    port = args.port; baud = int(args.baudrate) if args.baudrate else 115200
    dur = float(args.duration) if args.duration else 30.0
    bridge = SerialBridge(port, baud, emit_console=False)
    bridge.hardware_profile = normalize_hardware_profile(DEFAULT_HARDWARE_PROFILE)
    if not bridge.connect():
        return {"error": f"无法打开串口 {port}: {bridge.last_error or 'unknown'}", "mode": "hardware"}

    buf = AdvancedDataBuffer(max_size=200)
    start = time.time()
    try:
        while (time.time() - start) < dur:
            line = bridge.read_line(timeout=1.0)
            if line is None: continue
            p = _parse_serial_csv(line)
            if p: buf.add(p)
    finally: bridge.disconnect()

    samples = list(buf.buffer)
    if not samples:
        return {"error": f"未在 {dur}s 内从 {port} 收到有效数据", "mode": "hardware"}

    raw_metrics = buf.calculate_advanced_metrics()
    sp = float(buf.setpoint)
    metrics = {
        "avg_error": round(float(raw_metrics.get("avg_error", 0)), 3),
        "max_error": round(float(raw_metrics.get("max_error", 0)), 3),
        "overshoot": round(float(raw_metrics.get("overshoot", 0)), 2),
        "steady_state_error": round(float(raw_metrics.get("steady_state_error", 0)), 3),
        "zero_crossings": int(raw_metrics.get("zero_crossings", 0)),
        "status": str(raw_metrics.get("status", "UNKNOWN")),
        "rise_time": _rise_time(samples, sp),
        "settling_time": _settling_time(samples, sp),
    }
    prompt_data = buf.to_prompt_data()
    limits = get_pid_limits("generic")
    current_pid = {"p": float(buf.current_pid.get("p", 0)),
                   "i": float(buf.current_pid.get("i", 0)),
                   "d": float(buf.current_pid.get("d", 0))}
    conv = _evaluate_round(metrics, current_pid, args)

    return {
        "round": int(args.round) if hasattr(args, 'round') and args.round else 1,
        "mode": "hardware",
        "current_pid": current_pid,
        "setpoint": sp,
        "metrics": metrics,
        "samples_count": len(samples),
        "sample_slice": [_serialize(s) for s in _downsample(samples)],
        "prompt_data": prompt_data,
        "prompt_data_json": {
            "current_pid": current_pid, "setpoint": sp,
            "metrics": metrics,
            "samples": [_serialize(s) for s in _downsample(samples)],
        },
        "guardrail_limits": {k: {ik: float(iv) for ik, iv in v.items()}
                             for k, v in (limits or {}).items()},
        "convergence": conv,
        "history": "无历史记录 (这是第一轮)",
    }

# ── validate subcommand ─────────────────────────────────────────────────────

def cmd_validate(args):
    try:
        cur = json.loads(args.current_pid)
        sug = json.loads(args.suggested_pid)
    except json.JSONDecodeError as e:
        print(json.dumps({"error": f"invalid JSON: {e}"}, ensure_ascii=False)); return

    mode = args.mode or "python_sim"
    limits = get_pid_limits(mode)
    safe, notes = apply_pid_guardrails(cur, sug, limits=limits)

    # if suggestion is empty, build fallback
    fallback = None
    has_pid = any(k in sug and sug[k] > 0 for k in ("p", "i", "d"))
    if not has_pid:
        fb = build_fallback_suggestion(cur, {"status": "UNKNOWN", "overshoot": 0, "steady_state_error": 0, "avg_error": 0}, limits=limits)
        fallback = {"p": fb["p"], "i": fb["i"], "d": fb["d"], "action": fb["tuning_action"], "summary": fb["analysis_summary"]}

    print(json.dumps({
        "safe_pid": safe,
        "guardrail_notes": notes,
        "applied": bool(notes),
        "fallback": fallback,
        "mode": mode,
    }, indent=2, ensure_ascii=False))

# ── export subcommand ───────────────────────────────────────────────────────

def cmd_export(args):
    try:
        history = json.loads(args.history) if isinstance(args.history, str) else args.history
    except json.JSONDecodeError as e:
        print(json.dumps({"error": f"invalid history JSON: {e}"}, ensure_ascii=False)); return

    out_path = args.output or "tuning_history.csv"
    fieldnames = ["round", "p", "i", "d", "avg_error", "max_error", "overshoot_pct",
                  "steady_state_error", "status", "analysis", "thought"]

    try:
        with open(out_path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for rec in (history if isinstance(history, list) else []):
                pid = rec.get("pid", {})
                m = rec.get("metrics", {})
                w.writerow({
                    "round": rec.get("round", ""),
                    "p": pid.get("p", ""), "i": pid.get("i", ""), "d": pid.get("d", ""),
                    "avg_error": m.get("avg_error", ""),
                    "max_error": m.get("max_error", ""),
                    "overshoot_pct": m.get("overshoot", m.get("overshoot_pct", "")),
                    "steady_state_error": m.get("steady_state_error", ""),
                    "status": m.get("status", ""),
                    "analysis": rec.get("analysis", ""),
                    "thought": rec.get("thought", ""),
                })
        print(json.dumps({"exported": out_path, "rounds": len(history) if isinstance(history, list) else 0}, ensure_ascii=False))
    except OSError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False))

# ── cli ─────────────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(description="Codex PID tuning bridge — full evaluation engine")
    sub = p.add_subparsers(dest="command", required=True)

    # sim
    sp = sub.add_parser("sim", help="Thermal simulation round")
    sp.add_argument("--p", type=float, required=True)
    sp.add_argument("--i", type=float, required=True)
    sp.add_argument("--d", type=float, required=True)
    sp.add_argument("--setpoint", type=float)
    sp.add_argument("--steps", type=int, default=100)
    sp.add_argument("--seed", type=int, default=0)
    sp.add_argument("--round", type=int, default=1)
    sp.add_argument("--stable-rounds", type=int, default=0)
    sp.add_argument("--best-pid", help="JSON: {\"p\":1,\"i\":0,\"d\":0}")
    sp.add_argument("--best-metrics", help="JSON: {\"avg_error\":130,...}")
    sp.add_argument("--best-round", type=int)
    sp.add_argument("--history", help="JSON array of past rounds")

    # hw
    hp = sub.add_parser("hw", help="Hardware serial capture round")
    hp.add_argument("--port", required=True)
    hp.add_argument("--baudrate", type=int, default=115200)
    hp.add_argument("--duration", type=float, default=30.0)
    hp.add_argument("--round", type=int, default=1)
    hp.add_argument("--stable-rounds", type=int, default=0)
    hp.add_argument("--best-pid")
    hp.add_argument("--best-metrics")
    hp.add_argument("--best-round", type=int)

    # validate
    vp = sub.add_parser("validate", help="Apply guardrails to a PID suggestion")
    vp.add_argument("--current-pid", required=True, help="JSON: {\"p\":1,\"i\":0,\"d\":0}")
    vp.add_argument("--suggested-pid", required=True, help="JSON: {\"p\":3,\"i\":0,\"d\":0}")
    vp.add_argument("--mode", choices=["generic","python_sim","simulink","hardware"], default="python_sim")

    # export
    ep = sub.add_parser("export", help="Export tuning history to CSV")
    ep.add_argument("--history", required=True, help="JSON array of round records")
    ep.add_argument("--output", help="CSV file path (default: tuning_history.csv)")

    args = p.parse_args()

    if args.command == "sim":
        result = run_simulation(args)
    elif args.command == "hw":
        result = run_hardware(args)
    elif args.command == "validate":
        cmd_validate(args); return
    elif args.command == "export":
        cmd_export(args); return
    else:
        p.print_help(); sys.exit(1)

    print(json.dumps(result, indent=2, ensure_ascii=False))

if __name__ == "__main__":
    main()
