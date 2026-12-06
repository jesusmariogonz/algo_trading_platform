"""EXP-008 (pulso-research-lab) — construcción y congelamiento de P0 y los
4 benchmarks, per PREREGISTRATION.md sección 1 ("Primer entregable del
contrato de implementación").

Reusa el harness ya construido y validado por EXP-003
(research/2026-11-filtros-sizing-adr0033/harness.py) SIN modificarlo:
mismas estrategias/universos/risk_pct por bucket, misma fricción, mismo
filtro cross-sectional de largo_plazo (corrección de EXP-003). No
reimplementa nada del motor de simulación.

Dos series distintas, con dos propósitos distintos (no se confunden):

1. **Curva de periodo completo** (un solo `simulate_bucket` por bucket,
   de la primera a la última fecha con datos, sin ventanas) — para el
   Max Drawdown/CAGR/Sharpe "de cabecera" de P0 y los 4 benchmarks,
   comparables entre sí porque cubren el mismo rango de fechas.
2. **Ventanas rolling idénticas a EXP-003 Capa 1** (5 ventanas, 12m
   train/6m test, paso 4m, vía `harness.rolling_windows` +
   `harness.simulate_bucket`) — para la validación walk-forward de
   EXP-008 (sección "Walk-forward" de PROPUESTA.md), que compara TRAIN
   vs. OOS por ventana. Estas ventanas SE SOLAPAN entre sí (step=4m,
   test=6m) a propósito, igual que en EXP-003: sirven para evaluar
   consistencia entre regímenes, no para stitchear una curva continua.

Salida (JSON, se copian a pulso-research-lab/experiments/EXP-008-
portfolio-architecture/data/, congelados, no se regeneran a mano):
  - baseline_p0_full_period.json: curva diaria de P0 (combinación
    13/10/7) y de cada bucket individual, periodo completo.
  - benchmarks_full_period.json: curvas diarias de SPY, QQQ, 60/40 y
    benchmark_diversificado, mismo periodo.
  - rolling_windows_por_bucket.json: para cada bucket, las 5 ventanas
    (train_start/test_start/test_end) y la curva diaria completa de
    train_start a test_end de cada una (de ahí se derivan TRAIN y OOS
    después, sin volver a simular).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "research" / "2026-11-filtros-sizing-adr0033"))
sys.path.insert(0, str(ROOT))

import harness  # noqa: E402
from src.backtesting.run import load_universe  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent / "output"
OUT_DIR.mkdir(exist_ok=True)

WEIGHTS_P0 = {"largo_plazo": 13 / 30, "mediano_plazo": 10 / 30, "riesgo_alto": 7 / 30}
CAPITAL_TOTAL = 100_000.0  # base arbitraria: el resultado se reporta en % y en Max DD, no en USD absolutos

BENCHMARK_DIVERSIFICADO_WEIGHTS = {"SPY": 0.40, "AGG": 0.30, "GLD": 0.20, "VNQ": 0.10}
SESENTA_CUARENTA_WEIGHTS = {"SPY": 0.60, "AGG": 0.40}


def _bucket_universe(bucket_key: str) -> dict[str, pd.DataFrame]:
    universe = harness.signaled_universe(bucket_key)
    if bucket_key in harness.CROSS_SECTIONAL_FILTER_BUCKETS:
        universe = harness.apply_cross_sectional_filter(universe)
    return universe


def full_period_curve(bucket_key: str, capital: float) -> pd.DataFrame:
    """Curva diaria de equity del bucket completo, de su primera a su
    última fecha con datos, SIN ventanas ni filtro de tamaño (baseline
    exacto de hoy, igual criterio que EXP-003 Capa 1: filter_fn=None)."""
    universe = _bucket_universe(bucket_key)
    all_dates = sorted({d for df in universe.values() for d in df["date"]})
    start, end = all_dates[0], all_dates[-1]
    cfg = harness.BUCKETS[bucket_key]
    sim = harness.simulate_bucket(universe, cfg["risk_pct"], start, end, capital=capital, filter_fn=None)
    return sim.equity_curve


def cagr(curve: pd.DataFrame) -> float:
    dias = (curve["date"].iloc[-1] - curve["date"].iloc[0]).days
    anios = dias / 365.25
    if anios <= 0:
        return float("nan")
    return float((curve["equity"].iloc[-1] / curve["equity"].iloc[0]) ** (1 / anios) - 1)


def max_dd(curve: pd.DataFrame) -> float:
    peak = curve["equity"].cummax()
    dd = (peak - curve["equity"]) / peak
    return float(dd.max())


def sharpe(curve: pd.DataFrame) -> float:
    r = curve["equity"].pct_change().dropna()
    if r.std() == 0 or len(r) < 2:
        return 0.0
    return float(r.mean() / r.std() * np.sqrt(252))


def resumen(curve: pd.DataFrame) -> dict:
    return {
        "fecha_inicio": str(curve["date"].iloc[0].date()),
        "fecha_fin": str(curve["date"].iloc[-1].date()),
        "equity_inicial": round(float(curve["equity"].iloc[0]), 2),
        "equity_final": round(float(curve["equity"].iloc[-1]), 2),
        "cagr_pct": round(cagr(curve) * 100, 3),
        "max_dd_pct": round(max_dd(curve) * 100, 3),
        "sharpe": round(sharpe(curve), 3),
        "n_dias": len(curve),
    }


def serie_para_json(curve: pd.DataFrame) -> list[dict]:
    return [{"date": str(d.date()), "equity": round(float(e), 4)} for d, e in zip(curve["date"], curve["equity"])]


def combinar_p0(curvas: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Suma dólar a dólar las 3 curvas de bucket (cada una ya corrida
    con capital = peso_bucket * CAPITAL_TOTAL), alineadas por fecha con
    forward-fill (cubre huecos puntuales de un bucket en un día donde
    otro sí tiene dato; no debería pasar casi nunca con universos de
    acciones US, pero se declara explícito en vez de asumirlo)."""
    idx = {k: v.set_index("date")["equity"] for k, v in curvas.items()}
    todas_fechas = sorted(set().union(*[set(s.index) for s in idx.values()]))
    df = pd.DataFrame(index=todas_fechas)
    for k, s in idx.items():
        df[k] = s.reindex(todas_fechas).ffill()
    df = df.dropna()  # quita el arranque antes de que las 3 tengan dato
    df["equity"] = df.sum(axis=1)
    return df.reset_index().rename(columns={"index": "date"})[["date", "equity"]]


