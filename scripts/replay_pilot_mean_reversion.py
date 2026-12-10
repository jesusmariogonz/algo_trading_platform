"""Replay (simulación retroactiva) de los pilotos A y B de Mean Reversion RSI(2) desde una fecha.

Corre el tick de cada piloto día por día, como si hubiera empezado en `--desde`, con los
datos TRUNCADOS a cada fecha (el piloto solo ve lo que existía ese día). No toca el estado
real de los pilotos: usa estados temporales. Sale un resumen en consola y un JSON opcional.

Limitaciones: es una simulación sobre datos de hoy, no el piloto real. Los precios ajustados
(adj_close, usados por el RSI) se recalculan hacia atrás con dividendos/splits posteriores,
lo que puede dar diferencias mínimas frente a lo que se habría visto ese día. Entradas y
salidas se llenan al cierre del día de la señal (igual que los pilotos).

    python scripts/replay_pilot_mean_reversion.py --desde 2026-12-01 --hasta 2026-12-09 [--json salida.json]
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.backtesting.run import load_universe  # noqa: E402
from src.paper_trading import pilot_mean_reversion as pa  # noqa: E402
from src.paper_trading import pilot_mean_reversion_b as pb  # noqa: E402


def correr(modulo, universo_completo, fechas, tmp):
    modulo.STATE_PATH = Path(tmp) / f"{modulo.__name__.split('.')[-1]}_replay.json"
    if modulo.STATE_PATH.exists():
        modulo.STATE_PATH.unlink()
    if hasattr(modulo, "SNAPSHOTS_DIR"):
        modulo.SNAPSHOTS_DIR = Path(tmp) / "snapshots_replay"
    dias = []
    for f in fechas:
        corte = pd.Timestamp(f)
        trunc = {s: df[df["date"] <= corte].reset_index(drop=True) for s, df in universo_completo.items()}
        trunc = {s: df for s, df in trunc.items() if not df.empty}
        modulo.load_universe = lambda symbols=None, _t=trunc: {k: v for k, v in _t.items() if symbols is None or k in symbols}
        r = modulo.tick()
        dias.append(r)
    estado = json.loads(modulo.STATE_PATH.read_text())
    return dias, estado


def sembrar_b(estado, destino, a, fechas, universo):
    """Escribe el estado REAL del piloto B con el replay, marcando cada día como reconstruido
    (no fue una corrida real), y exporta el dashboard con precios al cierre de `--hasta`."""
    if destino.exists():
        raise SystemExit(f"{destino} ya existe: no se sobrescribe un estado real. Bórralo a mano si es lo que quieres.")
    nota = (f"Del {fechas[0]} al {fechas[-1]} los datos son una RECONSTRUCCIÓN RETROACTIVA (simulación con datos "
            "truncados a cada día), no corridas reales; desde el día siguiente son corridas diarias reales.")
    for h in estado["daily_history"]:
        h["origen"] = "reconstruido"
    for sd in estado.get("senales_diarias", []):
        sd["origen"] = "reconstruido"
    estado["reconstruido"] = {"desde": fechas[0], "hasta": fechas[-1], "nota": nota}
    estado["start_date"] = fechas[0]
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(estado, indent=2, ensure_ascii=False))
    corte = pd.Timestamp(fechas[-1])
    trunc = {s: df[df["date"] <= corte].reset_index(drop=True) for s, df in universo.items()}
    pb.STATE_PATH = destino
    pb.load_universe = lambda symbols=None: trunc
    salida = pb.exportar_dashboard(Path(a.sembrar_b))
    salida["reconstruido"] = estado["reconstruido"]
    Path(a.sembrar_b).write_text(json.dumps(salida, indent=2, ensure_ascii=False))
    print(f"sembrado: {destino} y {a.sembrar_b}")
    pb.STATE_PATH = Path(tempfile.gettempdir()) / "pilot_b_replay_tmp.json"  # que el resto del replay no toque el real


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--desde", required=True)
    ap.add_argument("--hasta", required=True)
    ap.add_argument("--json")
    ap.add_argument("--sembrar-b", metavar="DASHBOARD_JSON", help="siembra el estado REAL del piloto B con el replay (marcado como reconstruido) y exporta su dashboard a esa ruta")
    a = ap.parse_args()
    estado_real_b = pb.STATE_PATH

    universo = load_universe(symbols=pa.read_universe_file(pa.UNIVERSE_FILE) + ["SPY"])
    spy = universo["SPY"].set_index("date")["close"]
    fechas = [d for d in spy.index if pd.Timestamp(a.desde) <= d <= pd.Timestamp(a.hasta)]
    fechas = [str(d.date()) for d in fechas]
    universo_sin_spy_extra = {k: v for k, v in universo.items()}  # SPY ya está en el universo del piloto
    out = {"desde": a.desde, "hasta": a.hasta, "fechas": fechas, "pilotos": {}}

    with tempfile.TemporaryDirectory() as tmp:
        for nombre, mod in (("A (estrategia original)", pa), ("B (variante: entrada con prioridad)", pb)):
            dias, estado = correr(mod, universo_sin_spy_extra, fechas, tmp)
            if mod is pb and a.sembrar_b:
                sembrar_b(estado, estado_real_b, a, fechas, universo)
            last = universo_sin_spy_extra
            abiertas = []
            for p in estado["open_positions"]:
                px = float(universo[p["symbol"]].iloc[-1]["close"]) if p["symbol"] in universo else p["entry_price"]
                px = float(universo[p["symbol"]][universo[p["symbol"]]["date"] <= pd.Timestamp(a.hasta)].iloc[-1]["close"])
                abiertas.append({**p, "ultimo": round(px, 2), "pnl_usd": round((px - p["entry_price"]) * p["shares"], 2)})
            hist = estado["daily_history"]
            out["pilotos"][nombre] = {
                "equity_final": hist[-1]["equity"] if hist else None,
                "retorno_pct": hist[-1]["retorno_acumulado_pct"] if hist else None,
                "max_drawdown_pct": max([h["drawdown_pct"] for h in hist], default=0),
                "entradas": sum(len(d.get("entradas_hoy", [])) if "entradas_hoy" in d else len([p for p in d["posiciones_abiertas"] if p.get("entry_date") == d["fecha"]]) for d in dias),
                "cerradas": [{"symbol": c["symbol"], "entrada": c["entry_date"], "salida": c["exit_date"], "razon": c["reason"], "pnl_usd": c["pnl"], "pnl_pct": c["pnl_pct"]} for c in estado["closed_positions"]],
                "abiertas": abiertas, "efectivo": estado["cash"],
                "historial": [(h["fecha"], h["equity"], h["posiciones_abiertas"]) for h in hist],
            }
    spy_ini = float(spy[pd.Timestamp(fechas[0])]); spy_fin = float(spy[pd.Timestamp(fechas[-1])])
    out["spy_retorno_pct"] = round((spy_fin / spy_ini - 1) * 100, 2)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
