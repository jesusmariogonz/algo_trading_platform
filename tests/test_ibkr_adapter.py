"""Tests del adapter de IBKR usando un IB falso (sin red, sin Gateway
real) — valida la lógica del adapter en CI; la conexión real contra
Gateway se prueba a mano en la VM (ver docs/adr/0022)."""

import pytest

from src.broker import ibkr_adapter


class _OrderStatusFalso:
    def __init__(self, status: str, avg_fill_price: float = 0.0):
        self.status = status
        self.avgFillPrice = avg_fill_price


class _TradeFalso:
    def __init__(self, status: str, avg_fill_price: float = 0.0, done_after_n_updates: int = 0, fills=None):
        self.orderStatus = _OrderStatusFalso(status, avg_fill_price)
        self._updates_restantes = done_after_n_updates
        self.fills = fills if fills is not None else []

    def isDone(self) -> bool:
        return self._updates_restantes <= 0

    def tick(self):
        self._updates_restantes -= 1


class _ExecucionFalsa:
    def __init__(self, shares, price):
        self.shares = shares
        self.price = price


class _FillFalso:
    def __init__(self, shares, price):
        self.execution = _ExecucionFalsa(shares, price)


class _TickerFalso:
    def __init__(self, market_price, close=0.0):
        self._market_price = market_price
        self.close = close

    def marketPrice(self):
        return self._market_price


class _IBFalso:
    """Simula lo mínimo de ib_async.IB que usa el adapter."""

    def __init__(
        self, trade: _TradeFalso, cuentas=None, resumen=None, posiciones=None,
        posiciones_tras_orden=None, account_values=None, ticker=None,
    ):
        self._trade = trade
        self._cuentas = cuentas if cuentas is not None else ["DUR123456"]
        self._resumen = resumen if resumen is not None else []
        self._posiciones = posiciones if posiciones is not None else []
        self._posiciones_tras_orden = posiciones_tras_orden
        self._account_values = account_values if account_values is not None else []
        self._ticker = ticker if ticker is not None else _TickerFalso(0.0)
        self._orden_colocada = False

    def accountValues(self):
        return self._account_values

    def qualifyContracts(self, contrato):
        pass

    def placeOrder(self, contrato, orden):
        self._orden_colocada = True
        return self._trade

    def waitOnUpdate(self, timeout=None):
        self._trade.tick()

    def sleep(self, seconds):
        pass

    def reqTickers(self, contrato):
        return [self._ticker]

    def managedAccounts(self):
        return self._cuentas

    def accountSummary(self):
        return self._resumen

    def positions(self):
        if self._orden_colocada and self._posiciones_tras_orden is not None:
            return self._posiciones_tras_orden
        return self._posiciones


class _ItemResumenFalso:
    def __init__(self, tag, value, currency=""):
        self.tag = tag
        self.value = value
        self.currency = currency


class _AccountValueFalso:
    def __init__(self, tag, value, currency):
        self.tag = tag
        self.value = value
        self.currency = currency


class _ContratoFalso:
    def __init__(self, symbol, sec_type="STK"):
        self.symbol = symbol
        self.secType = sec_type


class _PosicionFalsa:
    def __init__(self, symbol, shares, sec_type="STK", avg_cost=0.0):
        self.contract = _ContratoFalso(symbol, sec_type)
        self.position = shares
        self.avgCost = avg_cost


def test_ejecutar_orden_mercado_devuelve_fill_cuando_se_llena():
    trade = _TradeFalso("Filled", avg_fill_price=123.45, done_after_n_updates=2)
    ib = _IBFalso(trade)

    fill = ibkr_adapter.ejecutar_orden_mercado(ib, "AAPL", "BUY", 10)

    assert fill.symbol == "AAPL"
    assert fill.accion == "BUY"
    assert fill.shares == 10
    assert fill.precio_promedio == 123.45


def test_ejecutar_orden_mercado_lanza_error_si_no_se_llena():
    trade = _TradeFalso("Cancelled", done_after_n_updates=1)
    ib = _IBFalso(trade, posiciones=[], posiciones_tras_orden=[])  # la cuenta no cambió: de verdad no se llenó

    with pytest.raises(ibkr_adapter.OrdenNoLlenada):
        ibkr_adapter.ejecutar_orden_mercado(ib, "AAPL", "BUY", 10)