def benchmark_buy_hold(symbol: str, capital: float) -> pd.DataFrame:
    df = load_universe(symbols=[symbol])[symbol][["date", "close"]].sort_values("date").reset_index(drop=True)
    equity = capital * df["close"] / df["close"].iloc[0]
    return pd.DataFrame({"date": df["date"], "equity": equity})


def benchmark_rebalanceado_diario(pesos: dict[str, float], capital: float) -> pd.DataFrame:
    """Réplica del mecanismo de `benchmark_diversificado` (ADR 0039,
    `_blend_price_series`/`BENCHMARK_DIVERSIFICADO_WEIGHTS` en
    `src/paper_trading/engine.py`): retorno diario del portafolio =
    suma ponderada del retorno diario de cada activo (rebalanceo
    diario implícito), índice compuesto desde `capital`."""
    universo = load_universe(symbols=list(pesos))
    precios = {s: universo[s][["date", "close"]].set_index("date")["close"] for s in pesos}
    todas_fechas = sorted(set.intersection(*[set(s.index) for s in precios.values()]))
    df = pd.DataFrame(index=todas_fechas)
    for s in pesos:
        df[s] = precios[s].reindex(todas_fechas)
    rets = df.pct_change().fillna(0.0)
    ret_port = sum(pesos[s] * rets[s] for s in pesos)
    equity = capital * (1 + ret_port).cumprod()
    return pd.DataFrame({"date": todas_fechas, "equity": equity.values})


def ventanas_rolling_por_bucket() -> dict:
    out = {}
    for bucket_key, cfg in harness.BUCKETS.items():
        universe = _bucket_universe(bucket_key)
        all_dates = sorted({d for df in universe.values() for d in df["date"]})
        end_date = all_dates[-1]
        windows = harness.rolling_windows(end_date, n_windows=5)
        ventanas = []
        for w in windows:
            sim = harness.simulate_bucket(
                universe, cfg["risk_pct"], w["train_start"], w["test_end"], capital=CAPITAL_TOTAL, filter_fn=None,
            )
            m = harness.window_metrics(sim, w["test_start"], w["test_end"])
            m.pop("trades", None)
            ventanas.append({
                "window": w["window"],
                "train_start": str(w["train_start"].date()),
                "test_start": str(w["test_start"].date()),
                "test_end": str(w["test_end"].date()),
                "metricas_oos": m,
                "curva_train_a_test": serie_para_json(sim.equity_curve),
            })
        out[bucket_key] = ventanas
    return out


