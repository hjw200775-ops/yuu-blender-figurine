#!/usr/bin/env python3
"""Calculate a single-direction, per-side fit budget, never certify fit.

Python standard library only. All coating arguments are dry-film thicknesses.
Unknown manufacturing consumption stays unknown rather than being treated as 0.
Prints JSON; --out optionally also writes a new file without overwriting one.
"""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation, localcontext
import json
import math
from pathlib import Path
import sys


def nonnegative_decimal(raw: str) -> Decimal:
    try:
        value = Decimal(raw)
        approximate = float(value)
    except (InvalidOperation, ValueError, OverflowError) as exc:
        raise argparse.ArgumentTypeError("Use a finite nonnegative number.") from exc
    if not value.is_finite() or value < 0 or not math.isfinite(approximate):
        raise argparse.ArgumentTypeError("Use a finite nonnegative number.")
    if value != 0 and approximate == 0:
        raise argparse.ArgumentTypeError("Number is too small for the JSON numeric output.")
    return value


def sign(value: Decimal) -> str:
    return "positive" if value > 0 else "negative" if value < 0 else "zero"


def number(value: Decimal | None):
    if value is None:
        return None
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Calculated budget is outside the JSON numeric range.")
    return result


def calculate(gap, peg_coating, socket_coating, process_consumption=None):
    values = [gap, peg_coating, socket_coating]
    if process_consumption is not None:
        values.append(process_consumption)
    # Preserve the supplied decimal precision even with mixed units.
    upper = max(value.adjusted() for value in values if value != 0) if any(values) else 0
    lower = min(value.as_tuple().exponent for value in values) - 3
    with localcontext() as context:
        context.prec = max(40, upper - lower + 12)
        total_coating_mm = (peg_coating + socket_coating) / Decimal(1000)
        after_coating = gap - total_coating_mm
        after_process = None if process_consumption is None else after_coating - process_consumption
    return {
        "schema_version": "yuu.fit_budget/1",
        "status": "calculated_not_validated",
        "convention": "Per-side surface separation in one specified direction, not diametral clearance.",
        "inputs": {
            "per_side_gap_mm": number(gap),
            "coating_peg_um": number(peg_coating),
            "coating_socket_um": number(socket_coating),
            "process_consumption_mm": number(process_consumption),
        },
        "results": {
            "total_coating_mm": number(total_coating_mm),
            "after_coating_mm": number(after_coating),
            "after_coating_sign": sign(after_coating),
            "after_process_mm": number(after_process),
            "after_process_sign": None if after_process is None else sign(after_process),
            "exact_decimal_after_coating_mm": str(after_coating),
            "exact_decimal_after_process_mm": None if after_process is None else str(after_process),
        },
        "process_budget_status": "unknown" if process_consumption is None else "user_supplied_not_independently_verified",
        "assumptions": [
            "Use geometry already scaled to the intended manufacturing size.",
            "Both coatings consume the stated surface separation in this direction.",
            "Process consumption, when supplied, is the total conservative allowance in this same direction.",
        ],
        "not_verified": [
            "Actual source geometry or manufacturing scale",
            "Accuracy of supplied coating thickness and process allowance",
            "Surface-distance bound, assembly motion, containment, or collision",
            "Insertion force, friction, distortion, strength, or physical trial fit",
        ],
        "interpretation": "Positive means remaining nominal budget only. Zero leaves no nominal reserve. Negative means the supplied budget is consumed. None is a physical-fit verdict.",
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--per-side-gap-mm", required=True, type=nonnegative_decimal)
    parser.add_argument("--coating-peg-um", required=True, type=nonnegative_decimal)
    parser.add_argument("--coating-socket-um", required=True, type=nonnegative_decimal)
    parser.add_argument("--process-consumption-mm", type=nonnegative_decimal, default=None)
    parser.add_argument("--out", type=Path, help="Optional new JSON path. Parent must exist. Existing paths are refused.")
    args = parser.parse_args(argv)
    try:
        report = calculate(args.per_side_gap_mm, args.coating_peg_um, args.coating_socket_um, args.process_consumption_mm)
        content = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        if args.out is not None:
            # Exclusive creation also refuses symlinks, directories and hardlinks.
            with args.out.expanduser().open("x", encoding="utf-8") as stream:
                stream.write(content)
        sys.stdout.write(content)
        return 0
    except (OSError, ValueError, ArithmeticError) as exc:
        sys.stderr.write(f"Fit budget failed: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