def test_ejecutar_orden_mercado_usa_fills_reales_aunque_el_status_diga_cancelada():
    """Bug real documentado en ADR 0031/0032: ib_async puede reportar
    'Cancelled'/'Inactive' para una orden que SÍ se ejecutó en IBKR —
    si trade.fills trae ejecuciones reales, hay que confiar en esas,
    no en el status."""
    trade = _TradeFalso(
        "Cancelled", done_after_n_updates=1,
        fills=[_FillFalso(10, 123.45)],
    )
    ib = _IBFalso(trade)

    fill = ibkr_adapter.ejecutar_orden_mercado(ib, "AAPL", "BUY", 10)

    assert fill.shares == 10
    assert fill.precio_promedio == 123.45


def test_ejecutar_orden_mercado_promedia_fills_parciales():
    trade = _TradeFalso(
        "Cancelled", done_after_n_updates=1,
        fills=[_FillFalso(6, 100.0), _FillFalso(4, 102.0)],
    )
    ib = _IBFalso(trade)

    fill = ibkr_adapter.ejecutar_orden_mercado(ib, "AAPL", "BUY", 10)

    assert fill.shares == 10
    assert fill.precio_promedio == pytest.approx((6 * 100.0 + 4 * 102.0) / 10)


def test_ejecutar_orden_mercado_detecta_fill_real_por_cambio_de_posicion():
    """Sin fills reportados y sin status 'Filled', pero la posición
    real de la cuenta sí cambió lo esperado — se trata como llenada,
    usando el precio de mercado actual como aproximación."""
    trade = _TradeFalso("Inactive", done_after_n_updates=1, fills=[])
    ib = _IBFalso(
        trade,
        posiciones=[_PosicionFalsa("AAPL", 0)],
        posiciones_tras_orden=[_PosicionFalsa("AAPL", 10)],
        ticker=_TickerFalso(market_price=150.0),
    )

    fill = ibkr_adapter.ejecutar_orden_mercado(ib, "AAPL", "BUY", 10)

    assert fill.shares == 10
    assert fill.precio_promedio == 150.0


def test_ejecutar_orden_mercado_rechaza_accion_invalida():
    ib = _IBFalso(_TradeFalso("Filled"))
    with pytest.raises(ValueError):
        ibkr_adapter.ejecutar_orden_mercado(ib, "AAPL", "HOLD", 10)


def test_ejecutar_orden_mercado_rechaza_shares_menor_a_uno():
    ib = _IBFalso(_TradeFalso("Filled"))
    with pytest.raises(ValueError):
        ibkr_adapter.ejecutar_orden_mercado(ib, "AAPL", "BUY", 0)


def test_cuenta_activa_devuelve_la_primera_cuenta_administrada():
    ib = _IBFalso(_TradeFalso("Filled"), cuentas=["DUR328470"])
    assert ibkr_adapter.cuenta_activa(ib) == "DUR328470"


def test_cuenta_activa_lanza_error_si_no_hay_cuentas():
    ib = _IBFalso(_TradeFalso("Filled"), cuentas=[])
    with pytest.raises(RuntimeError):
        ibkr_adapter.cuenta_activa(ib)


def test_equity_de_cuenta_lee_net_liquidation():
    resumen = [
        _ItemResumenFalso("TotalCashValue", "1000.00"),
        _ItemResumenFalso("NetLiquidation", "1866.36"),
    ]
    ib = _IBFalso(_TradeFalso("Filled"), resumen=resumen)
    assert ibkr_adapter.equity_de_cuenta(ib) == 1866.36


def test_equity_de_cuenta_lanza_error_si_falta_net_liquidation():
    ib = _IBFalso(_TradeFalso("Filled"), resumen=[])
    with pytest.raises(RuntimeError):
        ibkr_adapter.equity_de_cuenta(ib)


def test_equity_de_cuenta_usd_lee_net_liquidation_by_currency_en_usd():
    account_values = [
        _AccountValueFalso("NetLiquidationByCurrency", "18866.36", "MXN"),
        _AccountValueFalso("NetLiquidationByCurrency", "1023.45", "USD"),
        _AccountValueFalso("NetLiquidationByCurrency", "1050.00", "BASE"),
    ]
    ib = _IBFalso(_TradeFalso("Filled"), account_values=account_values)
    assert ibkr_adapter.equity_de_cuenta_usd(ib) == 1023.45


