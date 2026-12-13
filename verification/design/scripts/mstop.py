"""Is the macro layer's "points" stop the source's $1,000 stop?"""
import sys
from dataclasses import replace
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from onerule.macro import run_macro
from macro_ablation import RAW, nq_bars

bars = nq_bars()
print("multiplier=1.0 -> stop distance =", 1000/1.0, "points")
print("multiplier=20  -> stop distance =", 1000/20.0, "points  (the source's $1,000 on NQ)")
print("fraction 0.0025 on a 20000 index ->", 0.0025*20000, "points")
print()
for label, spec in [
    ("none                   ", replace(RAW, stop="none")),
    ("points, multiplier=1.0 ", replace(RAW, stop="points", risk_dollars=1000.0, multiplier=1.0)),
    ("points, multiplier=20  ", replace(RAW, stop="points", risk_dollars=1000.0, multiplier=20.0)),
    ("fraction 0.0025        ", replace(RAW, stop="fraction", stop_fraction=0.0025)),
]:
    r = run_macro(bars, spec)
    print(f"{label} trades={r.pnl.size:6d} pnl_points={r.pnl.sum():12,.2f} avg={r.pnl.mean():9.3f} win={(r.pnl>0).mean():.4f}")
