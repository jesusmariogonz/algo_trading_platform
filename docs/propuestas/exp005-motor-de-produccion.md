# Propuesta — EXP-005 como motor de producción en Trading (Modelo B)

**Estado:** diagnóstico y propuesta de arquitectura, 2026-12-04. **No hay código
de producción escrito.** Requiere visto bueno del usuario en las decisiones de la
sección 4 antes de la etapa 2.

Encargo: una sola cartera EXP-005 (sin Modelo A de 30 días), evaluación diaria,
rebalanceo ordinario cada viernes al cierre con ejecución en la siguiente sesión,
trailing stop dinámico basado en ATR, controles de riesgo, y presentación con los
mismos componentes que Motor IBKR, Motor Paper y Benchmark. Modo de ejecución
inicial: paper/simulación. Live solo con configuración y autorización explícita.

## 1. Diagnóstico de la arquitectura actual (verificado en el código)

### Backend (`algo_trading_platform`)
- **Motor Paper** (`src/paper_trading/engine.py`, 743 líneas): simula un tick por
  día. Estado en `data/paper_trading/state.json` (por bucket: `cash`,
  `bench_shares`, `open_positions`, `closed_positions`, `peak_equity`,
  `day_start_equity`, `daily_loss_tripped_today`, `suspended`) e historial
  append-only en `history.json`. Se corre con `run_daily_tick.py` y se exporta
  con `export.py` a archivos JSON de `jesus-site/lib/`.
- **Motor IBKR en vivo** (`live_engine.py`, 1,185 líneas + `broker/ibkr_adapter.py`
  + API FastAPI `api/trading_api.py` en una VM detrás de `ibkr.jgonzalez.app`):
  mismo modelo de buckets, ejecuta órdenes en una cuenta paper de IBKR. Tiene
  reconciliación de posiciones, guardas de venta, stop contra precio en vivo
  (ADR 0042), corrida de mediodía solo de salidas (ADR 0043).
- **Benchmark Diversificado**: NO es un motor aparte; es un "bucket" más dentro del
  estado del motor paper (sin estrategias, blend fijo 40/30/20/10).
- **Buckets** (`screening/daily_signals.py: BUCKET_CONFIG`): `largo_plazo`,
  `mediano_plazo`, `riesgo_alto` + `benchmark_diversificado`. Cada uno con
  universo, `risk_pct`, estrategias, límites de riesgo (`RISK_LIMITS`), cash
  ocioso en un blend SPY/GLD.
- **Ya existe lo que el encargo pide en parte:** trailing stop por ATR que solo
  sube (`stop_price = max(anterior, nuevo)`, ADR 0007), circuit breakers
  (pérdida diaria bloquea entradas; drawdown de revisión suspende el bucket hasta
  reautorización manual, ADR 0008), fricción real (0.05% comisión + 0.05%
  slippage por lado, ADR 0011), registro de candidatos descartados, bitácora y
  histórico de operaciones, idempotencia del tick, calendario NYSE básico.
- **Cómo se programa hoy:** tareas programadas de Claude Code en una sesión
  persistente (apertura/mediodía/cierre del motor IBKR; tick del paper a las
  9:40 y 16:35 ET). Los cron de GitHub Actions llegan con horas de retraso y no
  sirven para esto.

### Frontend (`jesus-site`)
- `app/pulso-mercado/trading/page.js` → `TradingPublicoExplorer.js`: selector de
  motores (`MOTORES` = paper e ibkr, más Benchmark vía `data.benchmarkDiversificado`)
  y un `PanelMotor` con pestañas Dashboard / Portafolios / Operaciones.
- `lib/trading/public-snapshot.js` construye el snapshot público con
  `getTradingPublicSnapshot(fuente)` a partir de `paper-trading-snapshot.json` o
  `trading-snapshot-vivo.json`. Páginas por símbolo existen para símbolos de los
  dos motores.
- **EXP-005 hoy es un caso aparte:** vive en Research
  (`components/strategies/Exp005PaperPortfolio.js`), lee un JSON desde
  `raw.githubusercontent.com` con un modelo de datos distinto (cartera ponderada
  por dólares, sin acciones, stop ni costos). Para integrarlo como motor de primera
  clase hay que llevarlo al mismo modelo de datos de los demás.

### EXP-005 (`pulso-research-lab`)
- Selección: `prl.reverse_winners` (features, percentiles cross-sectional, bucket
  congelado) sobre el universo S&P 1500, datos del Release `data-*` con
  manifiesto/hashes y protecciones de datos (cobertura ≥95%, barra parcial, errores
  de precio). Estado: `run_paper_portfolio/estado.json`.

## 2. Propuesta de arquitectura

1. **Un solo "bucket" nuevo en el modelo existente, `exp005`,** con la misma forma
   de estado que los demás (`open_positions` con `shares`, `stop_price`,
   `initial_stop_price`; `closed_positions`; `peak_equity`; historial). Esto permite
   reutilizar `export.py`, `public-snapshot.js`, `PanelMotor`, `ModuloDashboard`,
   `ModuloPortafolios`, `ModuloOperaciones` y las páginas por símbolo sin crear
   componentes paralelos. El encargo dice "no crees buckets adicionales"; lo
   interpreto como "no partir EXP-005 en subcarteras ni agregar buckets al sistema
   de producción actual": es un motor adicional, no un bucket más de los tres.
   Se registra como motor (`exp005`) en `MOTORES`, no dentro de la tabla de 3
   buckets de producción.