def test_equity_total_usd_convierte_la_base_mxn_e_ignora_el_segmento_usd():
    resumen = [_ItemResumenFalso("NetLiquidation", "100000.0", "MXN")]
    account_values = [_AccountValueFalso("NetLiquidationByCurrency", "252.22", "USD")]
    ib = _IBFalso(_TradeFalso("Filled"), resumen=resumen, account_values=account_values)
    assert ibkr_adapter.equity_total_usd(ib, lambda: 20.0) == 5000.0


def test_equity_total_usd_no_convierte_si_la_base_ya_es_usd():
    ib = _IBFalso(_TradeFalso("Filled"), resumen=[_ItemResumenFalso("NetLiquidation", "1866.36", "USD")])
    assert ibkr_adapter.equity_total_usd(ib, lambda: pytest.fail("no debe pedir tipo de cambio")) == 1866.36


def test_equity_total_usd_lanza_error_con_moneda_base_desconocida():
    ib = _IBFalso(_TradeFalso("Filled"), resumen=[_ItemResumenFalso("NetLiquidation", "100.0", "EUR")])
    with pytest.raises(RuntimeError):
        ibkr_adapter.equity_total_usd(ib, lambda: 20.0)


def test_equity_total_usd_lanza_error_si_falta_net_liquidation():
    with pytest.raises(RuntimeError):
        ibkr_adapter.equity_total_usd(_IBFalso(_TradeFalso("Filled"), resumen=[]), lambda: 20.0)


def test_equity_de_cuenta_usd_lanza_error_si_no_hay_desglose_en_usd():
    account_values = [_AccountValueFalso("NetLiquidationByCurrency", "18866.36", "MXN")]
    ib = _IBFalso(_TradeFalso("Filled"), account_values=account_values)
    with pytest.raises(RuntimeError):
        ibkr_adapter.equity_de_cuenta_usd(ib)


def test_precio_en_vivo_usa_market_price():
    ib = _IBFalso(_TradeFalso("Filled"), ticker=_TickerFalso(market_price=123.45, close=120.0))
    assert ibkr_adapter.precio_en_vivo(ib, "VOO") == 123.45


def test_precio_en_vivo_cae_al_close_del_ticker_si_no_hay_market_price():
    ib = _IBFalso(_TradeFalso("Filled"), ticker=_TickerFalso(market_price=0.0, close=118.2))
    assert ibkr_adapter.precio_en_vivo(ib, "VOO") == 118.2


def test_precio_en_vivo_cae_al_close_si_market_price_es_nan():
    ib = _IBFalso(_TradeFalso("Filled"), ticker=_TickerFalso(market_price=float("nan"), close=118.2))
    assert ibkr_adapter.precio_en_vivo(ib, "VOO") == 118.2


def test_precio_en_vivo_devuelve_none_si_todo_es_nan():
    ib = _IBFalso(_TradeFalso("Filled"), ticker=_TickerFalso(market_price=float("nan"), close=float("nan")))
    assert ibkr_adapter.precio_en_vivo(ib, "VOO") is None


def test_precio_en_vivo_devuelve_none_si_no_hay_ningun_precio_disponible():
    ib = _IBFalso(_TradeFalso("Filled"), ticker=_TickerFalso(market_price=0.0, close=0.0))
    assert ibkr_adapter.precio_en_vivo(ib, "VOO") is None


def test_posiciones_reales_agrupa_por_symbol_y_filtra_no_acciones():
    posiciones = [
        _PosicionFalsa("AAPL", 10),
        _PosicionFalsa("AAPL", 5),
        _PosicionFalsa("MSFT", 3),
        _PosicionFalsa("GLD", 2, sec_type="CASH"),  # no es STK, se ignora
    ]
    ib = _IBFalso(_TradeFalso("Filled"), posiciones=posiciones)

    out = ibkr_adapter.posiciones_reales(ib)

    assert out == {"AAPL": 15, "MSFT": 3}


def test_posiciones_reales_con_costo_devuelve_shares_y_costo_promedio():
    posiciones = [_PosicionFalsa("AAPL", 10, avg_cost=150.0), _PosicionFalsa("MSFT", 3, avg_cost=300.0)]
    ib = _IBFalso(_TradeFalso("Filled"), posiciones=posiciones)

    out = ibkr_adapter.posiciones_reales_con_costo(ib)

    assert out == {
        "AAPL": {"shares": 10, "avg_cost": 150.0},
        "MSFT": {"shares": 3, "avg_cost": 300.0},
    }


