"""EXP-015 — simulador de bucket con mecanismos de TAKE-PROFIT, sobre
el stop-loss de producción ya existente (ver PREREGISTRATION.md en
pulso-research-lab, experiments/EXP-015-dynamic-profit-taking-engine/).

Extiende el PATRÓN de `research/2026-12-str007-stop-loss/stop_simulator.py`
(mismo `harness` reusado: `FRICCION_POR_LADO`, `rolling_windows`,
`window_metrics`) pero el stop-loss SIEMPRE es `trailing_ratchet` (el
mecanismo de producción, sin tocar) — lo que cambia es el mecanismo de
TAKE-PROFIT que se agrega ENCIMA. Cero cambios a
`src/paper_trading/engine.py`, `live_engine.py`, `src/strategies/*.py`
ni a ningún archivo de STR-007 (import, no copia).

Extensión real sobre `stop_simulator.py`: las posiciones ahora trackean
tamaño FRACCIONAL (`shares` baja en 2 pasos para las variantes
parciales), no solo abierto/cerrado binario.

Modos de take-profit (`profit_mode`), R = riesgo inicial de la entrada
(= `atr_stop_multiple * ATR14` al momento de entrar, idéntico al
`risk_per_share` que ya usa el sizing de `stop_simulator.py`):

  - "fixed_2R" / "fixed_3R" : vende 100% la primera vez que
    `close >= entry_price + mult*R`. El stop-loss (trailing_ratchet)
    sigue activo sin cambios durante toda la vida de la posición —
    el take-profit es un gatillo de salida ADICIONAL, no un reemplazo.
  - "scaled_partial" : vende 33% al +1R y en ESE MOMENTO fija el stop
    en breakeven (precio de entrada) de forma PLANA (deja de usar
    trailing desde ahí); vende otro 33% al +2R; el tercio restante
    sale solo si el precio cae al breakeven (o por `signal==-1` donde
    aplique).
  - "hybrid" : vende 33% al +1R, fija el stop en breakeven, y DESDE AHÍ
    el resto usa el trailing ATR normal (mismo `k`, ratchet: nunca baja)
    — a diferencia de "scaled_partial", el stop SIGUE subiendo después
    del breakeven, solo que ahora nunca por debajo del breakeven.
  - "momentum_exhaustion" : vende 100% cuando se confirma la secuencia
    completa (nunca un solo cruce puntual de RSI>70):
      (a) un máximo local de RSI14 por encima de 70 (peak_t: rsi[t-1]
          > rsi[t-2] y rsi[t-1] > rsi[t], confirmado con 1 día de
          rezago — SIN look-ahead: se confirma el día t usando el
          precio/rsi de t-2..t, nunca de t+1),
      (b) ese pico de RSI es MENOR que el pico anterior registrado de
          esa misma posición, Y el precio en este pico es MAYOR que el
          precio del pico anterior (divergencia bajista real),
      (c) volumen relativo (`volume_relative`) en la vela del pico
          divergente < 0.8,
      (d) confirmación: RSI14 cruza de vuelta por debajo de 70 en un
          día posterior — AHÍ se ejecuta la venta (al close de ese día).
    El stop-loss trailing_ratchet sigue activo sin cambios en paralelo.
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

PROFIT_MODES = {"fixed_2R", "fixed_3R", "scaled_partial", "momentum_exhaustion", "hybrid"}
FRACCION_PARCIAL = 1.0 / 3.0  # "33%" del PREREGISTRATION.md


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
    exit_reason: str  # "stop" | "take_profit_fixed" | "take_profit_partial_1R" |
                       # "take_profit_partial_2R" | "momentum_exhaustion" | "signal"


@dataclass
class SimResult:
    equity_curve: pd.DataFrame
    trades: list[Trade] = field(default_factory=list)


def _trailing_ratchet(stop_actual: float, close_hoy: float, atr_hoy: float, k: float) -> float:
    return max(stop_actual, close_hoy - k * atr_hoy)


def _nueva_posicion(today, entry_price: float, stop_inicial: float, shares: int) -> dict:
    return {
        "entry_date": str(today.date()),
        "entry_price": entry_price,
        "stop_price": stop_inicial,
        "R": entry_price - stop_inicial,
        "shares_originales": shares,
        "shares": shares,
        "lotes_vendidos": 0,  # 0, 1 (ya se vendió el de 1R) o 2 (ya se vendió el de 2R)
        "breakeven_activo": False,
        # Estado de divergencia RSI, solo usado por momentum_exhaustion.
        "rsi_hist": [],  # últimos 3 valores de rsi_14, más reciente al final
        "vol_rel_hist": [],  # idem, volume_relative
        "precio_hist": [],  # idem, close
        "ultimo_pico_confirmado": None,  # (rsi, precio) del último pico >70 confirmado
        "divergencia_confirmada": False,
    }


def _fraccion_a_vender(pos: dict) -> int:
    """Entero de acciones correspondiente a FRACCION_PARCIAL de las
    acciones ORIGINALES de la posición (no de las que quedan)."""
    return int(round(pos["shares_originales"] * FRACCION_PARCIAL))


def _ejecutar_venta(
    cash: float, trades: list[Trade], symbol: str, pos: dict, today, exit_price: float,
    shares_a_vender: int, reason: str,
) -> float:
    shares_a_vender = min(shares_a_vender, pos["shares"])
    if shares_a_vender <= 0:
        return cash
    proceeds = exit_price * shares_a_vender * (1 - FRICCION_POR_LADO)
    cost_entrada = pos["entry_price"] * shares_a_vender
    cash += proceeds
    trades.append(Trade(
        symbol=symbol, entry_date=pos["entry_date"], exit_date=str(today.date()),
        entry_price=pos["entry_price"], exit_price=exit_price, shares=shares_a_vender,
        pnl=proceeds - cost_entrada, pnl_pct=(proceeds / cost_entrada - 1) * 100,
        exit_reason=reason,
    ))
    pos["shares"] -= shares_a_vender
    return cash


def _detectar_pico_rsi_confirmado(pos: dict) -> tuple[float, float, float] | None:
    """Con el historial de 3 valores ya actualizado (rsi_hist[-3:-1:-2]
    = [t-2, t-1, t]), ¿fue t-1 un pico local de RSI por encima de 70?
    Confirmado sin look-ahead: se decide HOY (t) sobre AYER (t-1), nunca
    sobre el futuro. Devuelve (rsi_pico, precio_pico, vol_rel_pico) o None."""
    if len(pos["rsi_hist"]) < 3:
        return None
    rsi_t2, rsi_t1, rsi_t = pos["rsi_hist"][-3], pos["rsi_hist"][-2], pos["rsi_hist"][-1]
    if rsi_t1 > 70 and rsi_t1 > rsi_t2 and rsi_t1 > rsi_t:
        return (rsi_t1, pos["precio_hist"][-2], pos["vol_rel_hist"][-2])
    return None


def _actualizar_estado_momentum(pos: dict, rsi_hoy: float, precio_hoy: float, vol_rel_hoy: float) -> None:
    pos["rsi_hist"].append(rsi_hoy)
    pos["precio_hist"].append(precio_hoy)
    pos["vol_rel_hist"].append(vol_rel_hoy)
    if len(pos["rsi_hist"]) > 3:
        pos["rsi_hist"] = pos["rsi_hist"][-3:]
        pos["precio_hist"] = pos["precio_hist"][-3:]
        pos["vol_rel_hist"] = pos["vol_rel_hist"][-3:]

    if pos["divergencia_confirmada"]:
        return  # ya en espera de cruce de regreso bajo 70, no busca más picos

    pico = _detectar_pico_rsi_confirmado(pos)
    if pico is None:
        return
    rsi_pico, precio_pico, vol_rel_pico = pico

    if pos["ultimo_pico_confirmado"] is None:
        pos["ultimo_pico_confirmado"] = (rsi_pico, precio_pico)
        return

    rsi_prev, precio_prev = pos["ultimo_pico_confirmado"]
    es_divergencia = (rsi_pico < rsi_prev) and (precio_pico > precio_prev) and (vol_rel_pico < 0.8)
    if es_divergencia:
        pos["divergencia_confirmada"] = True
    pos["ultimo_pico_confirmado"] = (rsi_pico, precio_pico)


def simulate_bucket_profit_taking(
    universe: dict[str, pd.DataFrame],
    risk_pct: float,
    start: pd.Timestamp,
    end: pd.Timestamp,
    profit_mode: str,
    atr_stop_multiple: float,
    honrar_signal_menos_uno: bool,
    capital: float = 10_000.0,
) -> SimResult:
    if profit_mode not in PROFIT_MODES:
        raise ValueError(f"profit_mode inválido: {profit_mode}")

    idx = {s: df.set_index("date") for s, df in universe.items()}
    all_dates = sorted({d for df in idx.values() for d in df.index if start <= d <= end})

    cash = capital
    open_positions: dict[str, dict] = {}
    trades: list[Trade] = []
    equity_rows = []
    k = atr_stop_multiple

    for today in all_dates:
        # --- 1. gestión de posiciones abiertas: stop-loss (siempre activo) + take-profit ---
        for symbol in list(open_positions):
            if symbol not in idx or today not in idx[symbol].index:
                continue
            row = idx[symbol].loc[today]
            pos = open_positions[symbol]
            close = float(row["close"])
            atr = float(row["atr_14"])
            rsi_hoy = float(row["rsi_14"]) if pd.notna(row.get("rsi_14")) else None
            vol_rel_hoy = float(row["volume_relative"]) if pd.notna(row.get("volume_relative")) else None

            # Actualización del stop-loss: trailing_ratchet corre SIEMPRE,
            # salvo en scaled_partial una vez activado el breakeven (ahí
            # se congela plano, ver docstring).
            if not (profit_mode == "scaled_partial" and pos["breakeven_activo"]):
                pos["stop_price"] = _trailing_ratchet(pos["stop_price"], close, atr, k)

            stop_hit = close <= pos["stop_price"]
            signal_exit = honrar_signal_menos_uno and int(row["signal"]) == -1

            if stop_hit or signal_exit:
                exit_price = pos["stop_price"] if stop_hit else close
                cash = _ejecutar_venta(
                    cash, trades, symbol, pos, today, exit_price, pos["shares"],
                    reason="stop" if stop_hit else "signal",
                )
                del open_positions[symbol]
                continue

            ganancia_no_realizada = close - pos["entry_price"]
            R = pos["R"]

            if profit_mode == "fixed_2R" and pos["lotes_vendidos"] == 0 and R > 0 and ganancia_no_realizada >= 2 * R:
                cash = _ejecutar_venta(cash, trades, symbol, pos, today, close, pos["shares"], "take_profit_fixed")
                pos["lotes_vendidos"] = 2
            elif profit_mode == "fixed_3R" and pos["lotes_vendidos"] == 0 and R > 0 and ganancia_no_realizada >= 3 * R:
                cash = _ejecutar_venta(cash, trades, symbol, pos, today, close, pos["shares"], "take_profit_fixed")
                pos["lotes_vendidos"] = 2
            elif profit_mode in ("scaled_partial", "hybrid") and R > 0:
                if pos["lotes_vendidos"] == 0 and ganancia_no_realizada >= 1 * R:
                    cash = _ejecutar_venta(
                        cash, trades, symbol, pos, today, close, _fraccion_a_vender(pos),
                        "take_profit_partial_1R",
                    )
                    pos["lotes_vendidos"] = 1
                    pos["breakeven_activo"] = True
                    if profit_mode == "scaled_partial":
                        # Breakeven PLANO: descarta el trailing ya aplicado
                        # hoy mismo antes de esta rama (ver docstring).
                        pos["stop_price"] = pos["entry_price"]
                    else:
                        # hybrid: el breakeven es un PISO, nunca baja el
                        # stop que el trailing ya haya alcanzado hoy.
                        pos["stop_price"] = max(pos["stop_price"], pos["entry_price"])
                elif profit_mode == "scaled_partial" and pos["lotes_vendidos"] == 1 and ganancia_no_realizada >= 2 * R:
                    cash = _ejecutar_venta(
                        cash, trades, symbol, pos, today, close, _fraccion_a_vender(pos),
                        "take_profit_partial_2R",
                    )
                    pos["lotes_vendidos"] = 2
            elif profit_mode == "momentum_exhaustion" and rsi_hoy is not None and vol_rel_hoy is not None:
                _actualizar_estado_momentum(pos, rsi_hoy, close, vol_rel_hoy)
                if pos["divergencia_confirmada"] and rsi_hoy < 70:
                    cash = _ejecutar_venta(
                        cash, trades, symbol, pos, today, close, pos["shares"], "momentum_exhaustion",
                    )

            if symbol in open_positions and open_positions[symbol]["shares"] <= 0:
                del open_positions[symbol]

        valor_posiciones = sum(
            float(idx[s].loc[today]["close"]) * p["shares"]
            for s, p in open_positions.items() if today in idx[s].index
        )
        equity_now = cash + valor_posiciones

        # --- 2. entradas nuevas (idéntico a stop_simulator.py) ---
        for symbol, df in idx.items():
            if symbol in open_positions or today not in df.index:
                continue
            row = df.loc[today]
            if int(row["signal"]) != 1:
                continue
            close = float(row["close"])
            atr = float(row["atr_14"])
            stop_price = close - k * atr
            risk_per_share = close - stop_price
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
            open_positions[symbol] = _nueva_posicion(today, entry_price, stop_price, shares)

        valor_posiciones = sum(
            float(idx[s].loc[today]["close"]) * p["shares"]
            for s, p in open_positions.items() if today in idx[s].index
        )
        equity_rows.append({"date": today, "equity": cash + valor_posiciones})

    return SimResult(equity_curve=pd.DataFrame(equity_rows), trades=trades)