def main() -> None:
    curvas_bucket = {k: full_period_curve(k, WEIGHTS_P0[k] * CAPITAL_TOTAL) for k in harness.BUCKETS}
    p0 = combinar_p0(curvas_bucket)

    baseline = {
        "capital_total": CAPITAL_TOTAL,
        "pesos": WEIGHTS_P0,
        "friccion_por_lado_pct": harness.FRICCION_POR_LADO * 100,
        "p0": {"resumen": resumen(p0), "serie": serie_para_json(p0)},
        "buckets": {k: {"resumen": resumen(v), "serie": serie_para_json(v)} for k, v in curvas_bucket.items()},
    }
    (OUT_DIR / "baseline_p0_full_period.json").write_text(json.dumps(baseline, indent=2, ensure_ascii=False))

    spy = benchmark_buy_hold("SPY", CAPITAL_TOTAL)
    qqq = benchmark_buy_hold("QQQ", CAPITAL_TOTAL)
    sesenta_cuarenta = benchmark_rebalanceado_diario(SESENTA_CUARENTA_WEIGHTS, CAPITAL_TOTAL)
    diversificado = benchmark_rebalanceado_diario(BENCHMARK_DIVERSIFICADO_WEIGHTS, CAPITAL_TOTAL)

    benchmarks = {
        "spy_buy_hold": {"resumen": resumen(spy), "serie": serie_para_json(spy)},
        "qqq_buy_hold": {"resumen": resumen(qqq), "serie": serie_para_json(qqq)},
        "60_40_spy_agg": {"resumen": resumen(sesenta_cuarenta), "serie": serie_para_json(sesenta_cuarenta)},
        "benchmark_diversificado_40_30_20_10": {"resumen": resumen(diversificado), "serie": serie_para_json(diversificado)},
    }
    (OUT_DIR / "benchmarks_full_period.json").write_text(json.dumps(benchmarks, indent=2, ensure_ascii=False))

    # Los benchmarks (precios puros) tienen historia más larga que P0 (que
    # exige calentamiento de SMA-200 antes de producir señales) — comparar
    # CAGR/Max DD sobre periodos distintos sería inválido. Se recortan y
    # rebasan exactamente al rango de fechas de P0 para la tabla oficial.
    p0_start, p0_end = p0["date"].iloc[0], p0["date"].iloc[-1]

    def recortar_y_rebasar(curve: pd.DataFrame) -> pd.DataFrame:
        seg = curve[(curve["date"] >= p0_start) & (curve["date"] <= p0_end)].reset_index(drop=True)
        seg["equity"] = CAPITAL_TOTAL * seg["equity"] / seg["equity"].iloc[0]
        return seg

    comparables = {
        "rango_comun": {"inicio": str(p0_start.date()), "fin": str(p0_end.date())},
        "p0": resumen(p0),
        "spy_buy_hold": resumen(recortar_y_rebasar(spy)),
        "qqq_buy_hold": resumen(recortar_y_rebasar(qqq)),
        "60_40_spy_agg": resumen(recortar_y_rebasar(sesenta_cuarenta)),
        "benchmark_diversificado_40_30_20_10": resumen(recortar_y_rebasar(diversificado)),
    }
    (OUT_DIR / "comparables_mismo_periodo_que_p0.json").write_text(json.dumps(comparables, indent=2, ensure_ascii=False))
    print("\nCOMPARABLES (mismo periodo que P0):", json.dumps(comparables, indent=2, ensure_ascii=False))

    rolling = ventanas_rolling_por_bucket()
    (OUT_DIR / "rolling_windows_por_bucket.json").write_text(json.dumps(rolling, indent=2, ensure_ascii=False))

    print("P0:", json.dumps(resumen(p0), indent=2, ensure_ascii=False))
    for k, v in curvas_bucket.items():
        print(f"  {k}:", json.dumps(resumen(v), indent=2, ensure_ascii=False))
    for nombre, b in benchmarks.items():
        print(f"{nombre}:", json.dumps(b["resumen"], indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