2. **Módulo `src/paper_trading/exp005_engine.py`** con tres procesos:
   - Evaluación diaria: marcar a mercado, actualizar ATR y stops, detectar
     activaciones, gaps bajistas, datos faltantes; registrar decisiones. Sin
     rotación.
   - Rebalanceo (viernes tras el cierre): selección original, ranking, mantener/
     vender/comprar, asignación (efectivo, riesgo, liquidez, concentración),
     órdenes para la siguiente sesión.
   - Ejecución: las órdenes del viernes se ejecutan al **precio de apertura de la
     siguiente sesión** (de los datos, nunca el cierre del viernes) con slippage
     y comisión; todo en un libro de órdenes con estados (creada, ejecutada,
     rechazada) e idempotencia por id de orden.
3. **Stops:** tres niveles por posición (calculado, activo, ejecutado), persistentes
   y monótonos. Salidas por stop evaluadas a diario (salida extraordinaria sin
   esperar al viernes). En paper la ejecución del stop usa el precio realista
   (apertura/gap), no el nivel del stop, y se registra la diferencia.
4. **Estado de emergencia:** suspende nuevas compras ante datos incompletos
   (cobertura, barra parcial, precios anómalos) o anomalías de ejecución; reutiliza
   la mecánica de `suspended` de los buckets.
5. **Modos:** `estado_motor = produccion`, `modo_ejecucion = paper` (campo
   explícito; `live` quedaría bloqueado por bandera de configuración y requiere
   autorización explícita). Broker en este modo: ninguno.
6. **Scheduler:** tarea programada de la sesión persistente (la vía que sí
   dispara a tiempo): tick diario después del cierre y una corrida de rebalanceo
   los viernes, con verificación de fecha/hora/cobertura, calendario de festivos y
   recuperación (reintentos; si falla no se asume ejecución).
7. **Frontend:** `exp005` como cuarto botón del selector con el mismo `PanelMotor`;
   columnas adicionales (ATR, stop calculado/activo/ejecutado, distancia al stop,
   estado mantener/vigilar/salida) añadidas de forma compatible; registro de
   decisiones en la pestaña/bitácora existente. Los otros motores no cambian.
8. **Historial:** el paper portfolio actual (cartera de 30 días, estado y workflows
   de `pulso-research-lab`) NO se borra; queda como registro histórico y sigue
   corriendo hasta que el motor nuevo esté validado y se autorice el cambio.

## 3. Puntos de diseño que cambian el resultado (hay que fijarlos antes de ver datos)

- **El stop ATR NO está validado.** Los stops por porcentaje que se probaron sobre
  este mismo bucket redujeron mucho el rendimiento sin dar la protección esperada
  (volatilidad diaria 5-8%: el ruido normal los rompe). Un stop ATR con multiplicador
  alto se parecerá a un stop ancho (protege poco); con multiplicador bajo, a uno
  apretado (rendimiento cercano a 0). La etapa 1 existe para medir esto.
- **Tamaño por riesgo vs. cartera de ~60 nombres:** con acciones de volatilidad ~120%
  anual, un tamaño por riesgo (p. ej. 1% por posición con stop a varios ATR)
  produce posiciones pequeñas y mucho efectivo; la cartera deja de parecerse a la
  de EXP-005 (60 posiciones iguales, 100% invertida). Es una decisión de diseño:
  número máximo de posiciones, peso máximo, riesgo por posición, qué hacer con el
  efectivo (¿blend SPY/GLD como los otros motores?).
- **Más rotación = más costo:** el rebalanceo semanal con compras/ventas de varias
  decenas de nombres puede costar mucho (a ciclos cortos, 0.5%-1% por vuelta ya
  iguala al SPY). Se mide en la etapa 1.
- **Mismo universo:** EXP-005 usa el S&P 1500 (~1,500 símbolos); los motores actuales
  usan 26-143 símbolos y su propia descarga. Ver decisión de datos abajo.

## 4. Decisiones que necesito del usuario

1. **Datos del motor:** (a) consumir el Release de datos de `pulso-research-lab`
   (hash, protecciones ya construidas; recomendado) o (b) descargar el universo
   completo desde `algo_trading_platform` (otro pipeline de ~1,500 símbolos).
2. **Dónde vive el código de selección:** (a) copia autocontenida y probada con
   paridad contra `prl.reverse_winners` dentro de `algo_trading_platform`
   (recomendado: ese repo no depende del otro; riesgo: dos copias de la lógica) o
   (b) que el motor corra en `pulso-research-lab` y solo exporte el estado.
3. **Tamaño de posición y límites** (máximo de posiciones, peso máximo por
   posición, riesgo por posición, efectivo al blend): se propondrán valores
   conservadores en el pre-registro de la etapa 1 para su revisión; no se
   ajustarán después de ver resultados.
4. **Interpretación de "no crear buckets adicionales":** ver 2.1 (motor
   adicional `exp005` con la forma de estado de un bucket, no un bucket nuevo
   dentro de los 3 de producción).

## 5. Etapas
0. Este diagnóstico (hecho). 1. Validación del stop ATR (pre-registro bloqueado con
commit antes de correr; puede concluir que no mejora). 2. Motor y pruebas. 3.
Integración en el sitio. 4. Scheduler, monitoreo, ADR y resumen final. Ningún
cambio en producción hasta la confirmación del usuario tras la etapa 1.

## 6. Limitaciones que se mantienen
El trailing stop no garantiza capital ni una pérdida máxima: gaps, suspensiones y
falta de liquidez pueden producir pérdidas mayores. Los resultados de simulación
usan acciones actuales del S&P 1500 (sesgo de supervivencia) y no son una promesa
de rendimiento. La estrategia lleva muy pocas sesiones en vivo y su veredicto de
investigación original es INCONCLUSIVE.
