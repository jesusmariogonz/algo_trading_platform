# ADR 0044 — Piloto aislado de Mean Reversion RSI(2), forward, $1,000

## Contexto

ADR 0019 agregó Mean Reversion RSI(2) como 4to bucket de producción
(35% del capital). ADR 0026 lo auditó con walk-forward rolling (5
ventanas, 6 meses OOS cada una) y encontró Sharpe OOS promedio
**-0.032**, 2/5 ventanas con pérdida, y mejora **monotónicamente
negativa** con más peso — la estrategia diluía el portafolio en vez de
ayudarlo. ADR 0027 ejecutó la reversión: se eliminó el bucket, se
restauró la proporción 13/10/7 original.

El 2026-12-06, una investigación en `pulso-research-lab` (EXP-008,
Portfolio Architecture & Risk Efficiency) corrió un walk-forward
equivalente sobre datos de hoy y encontró el resultado **opuesto**:
Sharpe OOS promedio ~0.85 (4/5 ventanas positivas), y una mejora
**monotónicamente positiva** con más peso — la combinación con más
peso en esta estrategia superaba a P0 en Calmar, CAGR y Max Drawdown a
la vez.

Esta contradicción directa, sobre la misma estrategia, no se pudo
resolver retroactivamente: ADR 0026/0027 nunca guardó un snapshot de
los precios que usó (lo documentan explícitamente como bandera sin
resolver — ver "Discrepancia sin resolver: +47.90% vs. +19.09%" en ADR
0026), y el código exacto de esa auditoría vivía en
`exploracion_2026_11/` (gitignored, ya perdido — ver ADR 0041). No hay
forma de comparar "los datos de entonces" contra "los datos de hoy"
porque "entonces" nunca quedó congelado.

## Decisión

Se crea un **piloto nuevo, forward, 100% aislado** —
`src/paper_trading/pilot_mean_reversion.py` — para generar evidencia
real hacia adelante en vez de seguir discutiendo el pasado
irreproducible. No reabre el bucket de producción ni toca
`allocation.py` (la proporción 13/10/7 sigue intacta).

- **Capital**: $1,000 virtuales, nuevos, nunca sacados de los 3 buckets
  de producción.
- **Solo motor simulado, nunca IBKR**: el módulo NO importa
  `src/screening/daily_signals.py` (`BUCKET_CONFIG`), ni
  `src/paper_trading/engine.py`, ni `live_engine.py` — esos tres
  comparten `BUCKET_CONFIG`, y `live_engine.py` itera ese diccionario
  para operar contra la cuenta paper de IBKR; agregar el piloto ahí lo
  habría filtrado al motor en vivo sin quererlo. Este piloto reusa solo
  la estrategia (`src/strategies/mean_reversion_rsi2.py`, sin modificar
  ni un parámetro) y el cargador de datos de solo lectura
  (`src/backtesting/run.py::load_universe`).
- **Mecánica fiel a como se validó**: mismo universo (119 símbolos,
  `config/universe_mean_reversion.txt`), mismo `risk_pct` (2%), misma
  fricción (0.1% por lado). **Sin** inversión de cash ocioso en
  benchmark y **sin** circuit breakers de pérdida diaria/drawdown — se
  decidió así a propósito: agregar controles nuevos truncaría el
  comportamiento de forma distinta a como el walk-forward (ninguno de
  los dos, ni el de ADR 0026 ni el de EXP-008) lo midió, y el objetivo
  de este piloto es replicar esa mecánica, no mejorarla.
- **Arregla el hueco que causó la contradicción**: guarda un snapshot
  fechado (`data/paper_trading_pilot/snapshots/<fecha>.json`) del
  último renglón de cada símbolo del universo, cada día que corre —
  para que una auditoría futura sí tenga un "antes" real contra el cual
  comparar, a diferencia de ADR 0026/0027.
- **Corre vía scheduled task separada**, después del tick de apertura
  de producción (9:40am ET) que ya refresca los datos — no se modificó
  ningún trigger existente.
- **Criterio de lectura**: igual que EXP-004/005/EXP-007 — mínimo 20-30
  señales ejecutadas antes de sacar cualquier conclusión; esta
  estrategia opera horizontes de 2-15 sesiones, puede tardar semanas en
  acumular eso. Ningún resultado de este piloto reabre el bucket de
  producción automáticamente.

## Qué NO decide este ADR

No reintroduce Mean Reversion RSI(2) a producción. No resuelve la
contradicción ADR 0026 vs. EXP-008 — la reconoce como irresoluble con
los datos existentes y propone la única salida real: medir hacia
adelante.
