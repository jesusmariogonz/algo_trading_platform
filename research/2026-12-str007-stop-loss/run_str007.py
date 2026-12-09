"""STR-007 — corre las 3 estrategias x 5 variantes de stop sobre el
walk-forward de 5 ventanas (ver PREREGISTRATION.md en pulso-research-lab).

python research/2026-12-str007-stop-loss/run_str007.py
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
import signal_variants  # noqa: E402
import stop_simulator  # noqa: E402

# DSR canónico de EXP-009 (prl.stats) — import cross-repo con fallback
# explícito a NO calcular en vez de reinventar una fórmula distinta.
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

VARIANTES = ["sin_stop", "fijo_entrada", "atr_sin_ratchet", "trailing_ratchet", "chandelier"]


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


def _metricas_ventana(sim: stop_simulator.SimResult, test_start: pd.Timestamp, test_end: pd.Timestamp) -> dict:
    """CAGR/MaxDD/Sortino/Calmar del tramo test_start..test_end de un sim
    que ya corrio desde train_start con capital fresco de esa ventana
    (misma simulacion que window_metrics usa para Sharpe -- NO una
    simulacion continua separada; ver nota de la Corrección #3 en
    RESULTADOS.md sobre por que se abandono ese enfoque)."""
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


def _promedio(valores: list[float | None]) -> float | None:
    vals = [v for v in valores if v is not None]
    return round(float(np.mean(vals)), 2) if vals else None


def _universo_para_variante(bucket_key: str, strategy: str, variante: str) -> dict[str, pd.DataFrame]:
    universe = harness.signaled_universe(bucket_key)
    if variante == "sin_stop":
        return signal_variants.universo_sin_stop(universe, strategy)
    return universe


def _stop_mode_de(variante: str) -> str | None:
    return None if variante == "sin_stop" else variante


def _honrar_signal(strategy: str, variante: str) -> bool:
    if strategy == "time_series_momentum":
        return True
    return variante == "sin_stop"


def correr_combinacion(bucket_key: str, variante: str) -> dict:
    cfg = harness.BUCKETS[bucket_key]
    strategy = cfg["strategy"]
    universe = _universo_para_variante(bucket_key, strategy, variante)

    all_dates = sorted({d for df in universe.values() for d in df["date"]})
    end_date = all_dates[-1]
    windows = harness.rolling_windows(end_date, n_windows=5)

    stop_mode = _stop_mode_de(variante)
    honrar = _honrar_signal(strategy, variante)
    k = ATR_MULT[strategy]

    ventanas_resultado = []
    retornos_oos_diarios = []  # para DSR: retornos diarios concatenados de las 5 ventanas OOS
    for w in windows:
        # Cada ventana corre su PROPIA simulación desde train_start con
        # capital fresco de $10,000 (misma metodología que
        # harness.run_walkforward / EXP-003 Capa 1 -- nunca una
        # simulación continua de 2.9 años con un solo pool de capital;
        # ver "Corrección de diseño #3" en RESULTADOS.md sobre por qué).
        sim = stop_simulator.simulate_bucket_stop_variant(
            universe, cfg["risk_pct"], w["train_start"], w["test_end"],
            stop_mode=stop_mode, atr_stop_multiple=k, honrar_signal_menos_uno=honrar,
        )
        m = harness.window_metrics(sim, w["test_start"], w["test_end"])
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

    metricas_full = {
        "cagr_oos_promedio": _promedio([w["cagr"] for w in ventanas_resultado]),
        "max_dd_oos_promedio": _promedio([w["max_dd_pct"] for w in ventanas_resultado]),
        "sortino_oos_promedio": _promedio([w["sortino"] for w in ventanas_resultado]),
        "calmar_oos_promedio": _promedio([w["calmar"] for w in ventanas_resultado]),
        "n_trades_total": sum(w["n_trades"] or 0 for w in ventanas_resultado),
    }

    sharpes = [w["sharpe"] for w in ventanas_resultado if w["sharpe"] is not None]
    ventanas_positivas = sum(1 for s in sharpes if s > 0)
    sharpe_oos_promedio = round(float(np.mean(sharpes)), 2) if sharpes else None

    dsr = None
    if DSR_FN is not None and retornos_oos_diarios:
        serie_oos = pd.concat(retornos_oos_diarios, ignore_index=True)
        dsr_val = DSR_FN(serie_oos, n_trials=12)
        dsr = None if (dsr_val is None or math.isnan(dsr_val)) else round(float(dsr_val), 4)

    return {
        "bucket": bucket_key, "strategy": strategy, "variante": variante,
        "atr_stop_multiple": k,
        "metricas_periodo_completo": metricas_full,
        "ventanas_oos": ventanas_resultado,
        "ventanas_positivas": ventanas_positivas,
        "sharpe_oos_promedio": sharpe_oos_promedio,
        "dsr_n_trials_12": dsr,
    }


def main():
    resultados = []
    for bucket_key in harness.BUCKETS:
        for variante in VARIANTES:
            print(f"--- {bucket_key} / {variante} ---")
            r = correr_combinacion(bucket_key, variante)
            print(f"  Calmar_OOS_prom={r['metricas_periodo_completo']['calmar_oos_promedio']} "
                  f"SharpeOOS_prom={r['sharpe_oos_promedio']} "
                  f"ventanas_pos={r['ventanas_positivas']}/5 DSR={r['dsr_n_trials_12']}")
            resultados.append(r)

    salida = {
        "dsr_fuente": DSR_FUENTE,
        "nota_sizing_sin_stop": (
            "Para la variante 'sin_stop', el tamaño de posición se calcula con un "
            "riesgo nocional por accion = atr_stop_multiple * ATR14 (el mismo k que "
            "usa el stop de producción), SOLO para sizing -- no se usa para cerrar "
            "la posicion. Esto no estaba especificado exactamente en el "
            "PREREGISTRATION.md; se declara aqui en vez de dejarlo implicito."
        ),
        "resultados": resultados,
    }
    out_path = Path(__file__).parent / "resultados.json"
    out_path.write_text(json.dumps(salida, indent=2, ensure_ascii=False, default=str))
    print(f"\nGuardado en {out_path}")


if __name__ == "__main__":
    main()
