# Factibilidad de migrar el motor de IBKR a eToro (2026-11-30)

Investigación disparada por la pregunta del usuario tras conectar su
cuenta real de eToro vía el conector MCP (OAuth, solo lectura) y
considerar migrar el motor de trading automatizado completo. Contesta
las 4 preguntas abiertas que quedaron tras la primera conversación
sobre el tema, con datos reales de la API de eToro (no supuestos) y
una re-corrida real de los walk-forward existentes.

## 1. ¿Acciones reales o CFD?

**Reales**, con evidencia fuerte: de 143 instrumentos consultados,
ninguno permite apalancamiento >1x ni venta en corto
(`allowedLeveragesShort` vacío en el 100%), y >95% exige `W-8BEN` (el
formulario fiscal de EE.UU. que solo aplica si posees de verdad el
valor subyacente). Esto es compatible con tus 3 estrategias actuales
(todas long-only), así que no se pierde capacidad real al migrar en
ese sentido.

## 2. ¿Están disponibles los símbolos de tus 3 buckets?

Mapeo completo y verificado en `symbol_mapping.json` (143/143
resueltos). Dos hallazgos:

- **5 colisiones de ticker con tokens cripto**, silenciosas (sin
  ningún error): `T`, `S`, `ABT`, `CVX`, `W` resuelven a Threshold
  Network / Sonic / Arcblock / Convex Finance / Wormhole en vez de
  AT&T / SentinelOne / Abbott / Chevron / Wayfair. Se corrigen con el
  sufijo `.US`. **Cualquier automatización por ticker literal
  compraría el activo equivocado en 5 de 143 casos.**
- `DBC` (Invesco DB Commodity Index) no existe en eToro; se usa `PDBC`
  como sustituto más cercano, no idéntico.

## 3. Modelo de costos: ¿sobrevive el edge con el spread real?

Spread real medido sobre los 143 símbolos (30-nov-2026): **mediana
0.19%, promedio 0.51%**, hasta 2.93% en nombres menos líquidos (ETN,
CAT, RTX). Se re-corrieron los 3 walk-forward de producción
(`src/backtesting/walk_forward.py`, 4 ventanas, datos sin cambiar)
bajo 3 escenarios: el costo asumido actual (0.05% comisión + 0.05%
slippage), y dos escenarios de eToro real (comisión 0%, slippage =
spread mediana / spread promedio — eToro no cobra comisión en
acciones reales, el costo completo es cruzar el spread).

| Estrategia (bucket) | Consistencia asumida | Consistencia eToro mediana | Consistencia eToro promedio | Ventana 4 (más reciente) |
|---|---|---|---|---|
| Time-Series Momentum (Largo Plazo) | 2/4 | 2/4 | 2/4 | **2.11% → 1.51% → -0.75%** (cambia de signo) |
| Trend Following (Mediano Plazo) | 3/4 | 3/4 | 2/4 | 2.45% → 2.26% → 1.53% (se erosiona ~38%, no cambia de signo) |
| Momentum Breakout (Riesgo Alto) | 1/4 (ya con alerta) | 1/4 | 0/4 | -0.68% → -0.86% → -1.54% (ya negativo, empeora) |

**Hallazgo central: en Largo Plazo, la ventana más reciente (la más
relevante para una decisión de hoy) pasa de positiva a negativa** bajo
el costo promedio real de eToro. Ninguna estrategia mejora con el
costo real; todas se erosionan o empeoran. Esto es consistente con
(no contradice) el resultado ya documentado en EXP-003 de
`pulso-research-lab`: ninguno de los 3 buckets mostró ventaja
distinguible del azar en DSR/placebo incluso al costo más bajo ya
asumido — un costo real más alto no puede ayudar a un edge que ya no
se podía distinguir del azar.

## 4. Estado de IBKR

Sin cambios: cuenta "en trámite", sigue pendiente confirmar si su Web
API permite automatización headless sin TWS/Gateway corriendo (ver
`docs/roadmap.md`). No es un camino limpio tampoco — tiene su propio
bloqueo sin resolver, independiente de todo lo de arriba.

## Conclusión

No se recomienda migrar el motor completo a eToro en este momento.
Las dos ventajas reales (sin VM, soporte en español) son válidas pero
no resuelven lo que importa: (a) un sistema automatizado necesita el
mapeo símbolo→instrumentId de `symbol_mapping.json`, nunca el ticker
como string — ya quedó construido y verificado si se retoma esto
después; (b) el costo real de eToro erosiona o invierte el edge de
los 3 buckets, que ya partían de un edge no validado estadísticamente
(EXP-003). Migrar cambiaría de broker sin resolver el problema real,
que es de la estrategia, no del bróker.

## Reproducibilidad

- `symbol_mapping.json`: generado con `mcp__etoro__get-instruments-overview`
  (conector OAuth real, cuenta `jesusmariogonz`), 30-nov-2026.
- Walk-forward: `python -m src.backtesting.walk_forward --strategy
  <trend_following|momentum_breakout|time_series_momentum> --windows 4
  --fees <0.0005|0.0> --slippage <0.0005|0.001856|0.005082>` — mismos
  datos de precios ya congelados del repo, solo cambian los parámetros
  de costo.
