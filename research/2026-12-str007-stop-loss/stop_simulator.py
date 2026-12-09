"""STR-007 — simulador de bucket generalizado por mecanismo de stop.

Copia la ESTRUCTURA de `simulate_bucket` del harness de ADR 0033
(research/2026-11-filtros-sizing-adr0033/harness.py) pero generaliza el
bloque de salidas para soportar distintos mecanismos de stop. NO
modifica ni importa ese harness para la simulación (sí reusa
`FRICCION_POR_LADO`, `rolling_windows`, `window_metrics` del módulo
original vía import, porque esas 3 piezas no cambian con el mecanismo
de stop). Cero cambios a `src/paper_trading/engine.py`, `live_engine.py`
ni `src/strategies/*.py`.

Mecanismos de stop (`stop_mode`):
  - "fijo_entrada"     : stop = close_entrada - k*ATR14_entrada, nunca se recalcula.
  - "atr_sin_ratchet"  : stop = close_hoy - k*ATR14_hoy, puede subir o bajar.
  - "trailing_ratchet" : stop = max(stop_ayer, close_hoy - k*ATR14_hoy). Replica
                         el mecanismo de producción (ADR 0007).
  - "chandelier"       : stop = max(close) desde la entrada - k*ATR14_hoy.
  - None                : sin stop de precio — la posición nunca se cierra por
                         precio, solo por `signal==-1` (que, para esta variante,
                         ya viene recalculado como reversión de entry_condition
                         para trend_following/momentum_breakout, o como
                         return_252d<=0 sin cambios para time_series_momentum).

`honrar_signal_menos_uno`: si True, la posición también se cierra cuando
`row["signal"]==-1`, independientemente del stop. Debe ser True SIEMPRE
para time_series_momentum (su señal de salida es independiente del stop)
y para la variante "sin stop" de las otras 2 estrategias (ahí signal==-1
ES la única señal de salida). Debe ser False para trend_following y
momentum_breakout en las variantes 2/3/4/5 — ver "Corrección de diseño #2"
en PREREGISTRATION.md: su columna signal==-1 original ES la fórmula de
stop de producción (trailing) duplicada, así que honrarla ahí
contaminaría el experimento con el mecanismo que se quiere aislar.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "research" / "2026-11-filtros-sizing-adr0033"))
sys.path.insert(0, str(ROOT))

import harness  # noqa: E402 - reusa FRICCION_POR_LADO, rolling_windows, window_metrics

FRICCION_POR_LADO = harness.FRICCION_POR_LADO

STOP_MODES = {"fijo_entrada", "atr_sin_ratchet", "trailing_ratchet", "chandelier", None}


@dataclass
class Trade:
    symbol: str
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    shares: float
    pnl: float
    pnl_pct: float
    exit_reason: str


@dataclass
class SimResult:
    equity_curve: pd.DataFrame
    trades: list[Trade] = field(default_factory=list)


def _stop_inicial(stop_mode: str | None, close: float, atr: float, k: float) -> float:
    if stop_mode is None:
        return float("-inf")  # nunca se toca por precio
    return close - k * atr


def _stop_actualizado(stop_mode: str | None, pos: dict, close_hoy: float, atr_hoy: float, k: float) -> float:
    if stop_mode is None:
        return float("-inf")
    if stop_mode == "fijo_entrada":
        return pos["stop_price"]
    if stop_mode == "atr_sin_ratchet":
        return close_hoy - k * atr_hoy
    if stop_mode == "trailing_ratchet":
        return max(pos["stop_price"], close_hoy - k * atr_hoy)
    if stop_mode == "chandelier":
        pos["max_close_desde_entrada"] = max(pos["max_close_desde_entrada"], close_hoy)
        return pos["max_close_desde_entrada"] - k * atr_hoy
    raise ValueError(f"stop_mode desconocido: {stop_mode}")


def simulate_bucket_stop_variant(
    universe: dict[str, pd.DataFrame],
    risk_pct: float,
    start: pd.Timestamp,
    end: pd.Timestamp,
    stop_mode: str | None,
    atr_stop_multiple: float,
    honrar_signal_menos_uno: bool,
    capital: float = 10_000.0,
) -> SimResult:
    if stop_mode not in STOP_MODES:
        raise ValueError(f"stop_mode inválido: {stop_mode}")

    idx = {s: df.set_index("date") for s, df in universe.items()}
    all_dates = sorted({d for df in idx.values() for d in df.index if start <= d <= end})

    cash = capital
    open_positions: dict[str, dict] = {}
    trades: list[Trade] = []
    equity_rows = []

    for today in all_dates:
        # --- 1. salidas ---
        for symbol in list(open_positions):
            if symbol not in idx or today not in idx[symbol].index:
                continue
            row = idx[symbol].loc[today]
            pos = open_positions[symbol]
            close = float(row["close"])
            atr = float(row["atr_14"])

            pos["stop_price"] = _stop_actualizado(stop_mode, pos, close, atr, atr_stop_multiple)
            stop_hit = stop_mode is not None and close <= pos["stop_price"]
            signal_exit = honrar_signal_menos_uno and int(row["signal"]) == -1

            if stop_hit or signal_exit:
                exit_price = pos["stop_price"] if stop_hit else close
                proceeds = exit_price * pos["shares"] * (1 - FRICCION_POR_LADO)
                cost_entrada = pos["entry_price"] * pos["shares"]
                cash += proceeds
                trades.append(Trade(
                    symbol=symbol, entry_date=pos["entry_date"], exit_date=str(today.date()),
                    entry_price=pos["entry_price"], exit_price=exit_price, shares=pos["shares"],
                    pnl=proceeds - cost_entrada, pnl_pct=(proceeds / cost_entrada - 1) * 100,
                    exit_reason="stop" if stop_hit else "signal",
                ))
                del open_positions[symbol]

        valor_posiciones = sum(
            float(idx[s].loc[today]["close"]) * p["shares"]
            for s, p in open_positions.items() if today in idx[s].index
        )
        equity_now = cash + valor_posiciones

        # --- 2. entradas nuevas ---
        for symbol, df in idx.items():
            if symbol in open_positions or today not in df.index:
                continue
            row = df.loc[today]
            if int(row["signal"]) != 1:
                continue
            close = float(row["close"])
            atr = float(row["atr_14"])
            stop_price = _stop_inicial(stop_mode, close, atr, atr_stop_multiple)
            risk_per_share = close - stop_price
            if stop_mode is not None and risk_per_share <= 0:
                continue
            if stop_mode is None:
                # Sin stop de precio: sizing por un riesgo nocional igual al que
                # usaría el stop ATR de producción (mismo k), solo para decidir
                # el tamaño de posición — no se usa para cerrar la posición.
                risk_per_share = atr_stop_multiple * atr
                if risk_per_share <= 0:
                    continue
            risk_amount = equity_now * risk_pct
            shares = int(risk_amount // risk_per_share)
            if shares < 1:
                continue
            entry_price = close * (1 + FRICCION_POR_LADO)
            cost = shares * entry_price
            if cost > cash:
                continue
            cash -= cost
            open_positions[symbol] = {
                "entry_date": str(today.date()), "entry_price": entry_price,
                "stop_price": stop_price, "shares": shares,
                "max_close_desde_entrada": close,
            }

        valor_posiciones = sum(
            float(idx[s].loc[today]["close"]) * p["shares"]
            for s, p in open_positions.items() if today in idx[s].index
        )
        equity_rows.append({"date": today, "equity": cash + valor_posiciones})

    return SimResult(equity_curve=pd.DataFrame(equity_rows), trades=trades)
