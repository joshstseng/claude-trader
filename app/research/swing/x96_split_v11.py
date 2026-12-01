"""Bumi + Swing v1.1 sharing capital, 75/25 vs 50/50 (asked 2026-12-01). Same account model as x72_accounts.py.

Bumi compounds on its Alpaca account (reference backtest, run #77 rules). Swing trades whole MNQ contracts on
Nasdaq-100 index prices, sized from a fixed reference amount (the total, as planned), $0.75 fee + 1 tick slippage a side.
At each month end, cash moves so the futures account is back at its target. Transfer delay, taxes and T-bill interest
on futures cash are ignored. Also shown: Swing on QQQ shares at Alpaca (no contract rounding), and QQQ buy and hold.
"""
import numpy as np
import pandas as pd

from app.backtest.bumi import run as bumi_run
from app.research.swing.intraday import load, sharpe
from app.research.swing.v1x import bands
from app.research.swing.x24_real import nsx
from app.research.swing.x81_pd_audit import sim

bm, br = bumi_run(True)
BUMI = pd.Series(br.equity, index=pd.to_datetime(bm.dates)).pct_change().dropna()
N = nsx(); UN, DN = bands(N)
Q = load("QQQ"); UQ, DQ = bands(Q)
CACHE = {}


def swing(kind, size, early):
    """Swing's daily $ P&L: kind "mnq" (whole contracts) or "qqq" (shares, no rounding)."""
    key = (kind, size, early)
    if key not in CACHE:
        s, U, D = (N, UN, DN) if kind == "mnq" else (Q, UQ, DQ)
        a, z = 14, len(s.days)
        r = sim(s, U, D, a, z, early=early, capital=size if kind == "mnq" else None)[0] * size
        CACHE[key] = pd.Series(r, index=s.days)
    return CACHE[key]


def account(A, Z, total, fut, size=0, kind="mnq", early=True):
    bu = BUMI.loc[A:Z]
    p = swing(kind, size, early).reindex(bu.index).fillna(0.) if fut else pd.Series(0., index=bu.index)
    B, F = total - fut, float(fut); eq = []
    for d, r, pnl in zip(bu.index, bu.to_numpy(), p.to_numpy()):
        B *= 1 + r; F += pnl; eq.append(B + F)
        nx = bu.index.searchsorted(d) + 1
        if fut and (nx == len(bu) or bu.index[nx].month != d.month):
            x = fut - F; B -= x; F = fut
    e = pd.Series(eq, index=bu.index)
    return e


def qqq_hold(A, Z, total):
    c = pd.Series(Q.c[:, 77], index=Q.days).loc[A:Z]
    return total * c / c.iloc[0]


def stats(e, total):
    rt = e.pct_change().fillna(e.iloc[0] / total - 1)
    yrs = len(e) / 252
    return dict(end=e.iloc[-1], cagr=(e.iloc[-1] / total) ** (1 / yrs) - 1, sharpe=sharpe(rt), dd=(e / e.cummax() - 1).min(),
                worst_day=rt.min(), years={y: v for y, v in (e.groupby(e.index.year).last() /
                                                              pd.concat([pd.Series([total]), e.groupby(e.index.year).last()]).shift(1).dropna().values - 1).items()})


PLANS = [
    ("QQQ buy and hold", None),
    ("All Bumi", dict(fut=0)),
    ("75/25, Swing v1 (MNQ)", dict(fut=25000, size=100000, early=False)),
    ("75/25, Swing v1.1 (MNQ)", dict(fut=25000, size=100000)),
    ("50/50, Swing v1.1 (MNQ)", dict(fut=50000, size=100000)),
    ("50/50, Swing v1.1 (MNQ) sized $150k", dict(fut=50000, size=150000)),
    ("75/25, Swing v1.1 (QQQ shares)", dict(fut=25000, size=100000, kind="qqq")),
    ("50/50, Swing v1.1 (QQQ shares)", dict(fut=50000, size=100000, kind="qqq")),
]

if __name__ == "__main__":
    T = 100000
    first_mnq = N.days[14]
    for A, Z in (("2020-01-02", "2026-10-30"), ("2023-01-03", "2026-10-30"), (str(max(first_mnq, pd.Timestamp("2016-01-04")).date()), "2026-10-30")):
        print(f"\n{A} to {Z}, $100k total")
        print(f"  {'plan':<38}{'end $':>10}{'%/yr':>7}{'Sharpe':>8}{'drop%':>7}{'worst day%':>11}")
        for lab, kw in PLANS:
            e = qqq_hold(A, Z, T) if kw is None else account(A, Z, T, **kw)
            m = stats(e, T)
            print(f"  {lab:<38}{m['end']:10,.0f}{m['cagr']*100:7.1f}{m['sharpe']:8.2f}{m['dd']*100:7.1f}{m['worst_day']*100:11.2f}")
    A, Z = "2020-01-02", "2026-10-30"
    print("\nYear by year, 2020 to Oct 2026 (%)")
    rows = {lab: stats(qqq_hold(A, Z, T) if kw is None else account(A, Z, T, **kw), T)["years"] for lab, kw in PLANS[:5]}
    print(f"  {'year':<6}" + "".join(f"{lab[:22]:>24}" for lab in rows))
    for y in sorted(next(iter(rows.values()))):
        print(f"  {y:<6}" + "".join(f"{rows[lab][y]*100:24.1f}" for lab in rows))
    p = swing("mnq", 100000, True).loc[A:Z]; b = BUMI.loc[A:Z]
    print(f"\nCorrelation of daily returns, Bumi vs Swing v1.1 (MNQ): {np.corrcoef(b.reindex(p.index).fillna(0), p / 100000)[0, 1]:.2f}")
    print(f"Swing v1.1 MNQ at $100k alone, 2020-Oct 2026: {p.sum()/len(p)*252/1000:.1f}%/yr, Sharpe {sharpe(p):.2f}, worst day ${p.min():,.0f}, "
          f"worst drawdown ${(p.cumsum() - p.cumsum().cummax()).min():,.0f}")
