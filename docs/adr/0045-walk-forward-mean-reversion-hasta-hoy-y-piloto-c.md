# ADR 0045 — Walk-forward de Mean Reversion RSI(2) con datos hasta hoy y piloto C (salida clásica)

## Contexto
El piloto A (ADR 0044) casi nunca entra: la señal de salida original (`close < sma_5` del día anterior) pisa a la de
entrada y solo ~11% de los días-símbolo que cumplen RSI(2)<10 con close>SMA200 terminan en compra (245 de 2,142 en los datos
de 2 años del repo; el 15-dic hubo 18 símbolos calificados y 0 entradas). Esperar al piloto tomaría meses. El usuario pidió
(2026-12-15): (1) una prueba histórica walk-forward con datos hasta hoy que zanje el ADR 0026 vs EXP-008, y (3) una variante nueva
con la salida clásica de Connors, "cierre por encima de la SMA5".

## Qué se hizo
1. **Walk-forward en `pulso-research-lab`** (`experiments/EXPLORATORIO-mean-reversion-walkforward/`), pre-registrado antes de
   correr (commit `0c560f5`), con datos de Yahoo CONGELADOS (parquet + SHA-256) para que no se repita el problema del ADR 0026
   ("los datos de entonces" perdidos). Compara A_orig, B y C, ejecución al cierre y a la apertura siguiente, 32 ventanas rodantes de 6
   meses (paso 4) desde 2016 y las 5 ventanas del ADR 0026 más la cola hasta hoy. Resultado completo en `RESULTADO.md` de ese directorio.
2. **Piloto C** (`src/paper_trading/pilot_mean_reversion_c.py`, 6 pruebas): entrada con prioridad (como B), salida cuando el cierre
   supera su SMA5 o a las 15 sesiones, sin stop ATR (el clásico no lo tiene; el 2% de riesgo se dimensiona con 2×ATR solo como referencia).
   Estado en `data/paper_trading_pilot/mean_reversion_c_state.json`; 100% aislado de IBKR y de los 3 buckets, como A y B.

## Hallazgos (ver el RESULTADO.md para las cifras completas)
- **Ninguna variante cumple la regla de evidencia fijada de antemano** (Sharpe OOS rodante > 0.5, ≥ 70% de ventanas positivas e IC 95% por
  bloques de mes que excluya 0), y eso con sesgo de supervivencia a su favor. Conclusión: sin evidencia suficiente, no "demostrado que no funciona".
- **ADR 0026 vs EXP-008:** en las mismas 5 ventanas, la réplica A_orig da Sharpe promedio −0.21 (ADR 0026: −0.03; EXP-008: ≈ +0.85) y reproduce
  la mala ventana 3 (jul-25→ene-26). Los datos de hoy respaldan al ADR 0026, no a EXP-008. **No se puede decir que la contradicción esté zanjada:**
  las implementaciones no son idénticas y no se reprodujo el conteo de operaciones del ADR 0026 (157 en 36 meses vs. 676 aquí).
- **La variante C (salida clásica) fue la peor en el histórico largo:** −0.03% neto por operación, factor de ganancia 0.97, pérdida de hasta −77% en una
  operación sin stop. Genera más operaciones (6,896 vs 2,735 de A), que es lo que buscaba el usuario, pero sin ventaja neta de costos.
- **La ejecución al cierre de la señal infla los resultados:** a la apertura del día siguiente B y C pasan a negativo.

## Decisión
El piloto C se crea porque el usuario lo pidió explícitamente y es solo papel; **no cambia ningún bucket de producción ni `allocation.py`**. Se deja
registrado que la evidencia histórica no lo respalda. Los pilotos A, B y C se interpretan como muestra hacia adelante, no como validación.
