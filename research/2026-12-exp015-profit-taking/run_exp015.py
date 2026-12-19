"""EXP-015 — corre las 3 estrategias x 5 variantes de take-profit sobre
el mismo walk-forward de 5 ventanas que STR-007 (ver PREREGISTRATION.md
en pulso-research-lab, experiments/EXP-015-dynamic-profit-taking-engine/).

El Control (stop-loss trailing_ratchet SIN take-profit) NO se vuelve a
correr aquí — se cita tal cual de
research/2026-12-str007-stop-loss/resultados.json (fila "trailing_ratchet"),
por eso este script solo corre las 5 variantes NUEVAS de take-profit
(grid de 15 corridas = 5 variantes x 3 estrategias, para DSR n_trials=15).

python research/2026-12-exp015-profit-taking/run_exp015.py
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "research" / "2026-11-filtros-sizing-adr0033"))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

import harness  # noqa: E402
import profit_taking_simulator as pts  # noqa: E402

DSR_FN = None
DSR_FUENTE = None
try:
    sys.path.insert(0, "/home/user/pulso-research-lab/src")
    from prl.stats import deflated_sharpe_ratio as _dsr  # noqa: E402

    DSR_FN = _dsr
    DSR_FUENTE = "prl.stats.deflated_sharpe_ratio (pulso-research-lab, import cross-repo)"
except Exception as exc:  # noqa: BLE001
    DSR_FUENTE = f"NO DISPONIBLE (import cross-repo falló: {exc})"

ATR_MULT = {
    "trend_following": 2.5,
    "momentum_breakout": 1.75,
    "time_series_momentum": 3.0,
}

VARIANTES = ["fixed_2R", "fixed_3R", "scaled_partial", "hybrid", "momentum_exhaustion"]

STR007_RESULTADOS = ROOT / "research" / "2026-12-str007-stop-loss" / "resultados.json"


def _promedio(valores: list[float | None]) -> float | None:
    vals = [v for v in valores if v is not None]
    return round(float(np.mean(vals)), 2) if vals else None


def _cagr_segmento(seg: pd.DataFrame) -> float | None:
    if len(seg) < 2:
        return None
    dias = (seg["date"].iloc[-1] - seg["date"].iloc[0]).days
    if dias <= 0:
        return None
    total_ret = seg["equity"].iloc[-1] / seg["equity"].iloc[0]
    if total_ret <= 0:
        return None
    return float(total_ret ** (365.25 / dias) - 1) * 100


def _max_dd_segmento(seg: pd.DataFrame) -> float:
    peak = seg["equity"].iloc[0]
    max_dd = 0.0
    for e in seg["equity"]:
        peak = max(peak, e)
        dd = (peak - e) / peak if peak else 0.0
        max_dd = max(max_dd, dd)
    return float(max_dd * 100)


def _sortino_segmento(seg: pd.DataFrame) -> float | None:
    rets = seg["equity"].pct_change().dropna()
    downside = rets[rets < 0]
    if len(downside) == 0 or downside.std() == 0:
        return None
    return float(rets.mean() / downside.std() * np.sqrt(252))


def _calmar_de(cagr: float | None, max_dd: float) -> float | None:
    if cagr is None or max_dd == 0:
        return None
    return float(cagr / max_dd)


def _metricas_ventana(sim: pts.SimResult, test_start: pd.Timestamp, test_end: pd.Timestamp) -> dict:
    curve = sim.equity_curve
    seg = curve[(curve["date"] >= test_start) & (curve["date"] <= test_end)].reset_index(drop=True)
    if len(seg) < 2:
        return {"cagr": None, "max_dd_pct": None, "sortino": None, "calmar": None}
    cagr = _cagr_segmento(seg)
    max_dd = _max_dd_segmento(seg)
    sortino = _sortino_segmento(seg)
    calmar = _calmar_de(cagr, max_dd)
    return {
        "cagr": round(cagr, 2) if cagr is not None else None,
        "max_dd_pct": round(max_dd, 2),
        "sortino": round(sortino, 2) if sortino is not None else None,
        "calmar": round(calmar, 2) if calmar is not None else None,
    }


def _honrar_signal(strategy: str) -> bool:
    # Idéntica convención que STR-007: time_series_momentum SIEMPRE honra
    # su propio signal==-1 (es su único mecanismo de salida "natural" además
    # del stop). Para trend_following/momentum_breakout el signal==-1
    # duplica literalmente la fórmula del stop de producción, así que
    # NO se honra por separado (igual que la variante "trailing_ratchet"
    # de STR-007, que es el Control exacto que EXP-015 extiende).
    return strategy == "time_series_momentum"


def correr_combinacion(bucket_key: str, variante: str) -> dict:
    cfg = harness.BUCKETS[bucket_key]
    strategy = cfg["strategy"]
    universe = harness.signaled_universe(bucket_key)

    all_dates = sorted({d for df in universe.values() for d in df["date"]})
    end_date = all_dates[-1]
    windows = harness.rolling_windows(end_date, n_windows=5)

    honrar = _honrar_signal(strategy)
    k = ATR_MULT[strategy]

    ventanas_resultado = []
    retornos_oos_diarios = []
    trades_oos_todos = []  # para Win Rate / Profit Factor / PnL% promedio (color descriptivo, no cambia el veredicto)
    for w in windows:
        sim = pts.simulate_bucket_profit_taking(
            universe, cfg["risk_pct"], w["train_start"], w["test_end"],
            profit_mode=variante, atr_stop_multiple=k, honrar_signal_menos_uno=honrar,
        )
        m = harness.window_metrics(sim, w["test_start"], w["test_end"])
        trades_oos_todos.extend(m.get("trades", []))
        m.pop("trades", None)
        m.update(_metricas_ventana(sim, w["test_start"], w["test_end"]))
        m["window"] = w["window"]
        m["test_start"] = str(w["test_start"].date())
        m["test_end"] = str(w["test_end"].date())
        ventanas_resultado.append(m)

        seg = sim.equity_curve[
            (sim.equity_curve["date"] >= w["test_start"]) & (sim.equity_curve["date"] <= w["test_end"])
        ]
        if len(seg) > 1:
            retornos_oos_diarios.append(seg["equity"].pct_change().dropna())

    pnls = [t.pnl for t in trades_oos_todos]
    ganancias = [p for p in pnls if p > 0]
    perdidas = [p for p in pnls if p < 0]
    win_rate = round(len(ganancias) / len(pnls) * 100, 1) if pnls else None
    profit_factor = (
        round(sum(ganancias) / abs(sum(perdidas)), 2) if perdidas and sum(perdidas) != 0 else None
    )
    pnl_pct_promedio = (
        round(float(np.mean([t.pnl_pct for t in trades_oos_todos])), 2) if trades_oos_todos else None
    )

    metricas_full = {
        "cagr_oos_promedio": _promedio([w["cagr"] for w in ventanas_resultado]),
        "max_dd_oos_promedio": _promedio([w["max_dd_pct"] for w in ventanas_resultado]),
        "sortino_oos_promedio": _promedio([w["sortino"] for w in ventanas_resultado]),
        "calmar_oos_promedio": _promedio([w["calmar"] for w in ventanas_resultado]),
        "n_trades_total": sum(w["n_trades"] or 0 for w in ventanas_resultado),
        "win_rate_pct": win_rate,
        "profit_factor": profit_factor,
        "pnl_pct_promedio_por_operacion": pnl_pct_promedio,
    }

    sharpes = [w["sharpe"] for w in ventanas_resultado if w["sharpe"] is not None]
    ventanas_positivas = sum(1 for s in sharpes if s > 0)
    sharpe_oos_promedio = round(float(np.mean(sharpes)), 2) if sharpes else None

    dsr = None
    if DSR_FN is not None and retornos_oos_diarios:
        serie_oos = pd.concat(retornos_oos_diarios, ignore_index=True)
        dsr_val = DSR_FN(serie_oos, n_trials=15)
        dsr = None if (dsr_val is None or math.isnan(dsr_val)) else round(float(dsr_val), 4)

    return {
        "bucket": bucket_key, "strategy": strategy, "variante": variante,
        "atr_stop_multiple": k,
        "metricas_periodo_completo": metricas_full,
        "ventanas_oos": ventanas_resultado,
        "ventanas_positivas": ventanas_positivas,
        "sharpe_oos_promedio": sharpe_oos_promedio,
        "dsr_n_trials_15": dsr,
    }


def _cargar_control() -> dict:
    """Control = STR-007 'trailing_ratchet', citado tal cual, sin re-correr."""
    data = json.loads(STR007_RESULTADOS.read_text())
    control_por_bucket = {}
    for r in data["resultados"]:
        if r["variante"] == "trailing_ratchet":
            control_por_bucket[r["bucket"]] = r
    return control_por_bucket


def main():
    control = _cargar_control()
    resultados = []
    for bucket_key in harness.BUCKETS:
        for variante in VARIANTES:
            print(f"--- {bucket_key} / {variante} ---")
            r = correr_combinacion(bucket_key, variante)
            print(f"  Calmar_OOS_prom={r['metricas_periodo_completo']['calmar_oos_promedio']} "
                  f"SharpeOOS_prom={r['sharpe_oos_promedio']} "
                  f"ventanas_pos={r['ventanas_positivas']}/5 DSR={r['dsr_n_trials_15']}")
            resultados.append(r)

    salida = {
        "dsr_fuente": DSR_FUENTE,
        "control_fuente": (
            "research/2026-12-str007-stop-loss/resultados.json, fila "
            "variante='trailing_ratchet' por bucket -- citado tal cual, NO re-corrido."
        ),
        "control_por_bucket": control,
        "resultados": resultados,
    }
    out_path = Path(__file__).parent / "resultados.json"
    out_path.write_text(json.dumps(salida, indent=2, ensure_ascii=False, default=str))
    print(f"\nGuardado en {out_path}")


if __name__ == "__main__":
    main()