def test_posiciones_reales_con_costo_pondera_lotes_del_mismo_symbol():
    posiciones = [_PosicionFalsa("AAPL", 10, avg_cost=100.0), _PosicionFalsa("AAPL", 10, avg_cost=120.0)]
    ib = _IBFalso(_TradeFalso("Filled"), posiciones=posiciones)

    out = ibkr_adapter.posiciones_reales_con_costo(ib)

    assert out["AAPL"]["shares"] == 20
    assert out["AAPL"]["avg_cost"] == pytest.approx(110.0)


def test_conectar_reintenta_tras_timeout_transitorio_y_al_final_conecta(monkeypatch):
    intentos = []

    class _IBConTimeoutTransitorio:
        def connect(self, host, port, clientId, timeout):
            intentos.append(1)
            if len(intentos) < 3:
                raise TimeoutError()

    monkeypatch.setattr(ibkr_adapter, "IB", _IBConTimeoutTransitorio)
    monkeypatch.setattr(ibkr_adapter.time, "sleep", lambda _: None)

    ib = ibkr_adapter.conectar()

    assert len(intentos) == 3
    assert isinstance(ib, _IBConTimeoutTransitorio)


def test_conectar_lanza_el_ultimo_error_si_agota_los_reintentos(monkeypatch):
    intentos = []

    class _IBSiempreFalla:
        def connect(self, host, port, clientId, timeout):
            intentos.append(1)
            raise TimeoutError("Gateway no responde")

    monkeypatch.setattr(ibkr_adapter, "IB", _IBSiempreFalla)
    monkeypatch.setattr(ibkr_adapter.time, "sleep", lambda _: None)

    with pytest.raises(TimeoutError):
        ibkr_adapter.conectar()

    assert len(intentos) == ibkr_adapter.CONNECT_REINTENTOS


def test_conectar_no_reintenta_si_el_primer_intento_ya_conecta(monkeypatch):
    intentos = []

    class _IBConectaAlPrimero:
        def connect(self, host, port, clientId, timeout):
            intentos.append(1)

    dormido = []
    monkeypatch.setattr(ibkr_adapter, "IB", _IBConectaAlPrimero)
    monkeypatch.setattr(ibkr_adapter.time, "sleep", lambda s: dormido.append(s))

    ibkr_adapter.conectar()

    assert len(intentos) == 1
    assert dormido == []


def test_sell_no_manda_la_orden_si_la_cuenta_no_tiene_las_acciones():
    ib = _IBFalso(_TradeFalso("Filled", avg_fill_price=50.0), posiciones=[])
    with pytest.raises(ibkr_adapter.OrdenNoLlenada, match="no se vende en corto"):
        ibkr_adapter.ejecutar_orden_mercado(ib, "KO", "SELL", 2)
    assert ib._orden_colocada is False


def test_sell_no_manda_la_orden_si_la_cuenta_tiene_menos_acciones_de_las_pedidas():
    ib = _IBFalso(_TradeFalso("Filled", avg_fill_price=50.0), posiciones=[_PosicionFalsa("KO", 1)])
    with pytest.raises(ibkr_adapter.OrdenNoLlenada):
        ibkr_adapter.ejecutar_orden_mercado(ib, "KO", "SELL", 2)
    assert ib._orden_colocada is False


def test_sell_con_posicion_suficiente_si_manda_la_orden():
    ib = _IBFalso(_TradeFalso("Filled", avg_fill_price=50.0), posiciones=[_PosicionFalsa("KO", 2)])
    fill = ibkr_adapter.ejecutar_orden_mercado(ib, "KO", "SELL", 2)
    assert ib._orden_colocada is True
    assert fill.precio_promedio == 50.0


class _FillEjecucionFalso:
    def __init__(self, sec_type, symbol, side, shares, price):
        self.contract = type("C", (), {"secType": sec_type, "symbol": symbol})()
        self.execution = type("E", (), {"side": side, "shares": shares, "price": price})()
        self.time = "2026-12-01 09:30:01"


def test_ejecuciones_de_hoy_devuelve_solo_acciones_con_lado_y_precio():
    class _IBConEjecuciones:
        def reqExecutions(self):
            return [
                _FillEjecucionFalso("STK", "KO", "SLD", 2, 95.3),
                _FillEjecucionFalso("CASH", "EUR", "BOT", 1000, 1.05),
            ]

    resultado = ibkr_adapter.ejecuciones_de_hoy(_IBConEjecuciones())

    assert resultado == [{"symbol": "KO", "lado": "SLD", "shares": 2.0, "precio": 95.3, "hora": "2026-12-01 09:30:01"}]
