import pandas as pd
import pytest

from src.paper_trading import pilot_mean_reversion_c as b


@pytest.fixture(autouse=True)
def aislado(tmp_path, monkeypatch):
    monkeypatch.setattr(b, "STATE_PATH", tmp_path / "state_c.json")
    monkeypatch.setattr(b, "read_universe_file", lambda p: ["AAA", "BBB"])
    yield


def _df(fecha, close, rsi, sma200, atr=1.0, sma5=None):
    # sma_5 por encima del cierre: con la regla ORIGINAL la salida pisaría la entrada
    return pd.DataFrame({
        "date": [pd.Timestamp(fecha)], "close": [close], "rsi_2": [rsi], "sma_200": [sma200], "atr_14": [atr],
        "stop_price": [close - 2 * atr], "sma_5": [close + 1 if sma5 is None else sma5], "signal": [-1],
    })


def _usar(monkeypatch, dfs):
    monkeypatch.setattr(b, "load_universe", lambda symbols=None: dfs)
    monkeypatch.setattr(b, "generate_signals", lambda df, p: df)


def test_entra_aunque_la_salida_original_lo_pisaria(monkeypatch):
    _usar(monkeypatch, {"AAA": _df("2026-12-10", 50.0, 5.0, 40.0)})  # signal=-1 en el df, pero cumple la entrada
    r = b.tick()
    assert r["entradas_hoy"] == ["AAA"]
    assert r["posiciones_abiertas"] == 1


def test_no_entra_bajo_la_media_de_200(monkeypatch):
    _usar(monkeypatch, {"AAA": _df("2026-12-10", 50.0, 5.0, 60.0)})
    assert b.tick()["entradas_hoy"] == []


def test_prioriza_menor_rsi_y_respeta_el_efectivo(monkeypatch):
    # riesgo 2*ATR=2 y 2% de $1,000=$20 -> 10 acciones x $50 = ~$500 por posicion: solo cabe una
    _usar(monkeypatch, {"AAA": _df("2026-12-10", 50.0, 8.0, 40.0), "BBB": _df("2026-12-10", 50.0, 3.0, 40.0)})
    r = b.tick()
    assert r["entradas_hoy"] == ["BBB"]  # entra la de menor RSI(2)
    assert r["descartadas"][0]["symbol"] == "AAA" and r["descartadas"][0]["reason"] == "efectivo_insuficiente"


def test_sale_cuando_el_cierre_supera_la_sma5_y_es_idempotente(monkeypatch):
    _usar(monkeypatch, {"AAA": _df("2026-12-10", 50.0, 5.0, 40.0)})
    b.tick()
    _usar(monkeypatch, {"AAA": _df("2026-12-11", 52.0, 40.0, 40.0, sma5=51.0)})  # cierre 52 > SMA5 51
    r = b.tick()
    assert r["cerradas_hoy"][0][:2] == ("AAA", "sma5_recupero")
    assert b.tick()["cerradas_hoy"] == []


def test_no_hay_stop_aunque_el_precio_caiga(monkeypatch):
    _usar(monkeypatch, {"AAA": _df("2026-12-10", 50.0, 5.0, 40.0)})
    b.tick()
    _usar(monkeypatch, {"AAA": _df("2026-12-11", 30.0, 40.0, 40.0, sma5=35.0)})  # -40%, cierre bajo la SMA5
    assert b.tick()["cerradas_hoy"] == []
    assert len(b.load_state()["open_positions"]) == 1


def test_sale_a_las_15_sesiones_una_sola_vez_por_fecha(monkeypatch):
    _usar(monkeypatch, {"AAA": _df("2026-12-01", 50.0, 5.0, 40.0)})
    b.tick()
    for i in range(2, 16):
        _usar(monkeypatch, {"AAA": _df(f"2026-12-{i:02d}", 50.0, 40.0, 40.0, sma5=60.0)})
        b.tick(); b.tick()
    assert len(b.load_state()["open_positions"]) == 1
    _usar(monkeypatch, {"AAA": _df("2026-12-16", 50.0, 40.0, 40.0, sma5=60.0)})
    assert b.tick()["cerradas_hoy"][0][1] == "max_sesiones"
