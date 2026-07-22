#!/usr/bin/env python3
"""Codex system identification bridge — step-response analysis for initial PID.

Usage:
  python system_id.py --mode demo
  python system_id.py --mode live --port /dev/ttyUSB0 [--baudrate 115200]
  python system_id.py --mode file --file data.csv
"""

from __future__ import annotations

import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.join(_HERE, "llm-pid-tuner-2.4.7")
sys.path.insert(0, _SRC)
os.chdir(_SRC)

from system_id import (
    extract_initial_pid,
    parse_csv_line,
    system_identify,
)


def _format_pid(pid):
    if isinstance(pid, dict):
        return {k: round(float(v), 4) for k, v in pid.items() if k in ("p", "i", "d")}
    return None


def _system_info(result):
    s = result.get("summary", {}) if isinstance(result, dict) else {}
    m = result.get("model", {}) if isinstance(result, dict) else {}
    st = result.get("stability", {}) if isinstance(result, dict) else {}
    return {
        "gain": s.get("gain_K"),
        "time_constant": s.get("time_constant_tau"),
        "delay": s.get("delay_theta"),
        "model_type": m.get("type", ""),
        "transfer_function": m.get("formula", ""),
        "stable": st.get("stable"),
    }


def run_demo():
    """Replicate demo() but capture the return value."""
    time_data = [0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0]
    temp_data = [25.0, 25.5, 28.0, 35.0, 45.0, 55.0, 65.0, 73.0, 80.0, 85.0, 88.0]
    pwm_data  = [0.0, 255.0, 255.0, 255.0, 255.0, 255.0, 255.0, 255.0, 255.0, 255.0, 255.0]

    result = system_identify(time_data, temp_data, pwm_data)
    if result is None:
        return {"error": "demo system identification produced no result", "mode": "demo"}

    return {
        "mode": "demo",
        "system_info": _system_info(result),
        "pid_suggestion": _format_pid(extract_initial_pid(result)),
        "message": "请基于以上系统特性，推荐一组合理的初始 PID 参数。",
    }


def run_live(args):
    from hw.bridge import SerialBridge

    port = args.port
    baudrate = int(args.baudrate) if args.baudrate else 115200
    timeout = float(args.timeout) if args.timeout else 30.0

    bridge = SerialBridge(port, baudrate, emit_console=False)
    if not bridge.connect():
        err = bridge.last_error or "unknown error"
        return {"error": f"无法打开串口 {port}: {err}", "mode": "live"}

    time_data = []
    temp_data = []
    pwm_data = []
    start = __import__("time").time()
    try:
        while (__import__("time").time() - start) < timeout:
            line = bridge.read_line(timeout=1.0)
            if line is None:
                continue
            parsed = parse_csv_line(str(line).strip())
            if parsed:
                time_data.append(float(parsed.get("timestamp", 0)) / 1000.0)
                temp_data.append(float(parsed.get("input", 0)))
                pwm_data.append(float(parsed.get("pwm", 0)))
    finally:
        bridge.disconnect()

    if not time_data:
        return {"error": f"未在 {timeout}s 内从 {port} 收到有效数据", "mode": "live"}

    result = system_identify(time_data, temp_data, pwm_data)
    if result is None:
        return {"error": "系统辨识未能收敛", "mode": "live", "raw_samples": len(time_data)}

    return {
        "mode": "live",
        "port": port,
        "raw_samples": len(time_data),
        "system_info": _system_info(result),
        "pid_suggestion": _format_pid(extract_initial_pid(result)),
        "message": "请基于以上系统特性，推荐一组合理的初始 PID 参数。",
    }


def run_file(args):
    filepath = args.file
    if not os.path.isfile(filepath):
        return {"error": f"文件不存在: {filepath}", "mode": "file"}

    time_data = []
    temp_data = []
    pwm_data = []
    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            parsed = parse_csv_line(line.strip())
            if parsed:
                time_data.append(float(parsed.get("timestamp", 0)) / 1000.0)
                temp_data.append(float(parsed.get("input", 0)))
                pwm_data.append(float(parsed.get("pwm", 0)))

    if not time_data:
        return {"error": f"文件中无有效 CSV 数据: {filepath}", "mode": "file"}

    result = system_identify(time_data, temp_data, pwm_data)
    if result is None:
        return {"error": "系统辨识未能收敛", "mode": "file", "raw_samples": len(time_data)}

    return {
        "mode": "file",
        "file": filepath,
        "raw_samples": len(time_data),
        "system_info": _system_info(result),
        "pid_suggestion": _format_pid(extract_initial_pid(result)),
        "message": "请基于以上系统特性，推荐一组合理的初始 PID 参数。",
    }


def main():
    parser = argparse.ArgumentParser(description="Codex system identification bridge")
    parser.add_argument("--mode", choices=["demo", "live", "file"], required=True)
    parser.add_argument("--port", help="Serial port for live mode")
    parser.add_argument("--baudrate", type=int, default=115200)
    parser.add_argument("--file", help="CSV file path for file mode")
    parser.add_argument("--timeout", type=float, default=30.0)

    args = parser.parse_args()

    if args.mode == "demo":
        result = run_demo()
    elif args.mode == "live":
        if not args.port:
            parser.error("--port is required for live mode")
        result = run_live(args)
    elif args.mode == "file":
        if not args.file:
            parser.error("--file is required for file mode")
        result = run_file(args)
    else:
        result = {"error": f"unknown mode: {args.mode}"}

    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
