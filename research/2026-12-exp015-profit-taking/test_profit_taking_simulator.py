"""Casos de prueba CALCULADOS A MANO para profit_taking_simulator.py,
antes de confiar en el simulador sobre datos reales (mismo requisito
que se aplicó a STR-007: verificación independiente de la matemática
de PnL, no solo "corrió sin errores").

Cada test construye una serie sintética de precios donde el resultado
esperado (nivel de R, fracción vendida, PnL, nivel de breakeven) se
calcula a mano en el comentario y se compara contra la salida real.
"""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from profit_taking_simulator import FRICCION_POR_LADO, simulate_bucket_profit_taking


def _df(symbol, closes, highs=None, rsis=None, vols=None, signals=None, start="2026-01-01"):
    n = len(closes)
    dates = pd.date_range(start, periods=n, freq="D")
    highs = highs or closes
    rsis = rsis or [50.0] * n
    vols = vols or [1.0] * n
    signals = signals if signals is not None else [0] * n
    atr = [1.0] * n  # ATR fijo en 1.0 para que R sea fácil de calcular a mano
    return pd.DataFrame({
        "date": dates, "close": closes, "high": highs, "atr_14": atr,
        "rsi_14": rsis, "volume_relative": vols, "signal": signals,
    })


def test_fixed_2R_vende_100_por_ciento_al_cruzar_2R():
    # k=2 => stop_inicial = entry - 2*atr = entry - 2 (atr=1.0 fijo).
    # Día 0: close=100, signal=1 => entra. entry_price = 100*(1+fric).
    #   stop_price = 100 - 2*1 = 98 (antes de fricción de entrada; el
    #   simulador usa el close crudo para stop, no el precio con fricción).
    #   R = entry_price - stop_price = 100*(1+fric) - 98.
    # fric = 0.001 => entry_price = 100.1, stop_inicial = 98, R = 2.1
    # 2R = 4.2 => dispara en close >= entry_price + 4.2 = 104.3
    # Día 1: close=101 (no dispara, 101 < 104.3; pero el stop_loss
    #   trailing sube a 101-2=99, no toca)
    # Día 2: close=105 (>= 104.3) => dispara take_profit_fixed, vende 100%.
    closes = [100, 101, 105, 105, 105]
    signals = [1, 0, 0, 0, 0]
    universe = {"AAA": _df("AAA", closes, signals=signals)}
    res = simulate_bucket_profit_taking(
        universe, risk_pct=0.005, start=pd.Timestamp("2026-01-01"), end=pd.Timestamp("2026-01-05"),
        profit_mode="fixed_2R", atr_stop_multiple=2.0, honrar_signal_menos_uno=False,
    )
    assert len(res.trades) == 1, res.trades
    t = res.trades[0]
    assert t.exit_reason == "take_profit_fixed"
    assert t.exit_date == "2026-01-03"  # día 2 (índice 2 = 3er día)
    entry_price_esperado = 100 * (1 + FRICCION_POR_LADO)
    assert abs(t.entry_price - entry_price_esperado) < 1e-9
    assert abs(t.exit_price - 105) < 1e-9
    # El SIZING (no el umbral de R) usa close-stop_price SIN fricción, igual
    # que stop_simulator.py: risk_per_share = 100 - 98 = 2.0
    # risk_amount = 10000*0.005 = 50 => shares = int(50//2.0) = 25
    stop_inicial = 100 - 2 * 1.0
    risk_per_share_sizing = 100 - stop_inicial
    shares_esperadas = int((10_000.0 * 0.005) // risk_per_share_sizing)
    assert t.shares == shares_esperadas, (t.shares, shares_esperadas)
    print("OK: fixed_2R vende 100% al cruzar 2R, con shares y precios exactos")


def test_scaled_partial_vende_en_dos_lotes_y_congela_breakeven():
    # entry close=100 (día0, signal=1), entry_price=100.1, stop_inicial=98, R=2.1
    # 1R = entry_price + 2.1 = 102.2 ; 2R = entry_price + 4.2 = 104.3
    # Día1 close=103 >= 102.2 => vende 33% (lotes_vendidos=1), breakeven=entry_price=100.1
    #   (desde aquí el stop deja de hacer trailing: se queda plano en 100.1)
    # Día2 close=105 >= 104.3 => vende otro 33% (lotes_vendidos=2)
    # Día3 close=99 (< breakeven 100.1!) => dispara stop en el tercio restante
    closes = [100, 103, 105, 99, 99]
    signals = [1, 0, 0, 0, 0]
    universe = {"AAA": _df("AAA", closes, signals=signals)}
    res = simulate_bucket_profit_taking(
        universe, risk_pct=0.005, start=pd.Timestamp("2026-01-01"), end=pd.Timestamp("2026-01-05"),
        profit_mode="scaled_partial", atr_stop_multiple=2.0, honrar_signal_menos_uno=False,
    )
    razones = [t.exit_reason for t in res.trades]
    assert razones == ["take_profit_partial_1R", "take_profit_partial_2R", "stop"], razones
    entry_price_esperado = 100 * (1 + FRICCION_POR_LADO)
    risk_per_share_sizing = 100 - 98.0  # sizing usa close-stop, sin fricción
    shares_originales = int((10_000.0 * 0.005) // risk_per_share_sizing)
    fraccion = int(round(shares_originales / 3))
    assert res.trades[0].shares == fraccion
    assert res.trades[1].shares == fraccion
    assert res.trades[2].shares == shares_originales - 2 * fraccion
    assert abs(res.trades[0].exit_price - 103) < 1e-9
    assert abs(res.trades[1].exit_price - 105) < 1e-9
    # El stop del remanente quedó CONGELADO en breakeven=entry_price=100.1,
    # NO siguió subiendo con el trailing (a pesar de que el close llegó a 105,
    # lo que en trailing normal hubiera puesto el stop en 103).
    assert abs(res.trades[2].exit_price - entry_price_esperado) < 1e-9, (
        "scaled_partial debe salir al breakeven exacto, no a un trailing más alto"
    )
    print("OK: scaled_partial vende 1/3 en 1R, 1/3 en 2R, resto sale en breakeven congelado")


def test_hybrid_sigue_trailing_despues_del_breakeven():
    # Igual que scaled_partial hasta el día1 (vende 33% en 1R, breakeven=100.1).
    # Pero en hybrid, el trailing SIGUE corriendo desde ahí (nunca baja del breakeven).
    # Día1 close=103: breakeven=100.1 activado; trailing_ratchet(100.1, 103, atr=1, k=2)
    #   = max(100.1, 103-2) = max(100.1, 101) = 101 (el trailing YA subió el stop a 101,
    #   por encima del breakeven, a diferencia de scaled_partial que se queda en 100.1)
    # Día2 close=105: trailing_ratchet(101, 105, 1, 2) = max(101, 103) = 103
    # Día3 close=102 (cae pero > stop=103? NO, 102 < 103) => dispara stop en 103
    closes = [100, 103, 105, 102, 102]
    signals = [1, 0, 0, 0, 0]
    universe = {"AAA": _df("AAA", closes, signals=signals)}
    res = simulate_bucket_profit_taking(
        universe, risk_pct=0.005, start=pd.Timestamp("2026-01-01"), end=pd.Timestamp("2026-01-05"),
        profit_mode="hybrid", atr_stop_multiple=2.0, honrar_signal_menos_uno=False,
    )
    razones = [t.exit_reason for t in res.trades]
    assert razones == ["take_profit_partial_1R", "stop"], razones
    # La segunda salida (stop) debe ser al nivel del trailing continuado (103),
    # NO al breakeven plano (100.1) como en scaled_partial.
    assert abs(res.trades[1].exit_price - 103) < 1e-9, res.trades[1].exit_price
    print("OK: hybrid continúa el trailing después del breakeven (a diferencia de scaled_partial)")


def test_momentum_exhaustion_requiere_divergencia_mas_cruce_de_regreso():
    # Secuencia RSI: sube, forma un pico >70, baja; sube de nuevo a un pico
    # MENOR que el anterior (divergencia), con precio MAYOR y volumen bajo
    # en ese segundo pico; luego cruza de regreso bajo 70 => ahí vende.
    #
    # El historial de monitoreo (rsi_hist/precio_hist/vol_rel_hist) arranca
    # en el día1 (día0 es el día de entrada: la posición aún no existe
    # durante el loop de gestión de ese mismo día, así que su RSI nunca se
    # registra — esto es intencional, evita cualquier look-ahead sobre el
    # día de entrada). El pico se confirma con 1 día de rezago: el día t
    # evalúa, usando los 3 últimos valores ya acumulados, si el valor DE EN
    # MEDIO (= t-1) fue un pico local.
    #
    # Valores acumulados día a día (desde día1): rsi=[75,65,80,72,60,78,68,72,69,69]
    # día3 (hist=[75,65,80]): medio=65, 65>70? no -> sin pico.
    # día4 (hist=[65,80,72]): medio=80>70,80>65,80>72 -> PICO #1 confirmado:
    #        (rsi=80, precio=103 [close del día3], vol=1.0 [vol del día3]).
    #        Primer pico, sin comparación previa, se registra tal cual.
    # día5 (hist=[80,72,60]): medio=72, 72>80? no -> sin pico (no es máximo local).
    # día6 (hist=[72,60,78]): medio=60, 60>70? no -> sin pico.
    # día7 (hist=[60,78,68]): medio=78>70,78>60,78>68 -> PICO #2 confirmado:
    #        (rsi=78, precio=108 [close del día6], vol=0.5 [vol del día6]).
    #        Comparado con pico #1 (80,103): 78<80 (RSI menor) Y 108>103
    #        (precio mayor) Y vol 0.5<0.8 => DIVERGENCIA CONFIRMADA el día7.
    #        Ese mismo día7, rsi_hoy=68 (<70) => se ejecuta la venta YA,
    #        al close del día7 (no hace falta un día adicional de espera
    #        porque el RSI del día7 mismo ya cruzó de regreso bajo 70).
    rsis =   [50, 75, 65, 80, 72, 60, 78, 68, 72, 69, 69]
    closes = [100,102,101,103,106,107,108,107,109,110,110]
    vols =   [1.0,1.0,1.0,1.0,1.0,1.0,0.5,1.0,1.0,1.0,1.0]  # vol bajo en el día6 (el pico divergente)
    signals = [1] + [0]*10
    universe = {"AAA": _df("AAA", closes, rsis=rsis, vols=vols, signals=signals)}
    res = simulate_bucket_profit_taking(
        universe, risk_pct=0.005, start=pd.Timestamp("2026-01-01"), end=pd.Timestamp("2026-01-11"),
        profit_mode="momentum_exhaustion", atr_stop_multiple=2.0, honrar_signal_menos_uno=False,
    )
    assert len(res.trades) == 1, res.trades
    t = res.trades[0]
    assert t.exit_reason == "momentum_exhaustion"
    assert t.exit_date == "2026-01-08", t.exit_date  # día7 (índice 7 = 8o día)
    assert abs(t.exit_price - 107) < 1e-9
    print("OK: momentum_exhaustion exige divergencia confirmada + vol bajo + cruce de regreso bajo 70")


def test_momentum_exhaustion_no_vende_con_un_solo_cruce_sin_divergencia():
    # RSI sube sobre 70 y baja, SIN segundo pico divergente -> no debe vender
    # por este mecanismo (el stop normal tampoco se activa porque el precio
    # nunca cae bajo el trailing). No debe haber trades en todo el periodo.
    rsis =   [50, 75, 65, 60, 55, 50]
    closes = [100,110,111,112,113,114]  # sube monótono, trailing nunca toca
    vols = [1.0]*6
    signals = [1] + [0]*5
    universe = {"AAA": _df("AAA", closes, rsis=rsis, vols=vols, signals=signals)}
    res = simulate_bucket_profit_taking(
        universe, risk_pct=0.005, start=pd.Timestamp("2026-01-01"), end=pd.Timestamp("2026-01-06"),
        profit_mode="momentum_exhaustion", atr_stop_multiple=2.0, honrar_signal_menos_uno=False,
    )
    assert len(res.trades) == 0, res.trades
    print("OK: un solo pico de RSI sin divergencia confirmada no dispara salida")


def test_stop_loss_sigue_activo_en_fixed_3R_si_nunca_llega_a_3R():
    # Verifica que el take-profit NO reemplaza el stop-loss: si el precio
    # nunca llega a 3R pero cae bajo el trailing stop, debe salir por "stop".
    closes = [100, 105, 103, 98, 98]  # sube un poco, luego cae bajo el trailing
    signals = [1, 0, 0, 0, 0]
    universe = {"AAA": _df("AAA", closes, signals=signals)}
    res = simulate_bucket_profit_taking(
        universe, risk_pct=0.005, start=pd.Timestamp("2026-01-01"), end=pd.Timestamp("2026-01-05"),
        profit_mode="fixed_3R", atr_stop_multiple=2.0, honrar_signal_menos_uno=False,
    )
    assert len(res.trades) == 1
    assert res.trades[0].exit_reason == "stop"
    print("OK: fixed_3R no bloquea el stop-loss normal si nunca se alcanza el umbral de 3R")


if __name__ == "__main__":
    test_fixed_2R_vende_100_por_ciento_al_cruzar_2R()
    test_scaled_partial_vende_en_dos_lotes_y_congela_breakeven()
    test_hybrid_sigue_trailing_despues_del_breakeven()
    test_momentum_exhaustion_requiere_divergencia_mas_cruce_de_regreso()
    test_momentum_exhaustion_no_vende_con_un_solo_cruce_sin_divergencia()
    test_stop_loss_sigue_activo_en_fixed_3R_si_nunca_llega_a_3R()
    print("\nTodos los casos de verificación manual pasaron.")
