#!/usr/bin/env python3
"""Codex environment check — verify PID tuner runtime dependencies.

Usage:
  python doctor.py
  python doctor.py --json
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import platform
import sys


def _check_python():
    v = sys.version_info
    return ("PASS" if v >= (3, 8) else "FAIL",
            f"{v.major}.{v.minor}.{v.micro}")


def _check_module(name, import_name=None):
    try:
        importlib.import_module(import_name or name)
        return "PASS", f"{name} available"
    except ImportError:
        return "FAIL", f"{name} not installed"


def _check_serial():
    try:
        import serial.tools.list_ports
        ports = list(serial.tools.list_ports.comports())
        names = [p.device for p in ports]
        if names:
            return "PASS", f"ports: {', '.join(names)}"
        return "WARN", "no serial ports detected"
    except Exception as e:
        return "FAIL", str(e)


def _check_source():
    _here = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(_here, "llm-pid-tuner-2.4.7", "sim", "model.py")
    if os.path.isfile(src):
        return "PASS", "tool source present"
    return "FAIL", f"not found: {src}"


def run_checks():
    results = []

    s, m = _check_python()
    results.append({"name": "Python", "status": s, "message": m, "detail": platform.python_version()})

    s, m = _check_module("pyserial", "serial")
    results.append({"name": "pyserial", "status": s, "message": m, "detail": ""})

    s, m = _check_module("numpy")
    results.append({"name": "numpy", "status": s, "message": m, "detail": ""})

    s, m = _check_serial()
    results.append({"name": "serial_ports", "status": s, "message": m, "detail": ""})

    s, m = _check_source()
    results.append({"name": "source_bundle", "status": s, "message": m, "detail": ""})

    return results


def summarize(results):
    fail = sum(1 for r in results if r["status"] == "FAIL")
    warn = sum(1 for r in results if r["status"] == "WARN")
    if fail:
        return f"{fail} check(s) FAILED, {warn} WARNING(s)"
    if warn:
        return f"All checks passed ({warn} warning(s))"
    return "All checks passed"


def main():
    parser = argparse.ArgumentParser(description="Codex environment doctor")
    parser.add_argument("--json", action="store_true", help="Output JSON only")
    args = parser.parse_args()

    results = run_checks()

    if args.json:
        print(json.dumps({"summary": summarize(results), "checks": results},
                         indent=2, ensure_ascii=False))
    else:
        print("=" * 50)
        print("  LLM PID Tuner — Environment Check")
        print("=" * 50)
        for r in results:
            icon = "OK" if r["status"] == "PASS" else ("??" if r["status"] == "WARN" else "XX")
            print(f"  [{icon}] {r['name']}: {r['message']}")
        print("-" * 50)
        print(f"  Result: {summarize(results)}")


if __name__ == "__main__":
    main()
