"""Piloto C de Mean Reversion RSI(2) — VARIANTE EXPLORATORIA con la salida clásica de Connors, 100% aislada.

Pedido del usuario (2026-12-15): cambiar la salida a "cierre por encima de la SMA5". Cambios frente al piloto A
(`pilot_mean_reversion.py`, ADR 0044), todos declarados:
  1. ENTRADA CON PRIORIDAD: RSI(2) < 10 y close > sma_200 compra aunque la salida original (`close < sma_5` del día
     anterior) la hubiera pisado (esa regla hace que solo ~12% de los días calificados terminen en compra).
  2. SALIDA CLÁSICA: sale cuando el cierre queda POR ENCIMA de su SMA5 (o a las 15 sesiones máximo). SIN stop ATR: el
     clásico no lo tiene. El riesgo de 2% por operación se calcula con una distancia de 2×ATR solo para dimensionar la
     posición, no como stop real.
Lo demás igual: universo, 2% de riesgo, fricción 0.1% por lado, $1,000 virtuales, sin IBKR, sin circuit breakers;
con más candidatas que efectivo se prioriza la de menor RSI(2).

Evidencia previa (pulso-research-lab, experiments/EXPLORATORIO-mean-reversion-walkforward, 2026-12-15): en el
histórico esta salida tuvo retorno medio −0.03% neto por operación, factor de ganancia 0.97 y una pérdida de hasta
−77% en una operación sin stop; no cumple la regla de evidencia. Este piloto solo junta muestra hacia adelante.

Uso diario (después de que los datos de hoy estén descargados):
    python -m src.paper_trading.pilot_mean_reversion_c [ruta_dashboard.json]
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd

from src.backtesting.run import load_universe
from src.paper_trading.pilot_mean_reversion import (
    FRICCION_POR_LADO, PARAMS, RISK_PCT, STARTING_CAPITAL, UNIVERSE_FILE, ROOT, read_universe_file,
)
from src.strategies.mean_reversion_rsi2 import generate_signals

STATE_PATH = ROOT / "data" / "paper_trading_pilot" / "mean_reversion_c_state.json"
MAX_SESIONES = 15
VARIANTE = "C — entrada con prioridad + salida clásica: cierre > SMA5 o 15 sesiones, sin stop (exploratoria)"


def load_state() -> dict:
    if not STATE_PATH.exists():
        return {
            "variante": VARIANTE, "starting_capital": STARTING_CAPITAL, "start_date": date.today().isoformat(),
            "cash": STARTING_CAPITAL, "open_positions": [], "closed_positions": [],
            "daily_history": [], "senales_diarias": [],
        }
    return json.loads(STATE_PATH.read_text())


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False))


def tick() -> dict:
    universo_crudo = load_universe(symbols=read_universe_file(UNIVERSE_FILE))
    universo: dict[str, pd.DataFrame] = {}
    for simbolo, df in universo_crudo.items():
        try:
            sdf = generate_signals(df, PARAMS)
        except (ValueError, KeyError):
            continue
        sdf = sdf.dropna(subset=["sma_200", "atr_14"]).reset_index(drop=True)
        if not sdf.empty:
            universo[simbolo] = sdf

    fecha_hoy = None
    for df in universo.values():
        fecha_hoy = str(df.iloc[-1]["date"].date())
        break
    if fecha_hoy is None:
        raise SystemExit("Sin datos para ningún símbolo del universo")

    state = load_state()
    cash = state["cash"]
    cerradas_hoy = []

    # --- 1. Salidas: cierre > SMA5 (clásico de Connors) o 15 sesiones; sin stop ---
    still_open = []
    for pos in state["open_positions"]:
        df = universo.get(pos["symbol"])
        if df is None:
            still_open.append(pos)
            continue
        ultima = df.iloc[-1]
        close_price = float(ultima["close"])
        if pos["entry_date"] != fecha_hoy and pos.get("ultima_fecha") != fecha_hoy:
            pos["sesiones"] = pos.get("sesiones", 0) + 1  # una sola vez por fecha (idempotente)
            pos["ultima_fecha"] = fecha_hoy
        stop_hit = False  # el clásico no usa stop
        recupero = close_price > float(ultima["sma_5"])
        vencio = pos.get("sesiones", 0) >= MAX_SESIONES
        if stop_hit or recupero or vencio:
            exit_price = close_price
            proceeds = exit_price * pos["shares"] * (1 - FRICCION_POR_LADO)
            pnl = proceeds - pos["entry_price"] * pos["shares"]
            cash += proceeds
            cerradas_hoy.append({
                **pos, "exit_date": fecha_hoy, "exit_price": round(exit_price, 2), "pnl": round(pnl, 2),
                "pnl_pct": round((proceeds / (pos["entry_price"] * pos["shares"]) - 1) * 100, 2),
                "reason": "sma5_recupero" if recupero else "max_sesiones",
            })
        else:
            still_open.append(pos)
    open_positions = still_open

    def valor(posiciones):
        return sum(float(universo[p["symbol"]].iloc[-1]["close"]) * p["shares"] for p in posiciones if p["symbol"] in universo)

    equity_now = cash + valor(open_positions)

    # --- 2. Entradas: RSI(2)<10 y close>sma_200, SIN que la salida original las pise ---
    abiertos = {p["symbol"] for p in open_positions}
    candidatas = []
    for simbolo, df in universo.items():
        if simbolo in abiertos:
            continue
        u = df.iloc[-1]
        if float(u["rsi_2"]) < PARAMS.entry_threshold and float(u["close"]) > float(u["sma_200"]):
            candidatas.append((float(u["rsi_2"]), simbolo, u))
    candidatas.sort(key=lambda t: (t[0], t[1]))  # menor RSI(2) primero; desempate alfabético

    descartadas = []
    for _, simbolo, u in candidatas:
        entry_bruto, stop = float(u["close"]), float(u["stop_price"])
        riesgo = entry_bruto - stop
        if riesgo <= 0:
            descartadas.append({"symbol": simbolo, "reason": "stop_invalido"})
            continue
        shares = int((equity_now * RISK_PCT) // riesgo)
        entry_price = entry_bruto * (1 + FRICCION_POR_LADO)
        costo = shares * entry_price
        if shares < 1 or costo > cash:
            descartadas.append({"symbol": simbolo, "reason": "capital_insuficiente" if shares < 1 else "efectivo_insuficiente",
                                "shares_calculadas": shares, "costo_estimado": round(costo, 2), "rsi_2": round(float(u["rsi_2"]), 2)})
            continue
        cash -= costo
        open_positions.append({"symbol": simbolo, "entry_date": fecha_hoy, "entry_price": round(entry_price, 2),
                               "stop_price": round(stop, 2), "shares": shares, "sesiones": 0,
                               "rsi_2_entrada": round(float(u["rsi_2"]), 2)})

    equity_final = cash + valor(open_positions)
    entradas_hoy = [p for p in open_positions if p["entry_date"] == fecha_hoy]

    state["cash"] = round(cash, 2)
    state["open_positions"] = open_positions
    state["closed_positions"].extend(cerradas_hoy)
    hist = state["daily_history"]
    if not hist or hist[-1]["fecha"] != fecha_hoy:
        peak = max([h["equity"] for h in hist] + [state["starting_capital"], equity_final])
        hist.append({
            "fecha": fecha_hoy, "equity": round(equity_final, 2),
            "retorno_acumulado_pct": round((equity_final / state["starting_capital"] - 1) * 100, 2),
            "drawdown_pct": round((peak - equity_final) / peak * 100, 2) if peak else 0.0,
            "posiciones_abiertas": len(open_positions), "cerradas_hoy": len(cerradas_hoy),
        })
        sd = state.setdefault("senales_diarias", [])
        sd.append({"fecha": fecha_hoy, "candidatas": len(candidatas), "entradas": entradas_hoy,
                   "salidas": cerradas_hoy, "descartadas": descartadas})
    save_state(state)
    return {"fecha": fecha_hoy, "equity": round(equity_final, 2), "cash": round(cash, 2),
            "candidatas": [c[1] for c in candidatas], "entradas_hoy": [p["symbol"] for p in entradas_hoy],
            "cerradas_hoy": [(c["symbol"], c["reason"], c["pnl"]) for c in cerradas_hoy],
            "posiciones_abiertas": len(open_positions), "descartadas": descartadas,
            "generado": datetime.now(timezone.utc).isoformat()}


def exportar_dashboard(destino: Path) -> dict:
    state = load_state()
    universo = load_universe()
    posiciones = []
    for p in state["open_positions"]:
        df = universo.get(p["symbol"])
        ultimo = float(df.iloc[-1]["close"]) if df is not None and not df.empty else p["entry_price"]
        costo = p["entry_price"] * p["shares"]
        posiciones.append({**p, "ultimo_precio": round(ultimo, 2),
                           "pnl_no_realizado_usd": round(ultimo * p["shares"] - costo, 2),
                           "pnl_no_realizado_pct": round((ultimo * p["shares"] / costo - 1) * 100, 2)})
    equity = state["cash"] + sum(p["ultimo_precio"] * p["shares"] for p in posiciones)
    salida = {
        "nombre": "Piloto C — Mean Reversion RSI(2), salida clásica (cierre > SMA5)",
        "variante": VARIANTE,
        "aviso": "NO es la estrategia validada: entra con prioridad sobre la salida y sale cuando el cierre supera su SMA5 (o a las 15 sesiones), sin stop. En el histórico esta salida no mostró ventaja. Sirve para juntar muestra, no para validar nada.",
        "generado": datetime.now(timezone.utc).isoformat(), "capital_inicial": state["starting_capital"],
        "fecha_inicio": state["start_date"], "cash": state["cash"], "equity_actual": round(equity, 2),
        "retorno_acumulado_pct": round((equity / state["starting_capital"] - 1) * 100, 2),
        "posiciones_abiertas": posiciones, "posiciones_cerradas": state["closed_positions"][-20:],
        "historial_diario": state["daily_history"], "senales_diarias": state.get("senales_diarias", [])[-20:],
    }
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(salida, indent=2, ensure_ascii=False))
    return salida


def main() -> None:
    import sys
    r = tick()
    print(json.dumps(r, indent=2, ensure_ascii=False))
    if len(sys.argv) > 1:
        exportar_dashboard(Path(sys.argv[1]))


if __name__ == "__main__":
    main()
