"""STR-007 — recalcula `signal` para la variante "sin stop de precio".

Para `trend_following` y `momentum_breakout`, la columna `signal` de
producción pone `signal=-1` exactamente cuando `close < stop_price.shift(1)`
(la salida ES el stop). Para aislar el efecto del stop, la variante
"sin stop de precio" necesita una señal de salida independiente del
precio: aquí se usa la reversión de `entry_condition` (de verdadera a
falsa) — exactamente la misma condición de entrada de cada estrategia,
reconstruida tal cual del archivo original, SIN modificar
`src/strategies/*.py`.

`time_series_momentum` ya tiene una salida independiente del precio
(`return_252d<=0`) — no necesita nada de este módulo, se reusa
`harness.signaled_universe` directamente.
"""

from __future__ import annotations

import pandas as pd


def entry_condition_trend_following(df: pd.DataFrame) -> pd.Series:
    """Copia textual de la condición de entrada de
    src/strategies/trend_following.py (NO modificado)."""
    price_above_sma50 = df["close"] > df["sma_50"]
    sma_alignment = (df["sma_50"] > df["sma_150"]) & (df["sma_150"] > df["sma_200"])
    sma200_rising = df["sma_200_slope_20d"] > 0
    volume_ok = df["volume"] >= df["vol_avg_20"]
    return price_above_sma50 & sma_alignment & sma200_rising & volume_ok


def entry_condition_momentum_breakout(df: pd.DataFrame) -> pd.Series:
    """Copia textual de la condición de entrada de
    src/strategies/momentum_breakout.py (NO modificado). breakout_window=20
    (valor por defecto de producción)."""
    breakout = df["close"] > df["high_20"]
    volume_confirmed = df["volume_relative"] >= 1.5
    relative_strength_ok = df["relative_strength_63"] > 1.0
    volatility_contracted = df["atr_contraction_20d"] <= 1.0
    return breakout & volume_confirmed & relative_strength_ok & volatility_contracted


ENTRY_CONDITION_FN = {
    "trend_following": entry_condition_trend_following,
    "momentum_breakout": entry_condition_momentum_breakout,
}


def universo_sin_stop(universe: dict[str, pd.DataFrame], strategy: str) -> dict[str, pd.DataFrame]:
    """Devuelve una copia del universo con `signal` recalculado para la
    variante "sin stop de precio": signal=1 en entry_condition, signal=-1
    cuando entry_condition pasa de True a False (reversión), 0 en el resto.
    `stop_price` se conserva en la columna (no se usa para decidir salidas
    en esta variante, pero se deja por compatibilidad de esquema).

    Para `time_series_momentum`, devuelve el universo SIN CAMBIOS (su
    signal==-1 ya es independiente del stop).
    """
    if strategy == "time_series_momentum":
        return universe

    fn = ENTRY_CONDITION_FN[strategy]
    out = {}
    for symbol, df in universe.items():
        df = df.copy().reset_index(drop=True)
        entry = fn(df)
        was_in = entry.shift(1).fillna(False)
        exit_signal = was_in & (~entry)

        df["signal"] = 0
        df.loc[entry, "signal"] = 1
        df.loc[exit_signal, "signal"] = -1
        out[symbol] = df
    return out
