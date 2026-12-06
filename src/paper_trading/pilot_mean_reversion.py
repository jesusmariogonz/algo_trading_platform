"""Piloto de Mean Reversion RSI(2) — motor nuevo, 100% aislado.

Por qué existe: Mean Reversion RSI(2) corrió como 4to bucket de
producción (ADR 0019, 35% del capital) y se revirtió (ADR 0026/0027)
tras un walk-forward que encontró Sharpe OOS promedio -0.032 y mejora
monotónicamente NEGATIVA con más peso. Una investigación posterior
(pulso-research-lab EXP-008, 2026-12-06) corrió un walk-forward
equivalente sobre datos de hoy y encontró el resultado OPUESTO (Sharpe
OOS promedio ~0.85, mejora monotónicamente POSITIVA) — contradicción
que no se pudo resolver retroactivamente porque ADR 0026/0027 nunca
guardó un snapshot de los precios que usó. Este piloto genera evidencia
NUEVA, hacia adelante, en papel, con capital separado — la única forma
de zanjar esto de verdad.

Por qué es un archivo aparte y no un bucket más de `engine.py`:
`BUCKET_CONFIG` (`src/screening/daily_signals.py`) lo leen TANTO
`engine.py` (simulado) COMO `live_engine.py` (dinero real/paper contra
IBKR) — agregar aquí una entrada se filtraría al motor en vivo sin
querer. Este módulo NO importa `daily_signals`, `engine` ni
`live_engine`; solo reusa la estrategia (`mean_reversion_rsi2.py`) y el
cargador de datos (`load_universe`), ambos de solo lectura.

Diferencias deliberadas frente al motor de producción (declaradas, no
silenciosas):
  - Sin inversión de cash ocioso en benchmark (ADR 0007/0028): el
    efectivo que no está invertido se queda en cash. Con $1,000 y una
    sola estrategia de horizonte corto, no vale la complejidad.
  - Sin circuit breakers de pérdida diaria/drawdown (ADR 0012/Risk
    Engine): el piloto debe replicar fielmente la mecánica ya
    walk-forward-testeada de la estrategia, sin reglas nuevas que la
    truncarían de forma distinta a como se validó.
  - Capital, estado y reportes 100% separados de los 3 buckets de
    producción — nunca se mezclan en ningún archivo compartido.

Uso diario (requiere datos ya descargados hoy mismo — universo
`config/universe_mean_reversion.txt`, union de mediano_plazo+riesgo_alto):
    python -m src.paper_trading.pilot_mean_reversion
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd

from src.backtesting.run import load_universe
from src.strategies.mean_reversion_rsi2 import MeanReversionRSI2Params, generate_signals

ROOT = Path(__file__).resolve().parents[2]
UNIVERSE_FILE = ROOT / "config" / "universe_mean_reversion.txt"
STATE_PATH = ROOT / "data" / "paper_trading_pilot" / "mean_reversion_state.json"
SNAPSHOTS_DIR = ROOT / "data" / "paper_trading_pilot" / "snapshots"

STARTING_CAPITAL = 1000.0
RISK_PCT = 0.02  # igual que ADR 0019 — no se recalibra para este piloto
FRICCION_POR_LADO = 0.0005 + 0.0005  # misma magnitud que engine.py/ADR 0011
PARAMS = MeanReversionRSI2Params()


def read_universe_file(path: Path) -> list[str]:
    simbolos = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                simbolos.append(line)
    return simbolos


def load_state() -> dict:
    if not STATE_PATH.exists():
        return {
            "starting_capital": STARTING_CAPITAL,
            "start_date": date.today().isoformat(),
            "cash": STARTING_CAPITAL,
            "open_positions": [],
            "closed_positions": [],
            "daily_history": [],
            "senales_diarias": [],
        }
    return json.loads(STATE_PATH.read_text())


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False))


def _ultima_fila(df: pd.DataFrame):
    if df.empty:
        return None
    return df.iloc[-1]


def guardar_snapshot(universo_senalizado: dict[str, pd.DataFrame], fecha: str) -> None:
    """Guarda el último renglón (ya con señal/stop/indicadores) de cada
    símbolo del universo, fechado — el 'antes' que ADR 0026/0027 nunca
    guardó. Permite, en el futuro, auditar exactamente qué datos vio
    este piloto ese día, sin depender de que yfinance no revise nada."""
    SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    destino = SNAPSHOTS_DIR / f"{fecha}.json"
    if destino.exists():
        return  # no se regenera si ya corrió hoy (idempotente)
    filas = {}
    for simbolo, df in universo_senalizado.items():
        ultima = _ultima_fila(df)
        if ultima is None:
            continue
        fila = {k: (float(v) if isinstance(v, (int, float)) else str(v)) for k, v in ultima.items()}
        filas[simbolo] = fila
    destino.write_text(json.dumps({"fecha": fecha, "universo": filas}, indent=2, ensure_ascii=False))


def tick() -> dict:
    simbolos = read_universe_file(UNIVERSE_FILE)
    universo_crudo = load_universe(symbols=simbolos)

    universo_senalizado: dict[str, pd.DataFrame] = {}
    for simbolo, df in universo_crudo.items():
        try:
            sdf = generate_signals(df, PARAMS)
        except (ValueError, KeyError):
            continue
        sdf = sdf.dropna(subset=["sma_200", "atr_14"]).reset_index(drop=True)
        if not sdf.empty:
            universo_senalizado[simbolo] = sdf

    fecha_hoy = None
    for df in universo_senalizado.values():
        ultima = _ultima_fila(df)
        if ultima is not None:
            fecha_hoy = str(ultima["date"].date())
            break
    if fecha_hoy is None:
        raise SystemExit("Sin datos para ningún símbolo del universo — corre antes data.download/indicators.compute")

    guardar_snapshot(universo_senalizado, fecha_hoy)

    state = load_state()
    cash = state["cash"]
    open_positions = state["open_positions"]
    cerradas_hoy = []

    # --- 1. Revisar posiciones abiertas: trailing stop o señal de salida ---
    still_open = []
    for pos in open_positions:
        simbolo = pos["symbol"]
        df = universo_senalizado.get(simbolo)
        if df is None:
            still_open.append(pos)
            continue
        ultima = _ultima_fila(df)
        if ultima is None:
            still_open.append(pos)
            continue

        pos["stop_price"] = max(pos["stop_price"], float(ultima["stop_price"]))
        close_price = float(ultima["close"])
        stop_hit = close_price <= pos["stop_price"]
        exit_signal = int(ultima["signal"]) == -1

        if stop_hit or exit_signal:
            exit_price = pos["stop_price"] if stop_hit else close_price
            proceeds = exit_price * pos["shares"] * (1 - FRICCION_POR_LADO)
            pnl = proceeds - pos["entry_price"] * pos["shares"]
            cash += proceeds
            cerradas_hoy.append({
                **pos, "exit_date": fecha_hoy, "exit_price": round(exit_price, 2),
                "pnl": round(pnl, 2), "pnl_pct": round((proceeds / (pos["entry_price"] * pos["shares"]) - 1) * 100, 2),
                "reason": "stop_hit" if stop_hit else "signal_exit",
            })
        else:
            still_open.append(pos)
    open_positions = still_open

    # --- 2. Equity de hoy (tras cierres, antes de entradas nuevas) ---
    valor_posiciones = sum(
        float(_ultima_fila(universo_senalizado[p["symbol"]])["close"]) * p["shares"]
        for p in open_positions if universo_senalizado.get(p["symbol"]) is not None
    )
    equity_now = cash + valor_posiciones

    # --- 3. Señales de entrada de hoy ---
    open_symbols = {p["symbol"] for p in open_positions}
    descartadas = []
    for simbolo, df in universo_senalizado.items():
        if simbolo in open_symbols:
            continue
        ultima = _ultima_fila(df)
        if ultima is None or int(ultima["signal"]) != 1:
            continue
        entry_price_bruto = float(ultima["close"])
        stop_price = float(ultima["stop_price"])
        risk_per_share = entry_price_bruto - stop_price
        if risk_per_share <= 0:
            descartadas.append({"symbol": simbolo, "reason": "stop_invalido"})
            continue
        risk_amount = equity_now * RISK_PCT
        shares = int(risk_amount // risk_per_share)
        entry_price = entry_price_bruto * (1 + FRICCION_POR_LADO)
        cost = shares * entry_price
        if shares < 1 or cost > cash:
            descartadas.append({
                "symbol": simbolo, "reason": "capital_insuficiente" if shares < 1 else "efectivo_insuficiente",
                "shares_calculadas": shares, "costo_estimado": round(cost, 2),
            })
            continue
        cash -= cost
        open_positions.append({
            "symbol": simbolo, "entry_date": fecha_hoy, "entry_price": round(entry_price, 2),
            "stop_price": round(stop_price, 2), "shares": shares,
        })

    valor_posiciones = sum(
        float(_ultima_fila(universo_senalizado[p["symbol"]])["close"]) * p["shares"]
        for p in open_positions if universo_senalizado.get(p["symbol"]) is not None
    )
    equity_final = cash + valor_posiciones
    entradas_hoy = [p for p in open_positions if p["entry_date"] == fecha_hoy]

    state["cash"] = round(cash, 2)
    state["open_positions"] = open_positions
    state["closed_positions"].extend(cerradas_hoy)
    senales_diarias = state.setdefault("senales_diarias", [])
    if not senales_diarias or senales_diarias[-1]["fecha"] != fecha_hoy:
        senales_diarias.append({
            "fecha": fecha_hoy, "entradas": entradas_hoy, "salidas": cerradas_hoy,
            "descartadas": descartadas,
        })
    historial = state["daily_history"]
    if not historial or historial[-1]["fecha"] != fecha_hoy:
        retorno_acumulado_pct = round((equity_final / state["starting_capital"] - 1) * 100, 2)
        peak = max([h["equity"] for h in historial] + [state["starting_capital"], equity_final])
        drawdown_pct = round((peak - equity_final) / peak * 100, 2) if peak else 0.0
        historial.append({
            "fecha": fecha_hoy, "equity": round(equity_final, 2),
            "retorno_acumulado_pct": retorno_acumulado_pct, "drawdown_pct": drawdown_pct,
            "posiciones_abiertas": len(open_positions), "cerradas_hoy": len(cerradas_hoy),
        })
    save_state(state)

    return {
        "fecha": fecha_hoy, "equity": round(equity_final, 2), "cash": round(cash, 2),
        "posiciones_abiertas": open_positions, "cerradas_hoy": cerradas_hoy,
        "candidatas_descartadas": descartadas, "generado": datetime.now(timezone.utc).isoformat(),
    }


def exportar_dashboard(destino: Path) -> dict:
    """Export para jesus-site: estado actual + posiciones con precio y
    P&L no realizado + historial para la gráfica de equity. Se genera
    SIEMPRE desde el estado ya guardado (no vuelve a correr el tick) —
    es seguro llamarla tantas veces como se quiera, el mismo día o
    distinto, sin afectar el estado real."""
    state = load_state()
    universo_crudo = load_universe()

    posiciones = []
    for p in state["open_positions"]:
        df = universo_crudo.get(p["symbol"])
        ultimo_precio = float(df.iloc[-1]["close"]) if df is not None and not df.empty else p["entry_price"]
        valor = ultimo_precio * p["shares"]
        costo = p["entry_price"] * p["shares"]
        posiciones.append({
            **p, "ultimo_precio": round(ultimo_precio, 2),
            "pnl_no_realizado_usd": round(valor - costo, 2),
            "pnl_no_realizado_pct": round((valor / costo - 1) * 100, 2),
            "distancia_al_stop_pct": round((ultimo_precio / p["stop_price"] - 1) * 100, 2),
        })

    equity_actual = state["cash"] + sum(p["ultimo_precio"] * p["shares"] for p in posiciones)
    salida = {
        "nombre": "Piloto Mean Reversion RSI(2)",
        "generado": datetime.now(timezone.utc).isoformat(),
        "capital_inicial": state["starting_capital"],
        "fecha_inicio": state["start_date"],
        "cash": state["cash"],
        "equity_actual": round(equity_actual, 2),
        "retorno_acumulado_pct": round((equity_actual / state["starting_capital"] - 1) * 100, 2),
        "posiciones_abiertas": posiciones,
        "posiciones_cerradas": state["closed_positions"][-20:],
        "historial_diario": state["daily_history"],
        "senales_diarias": state.get("senales_diarias", [])[-20:],
    }
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(salida, indent=2, ensure_ascii=False))
    return salida


def main() -> None:
    import sys
    resultado = tick()
    print(json.dumps(resultado, indent=2, ensure_ascii=False))
    if len(sys.argv) > 1:
        exportar_dashboard(Path(sys.argv[1]))


if __name__ == "__main__":
    main()
