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
from src.strategies.mean_reversion_rsi2 import MeanReversionRSI2Params, generate_signals as mean_reversion_signals  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent / "output"
OUT_DIR.mkdir(exist_ok=True)

WEIGHTS_P0 = {"largo_plazo": 13 / 30, "mediano_plazo": 10 / 30, "riesgo_alto": 7 / 30}
CAPITAL_TOTAL = 100_000.0  # base arbitraria: el resultado se reporta en % y en Max DD, no en USD absolutos

BENCHMARK_DIVERSIFICADO_WEIGHTS = {"SPY": 0.40, "AGG": 0.30, "GLD": 0.20, "VNQ": 0.10}
SESENTA_CUARENTA_WEIGHTS = {"SPY": 0.60, "AGG": 0.40}

# Candidatas A-D de EXP-008 (inventario de PREREGISTRATION.md sección 2).
# A/B/C son los 3 buckets de producción (mismo universo/risk_pct/estrategia
# de siempre, solo renombrados A-C para la grilla). D (mean_reversion_rsi2)
# NO está en harness.BUCKETS ni en STRATEGIES de run.py (se revirtió de
# producción, ADR 0026/0027) — se agrega aquí con su universo y risk_pct
# documentados en ADR 0019 (universo = config/universe_mean_reversion.txt,
# unión de mediano_plazo+riesgo_alto; risk_pct = 2%, igual que largo/mediano
# plazo). Ninguna de las 4 usa el filtro cross-sectional salvo A
# (largo_plazo), igual que en producción/EXP-003.
CANDIDATAS = {
    "A_time_series_momentum": {"universe_file": "config/universe_largo_plazo.txt", "risk_pct": 0.02, "signal_fn": None, "cross_sectional": True, "bucket_harness": "largo_plazo"},
    "B_trend_following": {"universe_file": "config/universe.txt", "risk_pct": 0.02, "signal_fn": None, "cross_sectional": False, "bucket_harness": "mediano_plazo"},
    "C_momentum_breakout": {"universe_file": "config/universe_riesgo_alto.txt", "risk_pct": 0.05, "signal_fn": None, "cross_sectional": False, "bucket_harness": "riesgo_alto"},
    "D_mean_reversion_rsi2": {"universe_file": "config/universe_mean_reversion.txt", "risk_pct": 0.02, "signal_fn": lambda df: mean_reversion_signals(df, MeanReversionRSI2Params()), "cross_sectional": False, "bucket_harness": None},
}


def _candidata_universe(nombre: str) -> dict[str, pd.DataFrame]:
    cfg = CANDIDATAS[nombre]
    if cfg["bucket_harness"] is not None:
        # A/B/C: exactamente el mismo camino que usa EXP-003 (harness.py),
        # sin reimplementar nada.
        universe = harness.signaled_universe(cfg["bucket_harness"])
        if cfg["cross_sectional"]:
            universe = harness.apply_cross_sectional_filter(universe)
        return universe
    # D: mismo patrón que harness.signaled_universe, pero con
    # generate_signals de mean_reversion_rsi2 (no registrada en
    # src.backtesting.run.STRATEGIES).
    symbols = harness.read_universe_file(Path(cfg["universe_file"]))
    universe_cruda = load_universe(symbols=symbols)
    out = {}
    for symbol, df in universe_cruda.items():
        try:
            sdf = cfg["signal_fn"](df)
        except (ValueError, KeyError):
            continue
        sdf = sdf.dropna(subset=["sma_200", "atr_14"]).reset_index(drop=True)
        if not sdf.empty:
            out[symbol] = sdf
    return out


def full_period_curve(nombre: str, capital: float) -> pd.DataFrame:
    """Curva diaria de equity de la candidata completa, de su primera a su
    última fecha con datos, SIN ventanas ni filtro de tamaño (baseline
    exacto de hoy para A-C, igual criterio que EXP-003 Capa 1:
    filter_fn=None; para D, su único modo — nunca estuvo en producción
    con un filtro de tamaño activo)."""
    universe = _candidata_universe(nombre)
    all_dates = sorted({d for df in universe.values() for d in df["date"]})
    start, end = all_dates[0], all_dates[-1]
    risk_pct = CANDIDATAS[nombre]["risk_pct"]
    sim = harness.simulate_bucket(universe, risk_pct, start, end, capital=capital, filter_fn=None)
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


def ventanas_rolling_por_candidata() -> dict:
    """Para las 4 candidatas A-D (no solo los 3 buckets de producción):
    necesarias para que el módulo `backtest` de EXP-008 pueda evaluar
    CUALQUIER combinación de pesos de la grilla, no solo P0."""
    out = {}
    for nombre, cfg in CANDIDATAS.items():
        universe = _candidata_universe(nombre)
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
        out[nombre] = ventanas
    return out


def main() -> None:
    # P0 (baseline de producción): SOLO A/B/C al peso 13/10/7 — D nunca
    # estuvo en producción y no es parte de P0, solo candidata de la grilla.
    mapa_p0 = {"A_time_series_momentum": "largo_plazo", "B_trend_following": "mediano_plazo", "C_momentum_breakout": "riesgo_alto"}
    curvas_candidatas = {nombre: full_period_curve(nombre, CAPITAL_TOTAL) for nombre in CANDIDATAS}
    curvas_bucket_p0 = {bucket: full_period_curve(nombre, WEIGHTS_P0[bucket] * CAPITAL_TOTAL) for nombre, bucket in mapa_p0.items()}
    p0 = combinar_p0(curvas_bucket_p0)

    baseline = {
        "capital_total": CAPITAL_TOTAL,
        "pesos": WEIGHTS_P0,
        "friccion_por_lado_pct": harness.FRICCION_POR_LADO * 100,
        "p0": {"resumen": resumen(p0), "serie": serie_para_json(p0)},
        "buckets": {k: {"resumen": resumen(v), "serie": serie_para_json(v)} for k, v in curvas_bucket_p0.items()},
        "candidatas_a_d_capital_pleno": {
            # Curva de cada candidata A-D con CAPITAL_TOTAL completo (no
            # a su fracción de P0) — de aquí el módulo `adapters` deriva
            # el RETORNO diario de cada una (independiente del capital),
            # para recombinarlas a cualquier peso de la grilla.
            nombre: {"resumen": resumen(v), "serie": serie_para_json(v)} for nombre, v in curvas_candidatas.items()
        },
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

    rolling = ventanas_rolling_por_candidata()
    (OUT_DIR / "rolling_windows_por_candidata.json").write_text(json.dumps(rolling, indent=2, ensure_ascii=False))

    print("P0:", json.dumps(resumen(p0), indent=2, ensure_ascii=False))
    for k, v in curvas_bucket_p0.items():
        print(f"  {k}:", json.dumps(resumen(v), indent=2, ensure_ascii=False))
    print("\nCandidatas A-D (capital pleno, no fracción de P0):")
    for nombre, v in curvas_candidatas.items():
        print(f"  {nombre}:", json.dumps(resumen(v), indent=2, ensure_ascii=False))
    for nombre, b in benchmarks.items():
        print(f"{nombre}:", json.dumps(b["resumen"], indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
