# Metodologia de validacion empirica de rangos de compra institucional

Todas las cifras de este documento provienen de la ejecucion real de `src/validation/` (datos de mercado
yfinance ajustados por splits y dividendos, descargados el 2026-11-26; 13F-HR de SEC EDGAR via edgartools).
Reproducir con (PowerShell, desde la raiz del proyecto):

```
.\.venv\Scripts\python.exe -m src.validation.backtest_ranges
.\.venv\Scripts\python.exe -m src.validation.case_studies
.\.venv\Scripts\python.exe -m src.validation.scoring
```

## 1. Marco teorico y referencias

| Ancla / metodo | Fundamento | Referencia |
|---|---|---|
| Volume Profile (POC, VAL, VAH, HVN) | Aceptacion de precio por volumen; Value Area = 70 % del volumen | Steidlmayer & Koy, *Markets and Market Logic* (1986); Dalton, Jones & Dalton, *Mind Over Markets* |
| Anchored VWAP | Costo medio ponderado por volumen desde un evento estructural | Shannon, *Maximum Trading Gains With Anchored VWAP* (2023) |
| Order Blocks semanales no mitigados | Conceptos Smart Money, libreria `smartmoneyconcepts` | Implementacion de terceros; sin respaldo academico formal |
| ATR estructural | Unidad de ruido (ancho de bins y clusters) | Wilder, *New Concepts in Technical Trading Systems* (1978) |
| Bandas de regresion logaritmica | Canal de tendencia exponencial de largo plazo | Ajuste ln(P) = a + b t |
| Multiplos propios, DCF y margen de seguridad | Valor intrinseco y margen de seguridad | Graham & Dodd, *Security Analysis* (1934); Graham, *The Intelligent Investor* (1949); Damodaran, *Investment Valuation* |
| 13F-HR | Posiciones trimestrales de gestores con >= USD 100 M, presentadas hasta 45 dias tras el cierre; sin fecha de ejecucion | SEC, Form 13F (Section 13(f) Exchange Act), EDGAR |
| Form 4, codigo P | Compras de insiders en mercado abierto (Section 16(a)) | SEC EDGAR |
| STOCK Act | Divulgacion de operaciones de miembros del Congreso | STOCK Act (2012) |

## 2. Backtest walk-forward de rangos (`backtest_ranges.py`)

### 2.1 Construccion del rango sin look-ahead
* Cada 21 ruedas (~mensual) durante 10 anios (120 fechas por ticker) se recalcula el rango usando unicamente
  `df.iloc[:i+1]` (datos hasta la fecha t). Se reutiliza `src.levels.volume_liquidity` (Volume Profile 5 anios, AVWAP
  minimo 2 anios y minimo de la ultima correccion >= 20 %, Order Blocks semanales) y `bandas_log_regresion`, mas
  swing lows semanales macro (minimo de +-10 semanas, confirmado).
* **Zonas estrechas (defaults vigentes desde 2026-11-26; detalle y A/B en la seccion 8).** Cada ancla se estrecha
  antes de agrupar, siempre sobre estructura acumulada y nunca sobre el cierre del dia: las anclas puntuales (POC, VAL,
  VAH, AVWAP, swing, log-reg) valen +-0.25 ATR semanal (`ANCHO_PUNTUAL_ATR`); un HVN es el pico del nodo +-0.5 ATR
  (`HVN_SEMIANCHO_ATR`, dentro del nodo; antes el nodo completo); un Order Block mide como maximo 1.0 ATR y conserva su
  borde superior, que es el que toca primero el precio (`OB_ANCHO_MAX_ATR`, `OB_DESDE_TECHO`); ninguna ancla supera el
  tope de ancho del cluster (`ACOTAR_ANCLAS`).
* **Regla de banda (`FRAC_MIN_EN_BANDA = 0.5`):** se descarta toda ancla con menos del 50 % de su rango dentro de la banda
  de busqueda [-30 %, -0.5 %] bajo el precio (recortarla dejaria una astilla sin significado). Las anclas aceptadas se
  agrupan en clusters por fusion en cadena (`MODO_CLUSTER = "cadena"`) con ancho <= `ANCHO_MAX_CLUSTER_ATR = 2.0` ATR
  semanal **y** <= `ANCHO_MAX_CLUSTER_PCT = 5 %` del precio (el menor de ambos topes; antes 3 ATR y sin tope relativo).
  Rango primario = cluster con mas familias de ancla (volumen, AVWAP, OB, swing, log-reg), luego mas anclas, luego mas cercano.
* **Nucleo operativo ponderado por volumen (vigente desde 2026-12; A/B IS/OOS en 8.5):** el rango operativo (`lo`/`hi`,
  el que se ordena, se audita y se muestra) es el nucleo del cluster: la sub-ventana de centros de ancla mas estrecha que
  reune >= 60 % del peso, donde el peso de cada ancla es la densidad del perfil de volumen de 5 anios en su centro
  (`NUCLEO_PONDERACION = "volumen"`), con relleno de 0.1 ATR y ancho minimo de 0.3 ATR. El cluster completo se conserva
  en `lo_amplio`/`hi_amplio`. Las cifras de 8.2 son del diseno anterior (cluster completo). `MODO_CLUSTER = "ventana"`
  sigue disponible y sin uso.
* **Reproducir el diseno historico:** `params_zonas(**PARAMS_HISTORICOS)` (3 ATR, sin tope %, anclas sin acotar, HVN/OB
  completos, sin regla de banda) y pasarlo como `params=` a `backtest_ticker`. Las cifras del diseno historico solo se
  conservan, etiquetadas, en la seccion 8.
* Se **excluyen** P/E, EV/FCF y DCF de EDGAR del backtest: `valuation_floors._facts` devuelve el historico completo de hoy
  y no es point-in-time. `avwap_multiciclo` se invoca sin ticker para no consultar el 10-K actual.

### 2.2 Simulacion de la orden
Orden limite GTC en `r_sup`, vigencia 63 ruedas (las barras posteriores a la fecha de colocacion). Llenado en la primera rueda `k` con `Low <= r_sup`; entrada = min(Open del dia, r_sup). Las definiciones exactas siguientes son las de `evaluar_orden` (`backtest_ranges.py`).
* **Fill profundo (`<= r_inf`):** es `Low[k] <= r_inf`, evaluado **solo el dia del llenado** (`profunda`). No mira las ruedas posteriores: un precio que perfora `r_inf` despues del dia del llenado no cuenta como fill profundo (eso lo recoge el MAE, no esta columna). Esto explica en parte que la cifra sea baja (11.4 % en el pool; 5.9 % en el diseno historico, ver la seccion 8: con la zona mas estrecha `r_inf` queda mas cerca de `r_sup` y perforarlo el dia del llenado es mas facil).
* **Absorcion:** ventana = la vela del toque (`k`) **mas las 5 siguientes**, es decir 6 velas (`range(k, k + 5 + 1)`, truncada al final de los datos); donde este documento dice "5 ruedas desde el toque" se refiere a estas 5 posteriores al toque, ademas de la propia vela del toque. Una vela cuenta como absorcion si cumple a la vez: intersecta el rango (`Low <= r_sup` y `High >= r_inf`; no se exige que quede contenida en el), volumen > 1.35 x SMA(20) del volumen de las 20 ruedas **previas** (la propia vela no entra en la media), cierre en el tercio superior de la vela (`(Close - Low) / (High - Low) >= 2/3`) y `Close >= r_inf` (puede cerrar por encima de `r_sup`).
* **Bounce:** la meta es `High >= entrada x 1.05` y la invalidacion es el **minimo intradia** `Low < r_inf x (1 - 0.03)` (no el cierre). Se recorren las barras `k .. k + 20` (la del llenado y las 20 siguientes) en orden; si en una misma barra se cumplen ambas, cuenta como fallo (la invalidacion se evalua primero). Un llenado con gap cuyo Low ya cae bajo `r_inf - 3 %` el mismo dia es fallo inmediato. Solo se calcula si existen las 20 ruedas posteriores (censura por derecha).
* **Retorno forward** 20/60/120/252 ruedas = `Close[k + h] / entrada - 1`, solo si `k + h` existe en los datos (censura por derecha por horizonte: de ahi n = 229 y 214 a 120 y 252 ruedas). **MAE** = `min(Low[k .. k + h]) / entrada - 1` a 60 y 252 ruedas.
* **Linea base:** compra al Close de cada fecha de rebalanceo con los mismos horizontes. `resumen` la calcula sobre **todas** las fechas de rebalanceo con horizonte disponible (sin filtrar por existencia de rango ni por ventana de vida completa), por lo que su n no coincide con el de los llenados.

### 2.3 Resultados (AAPL, MSFT, META, OXY, GOOGL, UNH; 682 ordenes validas, 237 llenadas; zonas estrechas vigentes)

Tasas (ordenes con rango y ventana de vida completa; 720 fechas, de las que 20 sin rango y 4 sin ventana completa):

| Ticker | Ordenes | Fills | Fill rate | Fill profundo (<= r_inf) | Dias a fill | Absorcion | Bounce |
|---|---|---|---|---|---|---|---|
| AAPL | 115 | 33 | 28.7 % | 9.1 % | 18.4 | 24.2 % | 60.6 % |
| GOOGL | 107 | 24 | 22.4 % | 4.2 % | 17.2 | 45.8 % | 79.2 % |
| META | 114 | 49 | 43.0 % | 20.4 % | 15.2 | 28.6 % | 55.1 % |
| MSFT | 113 | 21 | 18.6 % | 4.8 % | 13.4 | 38.1 % | 61.9 % |
| OXY | 116 | 69 | 59.5 % | 11.6 % | 11.8 | 14.5 % | 58.0 % |
| UNH | 117 | 41 | 35.0 % | 9.8 % | 17.9 | 41.5 % | 63.4 % |
| **POOL** | 682 | 237 | **34.8 %** | 11.4 % | 15.1 | **28.7 %** | **61.2 %** |

Retornos forward (pool; media / mediana de fills vs linea base):

| Horizonte | n fills | Media fill | Mediana fill | Media base | Mediana base |
|---|---|---|---|---|---|
| 20 ruedas | 237 | 2.5 % | 2.6 % | 1.9 % | 2.3 % |
| 60 ruedas | 236 | 6.8 % | 6.3 % | 5.7 % | 5.1 % |
| 120 ruedas | 230 | 13.8 % | 11.1 % | 11.1 % | 11.1 % |
| 252 ruedas | 215 | 27.8 % | 23.3 % | 24.2 % | 22.5 % |

MAE (pool): a 60 ruedas media -12.2 % / mediana -9.1 % (base: mediana -6.6 %); a 252 ruedas media -21.1 % / mediana -15.9 % (base: mediana -11.9 %).

Por ticker (mediana de retorno desde el fill a 60 / 120 / 252 ruedas): AAPL 12.2 / 21.5 / 35.3 %; GOOGL 13.8 / 23.9 / 41.9 %; META 3.7 / 8.6 / 27.3 %; MSFT 5.6 / 26.7 / 31.6 %; OXY 0.1 / -2.5 / 3.6 %; UNH 6.3 / 11.7 / 13.7 %. MAE60 mediana por ticker: AAPL -5.7 %, GOOGL -6.7 %, META -14.2 %, MSFT -9.0 %, OXY -9.3 %, UNH -9.7 %.

Lectura: comprar en el rango mejora la media de retorno frente a la base (+1.1 pp a 60 ruedas, +3.6 pp a 252), pero la
**mediana a 252 ruedas esta a menos de 1 pp de la base (23.3 % vs 22.5 %)**, la mediana a 120 ruedas coincide con la base
(11.1 % vs 11.1 %) y la **MAE es sistematicamente peor** (el rango "cae" hasta el nivel: se compra tras una caida y el
precio sigue cediendo antes de rebotar; META y UNH tienen MAE60 mediana de -14.2 % y -9.7 %). OXY muestra mediana
negativa a 120 ruedas y casi nula a 60 y 252. La ventaja se concentra en las medias y en AAPL/GOOGL/MSFT (tendencia alcista del periodo); no hay
evidencia estadistica independiente de alfa por si sola. Frente al diseno historico (seccion 8) la ventaja en media se
redujo (+1.1 frente a +3.3 pp a 60 ruedas) y el bounce bajo 5.7 pp en este pool, en parte por una razon mecanica (la
invalidacion `r_inf x 0.97` esta ahora mas cerca de la entrada); no se interpreta como mejora ni como deterioro
demostrados.

### 2.4 Nota sobre el tamano de muestra: 237 llenados en 2.3 frente a 236 en la calibracion de 4
Las dos cifras provienen de filtros distintos sobre las mismas 720 filas de ordenes (6 tickers x 120 fechas):
* `resumen` (tablas de 2.3) solo cuenta ordenes con rango y **ventana de vida completa** (`ventana_completa`: la barra de colocacion + 63 ruedas existe en los datos): 682 ordenes validas, **237 llenadas**.
* `evidencia` y `tabla_calibracion` (seccion 4) toman las ordenes llenadas con `ret60` disponible (`llenada & ret60 notna`) y **no filtran por `ventana_completa`**: **236**. La diferencia con 2.3 es 1 orden de GOOGL colocada el 2026-07-30 y llenada el 2026-09-09: su ventana de vida esta completa, pero tras el llenado aun no existen 60 ruedas, asi que no tiene `ret60` (de ahi tambien n = 236 en la fila de 60 ruedas). Verificado sobre el cache de ordenes: hay 241 ordenes llenadas en total; 4 (1 de META y 3 de GOOGL, ultimas fechas) no tienen ventana completa ni `ret60`. (En el diseno historico la diferencia iba en sentido contrario: 236 frente a 237, por 1 orden de META.)
* Otros n de la seccion 4 son submuestras de esos 236: n = 205 (backtest) exige al menos 5 llenados previos ya resueltos del mismo ticker (historial point-in-time); n = 16 (13F) son trimestres de acumulacion, no ordenes.
* La linea base usa todas las fechas de rebalanceo con horizonte disponible, no solo las que generaron un llenado.

## 3. Casos 13F-HR (`case_studies.py`)

### 3.1 Protocolo
1. Se descargan los 13F-HR de cada gestor (EDGAR) y se suma `SharesPrnAmount` del ticker (match por Ticker/CUSIP). La variacion trimestral de acciones (previo ajustado por splits, p. ej. GOOGL 20:1) determina si hubo compra neta. Para los casos institucionales el flag de acumulacion usa solo gestores **activos** (Vanguard y State Street son pasivos de indice y se muestran pero no cuentan). Gestores: Berkshire, Bridgewater, Renaissance, Pershing Square, Tiger Global, Coatue, Third Point, Appaloosa, Soros, Viking, Lone Pine, Baupost (+ Vanguard, State Street como pasivos).
2. **Proxy de ejecucion (limitacion explicita):** el 13F no da fechas de compra. Se usa el rango intercuartil (P25-P75) ponderado por volumen del precio tipico diario del trimestre, junto con VWAP y [Low, High].
3. **Point-in-Time:** rangos con datos anteriores al inicio del trimestre (snapshot estricto) y al inicio de cada mes del trimestre (rodante). "Toque" = el Low del trimestre <= r_sup; "solapa" = el rango PIT intersecta el IQR de ejecucion.
4. **Control:** rango aleatorio del mismo ancho entre -40 % y -0.5 % del precio (Monte Carlo, semilla 0).
5. Si EDGAR no responde, el modulo degrada: evalua las ventanas documentadas con el proxy de precios y marca `verificado_13f = False`.

**Aviso: gestores pasivos y nomina de gestores (estudios de caso frente al screener en vivo).**
* `case_studies.py` excluye del flag de acumulacion a los gestores pasivos de indice, lista exacta `PASIVOS = {"Vanguard Group", "State Street"}` (el flag es `delta_activos > 0`; los pasivos se muestran en el detalle pero no cuentan). El caso Berkshire usa solo `Berkshire Hathaway`; los casos institucionales (META, MSFT, UNH, GOOGL) usan los 14 gestores de `GESTORES_13F` + `GESTORES_EXTRA`, de los cuales 12 son activos.
* El screener en vivo (`main.py`, `sec_edgar.obtener_13f_ticker`) consulta solo **5 gestores** (`GESTORES_13F`): Berkshire Hathaway, Vanguard Group, State Street, Bridgewater y Renaissance Technologies; es decir, como maximo **3 activos** frente a los 12 de los estudios de caso (los otros 9 solo se usan en `case_studies.py`). La fraccion de gestores que acumulan es por tanto muy gruesa en el screener (0, 1/3, 2/3 o 1) y su universo no coincide con el de la evidencia (n = 16 trimestres) que calibro el peso del componente.
* Correccion del screener en vivo (contrato de datos vigente): antes de esta correccion Vanguard y State Street **si** contaban como "acumulando" en el screener, lo que era inconsistente con los estudios de caso. Ahora `obtener_13f_ticker` devuelve todas las filas con una columna booleana `pasivo` y los atributos `attrs['consultados']` y `attrs['fallidos']`; `main.py` calcula `n_con_posicion` y `n_acumulando` **solo con gestores activos** y trata el caso "todos los gestores fallaron" como **dato no disponible** (`None`), no como "0 gestores con posicion" (ver 4.2). La definicion de pasivos esta duplicada en `sec_edgar.GESTORES_PASIVOS` y `case_studies.PASIVOS` (por dominio de modulos) y un test de datos comprueba que coincidan.

### 3.2 Resultados (EDGAR disponible: las 16 observaciones de acumulacion estan verificadas con 13F; zonas estrechas vigentes)

Las compras netas 13F no dependen del algoritmo (son las mismas 16); lo que cambia con las zonas estrechas es el rango PIT contra el que se comparan.

Berkshire en AAPL (acciones 13F sin ajustar por el split 4:1 de 2020; precios ajustados): 0 -> 9.81 M (Q1 2016), 15.23 M (Q2), 15.23 M (Q3, sin compra), 57.36 M (Q4), 129.36 M (Q1 2017), 130.19 M (Q2), 134.09 M (Q3), 165.33 M (Q4), 239.57 M (Q1 2018). Los rangos PIT del inicio de cada trimestre estaban 20-30 % bajo el precio (p. ej. 2017Q1: 20.1-21.3 vs IQR de ejecucion 27.8-32.1): **0 de 9 trimestres evaluados (0 de 8 con compra neta) solapan**, ni en modo estricto ni en rodante, y solo 2016Q1 y 2016Q2 tocaron el rango.

Berkshire en OXY (2022): 0 -> 136.37 M (Q1), 158.55 M (Q2), 194.35 M (Q3), 194.35 M (Q4, sin compra). 0 de 3 trimestres de compra solapan en modo estricto; en modo rodante 1 de 3 (Q1; con el diseno historico eran 2 de 3), p. ej. 2022Q3 rango PIT 49.9-52.6 vs IQR 56.7-63.2 en estricto. Q2 y Q3 tocaron el rango pero por debajo de donde se ejecuto.

Acumulacion institucional Q3-Q4 2022 (variacion neta de gestores activos): META solo Q4 (+1.40 M acciones; en Q3 -4.73 M); MSFT solo Q3 (+0.12 M; Q4 -1.97 M); UNH ambos (+0.59 M, +1.58 M); GOOGL solo Q3 (+5.46 M; Q4 -2.35 M). El unico solape estricto en un trimestre con compra neta es **MSFT 2022Q3** (rango PIT 240.7-246.3 vs IQR 242.6-265.1). META 2022Q3 tambien solapa en estricto (150.4-158.4 vs 154.3-166.6) pero fue un trimestre sin compra neta activa y no cuenta. META Q4 y GOOGL Q3 solapan solo en modo rodante (y MSFT Q3 en ambos); UNH no solapa en ningun trimestre (rangos PIT en 342-365 frente a una ejecucion de 450-500).

Agregado (16 trimestres con compra neta):

| Metrica | Valor (zonas estrechas) | Diseno historico |
|---|---|---|
| Toque estricto del rango en el trimestre | 37.5 % (6 de 16) | 18.8 % |
| Solape estricto con el IQR de ejecucion | 6.2 % (1 de 16) | 0.0 % |
| Solape rodante (3 snapshots) | 25.0 % (4 de 16) | 25.0 % |
| Solape con algun cluster (no solo el primario) | 12.5 % | 12.5 % |
| Control aleatorio (estricto / rodante) | 7.6 % / 29.8 % | 7.8 % / 34.8 % |
| Distancia mediana VWAP del trimestre a cluster mas cercano | 13.7 % | 15.2 % |

Conclusion: los rangos PIT **siguen sin coincidir mejor que el azar** con las zonas de compra de los fondos (rodante 25.0 % vs control 29.8 %; estricto 6.2 % vs 7.6 %, con n = 16 y una sola coincidencia estricta). El control baja a 29.8 % porque
un rango mas estrecho tiene menos probabilidad de solaparse al azar; el solape observado no cambio en cantidad (4 de 16, aunque no
son exactamente los mismos trimestres). Los fondos compraron cerca del mercado y en tendencia; el algoritmo propone zonas estructurales profundas.
Retornos desde el VWAP del trimestre a 252 ruedas fueron positivos en la mayoria de casos (p. ej. AAPL +48 % en 2016Q1, META +207 % desde 2022Q4, OXY +35 % en 2022Q1) pero con excepciones (AAPL -14 % en 2017Q4, OXY -3/-6/-12 % en 2022Q2-Q4).

## 4. Indice de confiabilidad y calibracion (`scoring.py`)

### 4.1 Componentes, pesos y calibracion empirica

Indice 0-100 como promedio ponderado de cinco componentes (los componentes sin dato se excluyen y los pesos se renormalizan, ver 4.2): respaldo 13F/Form 4 (50 % fraccion de gestores activos con posicion que aumentaron + 50 % compras Form 4 codigo P saturadas en USD 1 M), flujo STOCK Act (`pts`/15), absorcion, backtest (50 % bounce, 30 % retorno mediano 60d saturado en 15 %, 20 % MAE60) y confluencia (60 % familias de ancla de la zona + 40 % anclas de valoracion en la zona; si la valoracion no se consulto, ver 4.2).

Pesos: a-priori mezclados 50/50 con w ~ prior * exp(0.5 * clip(z, -3, 3)):

| Componente | Evidencia empirica | z / t | A-priori | Calibrado |
|---|---|---|---|---|
| respaldo_13f_form4 | solape rodante 25.0 % vs control 29.8 % (n=16) | -0.42 | 25.0 % | 20.8 % |
| stock_act | sin serie historica PIT | n/d | 10.0 % | 9.1 % |
| absorcion | ret60 con absorcion +10.86 % (n=67) vs sin +5.23 % (n=169); bounce 56.7 % vs 62.7 % | +2.07 | 20.0 % | 33.2 % |
| backtest | Spearman(bounce previo PIT del ticker, bounce actual) = -0.053 (n=205) | -0.76 | 30.0 % | 23.5 % |
| confluencia | Spearman(n_familias, ret60) = -0.012 (t=-0.18); t(has_logreg, ret60) = -0.08 | -0.08 | 15.0 % | 13.4 % |

Pesos del diseno historico (zonas anchas, para comparar): respaldo 23.4 %, STOCK Act 11.6 %, absorcion 21.0 %, backtest 33.0 %, confluencia 11.0 % (z = -0.82, n/d, -0.36, -0.19, -2.10).

Calibracion del modelo (score PIT = absorcion + historial PIT del ticker + confluencia; n = 236 fills):

| Tercil | n | Score medio | Bounce | Ret60 media | Ret60 mediana | MAE60 mediana |
|---|---|---|---|---|---|---|
| bajo | 80 | 12.6 | 65.0 % | 4.5 % | 1.4 % | -9.1 % |
| medio | 77 | 24.7 | 61.0 % | 5.4 % | 5.6 % | -8.7 % |
| alto | 79 | 66.7 | 57.0 % | 10.6 % | 10.3 % | -10.0 % |

Spearman(score, bounce) = -0.084; Spearman(score, ret60) = +0.154 (t ingenuo = 2.4 con n = 236, inflado por el solapamiento de ordenes). Diseno historico: -0.020 y -0.028, con terciles de ret60 media 14.4 % / 4.8 % / 7.6 %.

**Cambio de signo respecto al diseno historico, con una lectura que no debe exagerarse.** Con las zonas estrechas el ret60 sube por tercil (media 4.5 % -> 5.4 % -> 10.6 %; mediana 1.4 % -> 5.6 % -> 10.3 %) y la absorcion pasa de efecto ligeramente negativo (z = -0.36) a positivo (z = +2.07, ret60 +10.9 % con absorcion frente a +5.2 % sin ella), de modo que el peso de la absorcion sube de 21.0 % a 33.2 %. Pero: (a) **el bounce sigue yendo en sentido contrario** (el tercil alto tiene el menor bounce, 57.0 %, y la absorcion 56.7 % frente a 62.7 % sin ella; Spearman(score, bounce) = -0.084) y el MAE60 mediana empeora con el score (-9.1 % a -10.0 %); (b) la absorcion se mide en la vela del llenado y las 5 siguientes (seccion 2.2), es decir **despues de la entrada**, no es una senal disponible al colocar la orden: parte de la asociacion con el retorno es contemporanea (una vela de rechazo con volumen es ya un rebote parcial). Comprobacion de robustez hecha para este documento: midiendo el retorno desde el cierre de la 6.a rueda tras el llenado (fuera de la ventana de absorcion) hasta la rueda 60, la diferencia con/sin absorcion queda en +9.5 % frente a +4.5 % (t de Welch = 1.88, p ~ 0.06, n = 67 / 169), y restando la media de cada ticker t = 1.71 (p ~ 0.09), ambas con t inflado por el solapamiento; (c) la diferencia depende de la composicion por ticker (la absorcion es del 14.5 % en OXY y del 45.8 % en GOOGL) y de un solo pool de 6 valores ganadores. Conclusion honesta: **el indice sigue sin discriminar bounce ni MAE y su relacion con el retorno a 60 ruedas, ahora positiva, es debil, no ex-ante y no robusta**; el peso mayor de la absorcion refleja esa asociacion y no debe leerse como poder predictivo demostrado. El indice sirve como resumen estandarizado de respaldo, no como probabilidad calibrada.

### 4.2 Datos no disponibles no son cero: exclusion, renormalizacion y cobertura

Regla (implementada en `scoring.py`): un dato que **no se pudo obtener** se representa con `None` y se **excluye**; no se sustituye por 0 ni por un valor neutro. El indice es el promedio ponderado de los componentes con dato, con los pesos renormalizados para sumar 1 (`peso_efectivo`). Un dato obtenido que vale cero (0 USD de compras de insiders, 0 gestores con posicion, 0 puntos STOCK Act, 0 anclas de valoracion en la zona) **si es un dato** y puntua cero.

| Situacion | Tratamiento |
|---|---|
| STOCK Act no consultable (`pts=None`, `disponible=False`) | Componente `stock_act` excluido (no se cuenta como neutro). El dict con `disponible=False` se excluye aunque traiga `pts`. |
| STOCK Act consultado correctamente sin operaciones del ticker | Dato valido (en el estado actual de `stock_act.py`: `pts=0.0`, `disponible=True`); puntua 0/100. Antes de la correccion devolvia 7.5 pts (neutro, 50/100) tanto para este caso como para los fallos, y contaba como dato. |
| Form 4 fallido (`compras_form4_usd=None`) | Se excluye la mitad Form 4 de `respaldo_13f_form4`: el componente vale el 100 % de la mitad de gestores (antes contaba como 0 USD y bajaba el score). |
| Form 4 consultado sin compras de insiders | `compras_form4_usd=0.0`: dato valido, la mitad Form 4 vale 0. |
| 13F sin respuesta de ningun gestor (`n_con_posicion=None`, `n_acumulando=None`) | Se excluye la mitad de gestores: el componente vale el 100 % de la mitad Form 4 (antes la mitad de gestores se contaba como 0 y el componente salia al 50 % de lo debido). |
| 13F consultado, 0 gestores activos con posicion (`n_con_posicion=0`) | Dato valido: fraccion 0. |
| Ambas mitades no disponibles | Componente `respaldo_13f_form4` excluido y pesos renormalizados. |
| `n_con_posicion > 0` pero `n_acumulando=None` | La fraccion no es calculable: mitad de gestores no disponible. |
| Backtest sin fills / sin bounce | Componentes `backtest` y `absorcion` excluidos (NaN). |
| Valoracion no consultada (`n_valoracion=None`; p. ej. falla `calcular_pisos_valoracion`) | Se excluye la mitad de valoracion (40 %) de `confluencia` y la parte de familias se reescala a 0-100: `100 x clip((n_familias - 1) / 3, 0, 1)` (equivale a dividir su parte, `0.6 x (n_familias - 1) / 3`, por su peso 0.6; 4 o mas familias dan 100 y 1 familia da 0). `main.py` pasa `None` en este caso (`n_valoracion_para_scoring`). |
| Valoracion consultada sin anclas en la zona (`n_valoracion=0`) | Dato valido: la mitad de valoracion vale 0 y la confluencia es `100 x clip(0.6 x (n_familias - 1) / 3 + 0.4 x min(1, n_valoracion / 2), 0, 1)` (formula completa sin cambios; el valor por defecto de `n_valoracion` sigue siendo 0). |
| `n_familias=None` (sin zona) | `confluencia` = None: componente excluido. |

Cuando las dos mitades de `respaldo_13f_form4` existen, cada una pesa 50 %; con una sola, esa pesa 100 % del componente. Esto **no** cambia la cobertura (el componente sigue presente), aunque descanse en la mitad de la informacion. Lo mismo ocurre con la valoracion no consultada: `confluencia` sigue presente con solo su parte de familias (reescalada), la cobertura no baja y el componente descansa en menos informacion. Como la parte de familias se reescala, una zona con la valoracion **no consultada** puede puntuar mas en confluencia que la misma zona con la valoracion **consultada y sin anclas** (p. ej. 3 familias: 66.7 frente a 40.0); por eso la confluencia (y el ranking, donde pesa ~56.7 %) tampoco es comparable entre tickers con valoracion consultada y no consultada.

**Cobertura** (`calcular_indice_confiabilidad`): suma de los pesos de los componentes con dato dividida por la suma de todos los pesos. 100 % = los cinco componentes presentes; baja cuando falta alguno (con los pesos calibrados vigentes, sin STOCK Act = 100 % - 9.1 % = 90.9 %; sin SEC (13F/Form 4 y STOCK Act) = 70.1 %; sin backtest (backtest y absorcion) = 43.4 %). Mide cuanta parte del modelo tuvo dato, no la calidad de esos datos. Con cobertura baja el indice es el promedio de lo poco disponible y no es comparable con el de otro ticker con cobertura distinta. Un componente con valor 0 no baja la cobertura (es un dato); solo los ausentes la bajan. La cobertura no se infla con ceros ni neutros: un fallo de STOCK Act, Form 4, 13F o valoracion la reduce o deja el componente con menos informacion, nunca la sube.

Excepciones (i y iii residuales, no corregidas aqui; ii corregida): (i) dentro del componente `backtest`, si hay bounce pero faltan los medianos de retorno o MAE a 60 ruedas se usan 0 y 0.5 (neutro) respectivamente; (ii) valoracion: **corregida**. Antes, si fallaba la etapa de valoracion (`calcular_pisos_valoracion`), la mitad de valoracion de la confluencia (40 %) puntuaba 0 como si se hubiera consultado y no hubiera anclas. Ahora `s_confluencia` acepta `n_valoracion=None` (valoracion no consultada: se excluye esa mitad y se reescala la de familias) y distingue `0` (consultada, sin anclas en la zona: dato valido que puntua 0); `indice_desde_modulos` lo pasa tal cual; (iii) el screener en vivo compara los dos ultimos 13F-HR sin ajustar por splits (`case_studies.py` si ajusta), de modo que un split entre ambos trimestres puede aparecer como acumulacion o reduccion espuria.

## 5. Limitaciones

* Muestra: 6 tickers de gran capitalizacion, 10 anios mayormente alcistas, sesgo de supervivencia (se eligieron tickers ganadores). Ordenes mensuales con vida de 63 ruedas se solapan: las observaciones no son independientes y los t-stat estan inflados. Los parametros de ancho de zona se eligieron con un A/B sobre un pool que incluye estos 6 tickers y se evaluan en el mismo pool (seccion 8).
* Precios ajustados (`auto_adjust`): los niveles son coherentes en la serie ajustada, pero el ajuste por dividendos usa informacion posterior (distorsion pequena).
* Pisos de valoracion XBRL (P/E, EV/FCF, DCF) y el AVWAP al 10-K no se auditaron (no son PIT): su aporte empirico queda sin medir; `confluencia` solo usa log-regresion como ancla de valoracion.
* 13F: sin fecha de ejecucion (proxy de precio del trimestre, amplio), informacion rezagada hasta 45 dias, no incluye posiciones cortas ni no-EE. UU.; cambios agregados mezclan flujos de clientes; en los estudios de caso los gestores pasivos (`Vanguard Group`, `State Street`) se excluyen del flag y el screener en vivo, tras la correccion, tambien los excluye del conteo de "acumulando" (ver el aviso de 3.1; el screener consulta solo 5 gestores, como maximo 3 activos). Solo 16 trimestres: muestra muy pequena. El control Monte Carlo es un modelo simple.
* El umbral de bounce (+5 %/20d, invalidacion -3 % sobre el minimo intradia), la ventana de absorcion (la vela del toque + 5 siguientes) y las ponderaciones de normalizacion son parametros fijados a priori, no optimizados.
* Sin red: EDGAR (13F, Form 4) y STOCK Act dejan de estar disponibles y sus componentes se **excluyen** del indice (la cobertura baja; no se cuentan como cero ni como neutro, ver 4.2); el backtest de rangos y los proxies de precio solo requieren yfinance.
* Costos de transaccion, impuestos y liquidez no modelados; Form 4 y STOCK Act no se probaron empiricamente por falta de series PIT.
* Las metricas por ticker del screener no son comparables con las del pool (ver 6.1).
* **Diseno frente a evidencia (decision abierta).** El reparto de capital (`asignar_capital`: capital x `n_familias` de la zona / suma de `n_familias` de las 3 primeras zonas), el orden N1-N4 (mas familias, luego mas anclas, luego mas cercana) y el ranking de la watchlist dependen de `n_familias` / confluencia. La calibracion propia (seccion 4), recalculada con las zonas estrechas, **no** halla que mas familias mejoren el retorno a 60 ruedas: Spearman(n_familias, ret60) = -0.012 (t = -0.18) y t(has_logreg, ret60) = -0.08, es decir ausencia de efecto detectable (con el diseno historico la relacion era negativa: -0.149, t = -2.30, y -2.10; **la senal negativa desaparecio**, pero no aparecio una positiva). Ademas las zonas estrechas **reducen mucho la confluencia observada**: las ordenes con >= 3 familias bajan de 40.3 % (284 de 704) a 9.4 % (66 de 700) y las que incluyen log-reg de 15.5 % a 7.6 %, porque anclas mas angostas se solapan menos. Aun asi la confluencia pesa **~56.7 %** del score de ranking: `ranking = 0.5 x confluencia + 0.5 x confiabilidad`, y la confluencia es tambien un componente de la confiabilidad, de modo que su peso total es 0.5 + 0.5 x 0.1342 = 0.5671 (con el peso calibrado 0.1342 de `pesos_calibrados.json` y cobertura 100 %; antes 0.5548 con 0.1096). Con componentes ausentes los pesos se renormalizan y su peso sube (57.4 % sin STOCK Act; 59.6 % con `--sin-sec`; 65.5 % con `--sin-backtest`; 100 % si es el unico componente con dato). **No se modificaron las formulas** (reparto, orden ni ranking): que la evidencia desfavorable haya pasado a nula no respalda por si misma ninguna alternativa concreta (tampoco el resto de componentes discrimina bounce, ver 4.1) y cambiarlas sin evidencia a favor seria arbitrario. Es una decision de diseno abierta que debe reevaluarse con series PIT de valoracion y mas tickers/periodos; hasta entonces, el reparto por familias y el ranking son un criterio de organizacion, no un resultado respaldado empiricamente.

## 6. Screener en vivo (`main.py`) frente a las cifras auditadas

### 6.1 Que audita el screener y por que sus metricas no son comparables con el pool
Las cifras de las secciones 2 a 4 (682 ordenes, 237 llenadas, 34.8 % de llenado, 61.2 % de bounce, etc.) son del **pool**: 6 tickers (AAPL, MSFT, META, OXY, GOOGL, UNH) a **10 anios**, 120 fechas de rebalanceo por ticker, con el historial completo (`"max"`) de yfinance. El screener (`python main.py --ticker T`) calcula un backtest distinto por ticker:
* **Duracion:** `--anios-backtest` vale **5 por defecto** (`backtest_ticker(ticker, 5, df=df)`), es decir unas **60 fechas mensuales** por ticker (5 x 252 / 21 = 60, cada 21 ruedas), sobre el historial de `--periodo` (10y por defecto) y no sobre el historial completo.
* **Alcance:** solo se audita el **rango primario (N1)** (`rango_primario`: mas familias, luego mas anclas, luego mas cercano; es la misma regla con la que se ordena N1). Las zonas N2-N4 y el reparto de capital entre zonas **no** se auditan.
* **Muestra pequena:** descontando las ultimas ~3 fechas sin ventana de vida completa y las fechas sin rango, quedan del orden de 55-57 ordenes por ticker; con las tasas de llenado por ticker del pool (18.6 %-59.5 %), eso son aproximadamente 10 a 33 llenados (estimacion de orden de magnitud, no medida), y menos aun para los horizontes largos por la censura por derecha (las ordenes de los ultimos 12 meses no tienen retorno a 252 ruedas). Con ~10-20 llenados el error estandar binomial de un bounce rate ronda 10-15 puntos porcentuales antes de contar el solapamiento entre ordenes consecutivas, que lo aumenta.
* **Consecuencia:** Fill Rate, Bounce, retornos y MAE por ticker del screener son **mas ruidosos** y **no son comparables** con las cifras del pool (otro universo, otra ventana y otro tamano de muestra); ni siquiera son comparables entre dos tickers del propio screener con distinto numero de llenados. Son una referencia de la historia reciente de ese activo, no una estimacion de la distribucion del pool.
* El componente `backtest` y el componente `absorcion` del indice del screener se alimentan de esa misma muestra pequena (ver 4.2 para su tratamiento cuando no hay llenados).

### 6.2 Modo batch (`--watchlist`)
En modo batch **cada ticker recibe el capital indicado completo** (`analizar_ticker(t, args.capital, ...)` para cada ticker): `--capital` es "capital por ticker" y **no se reparte entre tickers**. Si las ordenes de N activos se llenaran, harian falta N veces el capital. El presupuesto total y su division entre tickers son decision del usuario; el sistema solo reparte el capital de cada ticker entre las zonas de ese ticker (ver la nota de diseno frente a evidencia en la seccion 5).

## 7. Cambios de correcciones (2026-11-26)

Documentacion (este archivo), cada punto verificado contra el codigo; no se modifico ninguna cifra ya citada ni los pesos de `pesos_calibrados.json`; no se volvieron a ejecutar el backtest ni la calibracion:
* 2.2: el bounce usa el **minimo intradia** (`Low < r_inf x 0.97`), no el cierre; umbral sin cambios. Se aclaran la meta (`High >= entrada x 1.05`), la ventana (barras `k .. k + 20`) y el orden de evaluacion dentro de una barra.
* 2.2: la ventana de absorcion son 6 velas (la del toque + 5 siguientes) y la condicion de rango es de interseccion, no de contencion.
* 2.2: definicion exacta de "fill profundo" (`Low[k] <= r_inf` solo el dia del llenado).
* 2.4 (nueva): origen de la diferencia 236 (`resumen`, solo ventana completa) frente a 237 (`evidencia` / `tabla_calibracion`, sin ese filtro): 1 orden de META.
* 3.1: aviso sobre gestores pasivos (lista exacta, exclusion en estudios de caso y en el screener tras la correccion) y sobre la nomina de gestores (5 en el screener, 14 en los casos).
* 4.1 / 4.2: regla "dato no disponible no es cero": STOCK Act fallido, Form 4 fallido y 13F sin respuesta se excluyen y los pesos se renormalizan (la cobertura baja); definicion de cobertura; excepciones residuales.
* 4.2 (valoracion): `s_confluencia(n_familias, None)` (valoracion no consultada) excluye la mitad de valoracion (40 %) y reescala las familias con `100 x clip((n_familias - 1) / 3)`; `n_valoracion=0` sigue siendo dato valido (consultada, sin anclas). La excepcion residual (ii), que decia que la valoracion fallida puntuaba 0, queda corregida y se documenta que la confluencia no es comparable entre valoracion consultada y no consultada.
* 5: nota de diseno frente a evidencia (reparto de capital y ranking dependen de la confluencia; peso real ~55.5 % calculado de `pesos_calibrados.json`; formulas sin modificar; decision abierta).
* 6.1: diferencias screener (5 anios, ~60 fechas, solo N1) frente al pool (6 tickers, 10 anios).
* 6.2: modo batch, capital completo por ticker.

Codigo (`src/validation/scoring.py`): `cargar_pesos` y `main()` cierran los ficheros (`with open`); `s_13f` promedia solo las mitades con dato (gestores activos / Form 4) reponderando 50/50 entre las disponibles y devuelve `None` sin ninguna; `s_stock_act` y `calcular_indice_confiabilidad` tratan `None`/NaN como dato no disponible; `indice_desde_modulos` excluye `stock_act` con `pts=None` o `disponible=False`, acepta `respaldo13f` con claves `None` y `n_valoracion=None` (se pasa tal cual a `s_confluencia`); `s_confluencia` acepta `n_valoracion=None` (ver arriba); se documenta `cobertura`. Pruebas en `tests/test_scoring_fixes.py`.

## 8. Reduccion del ancho de zonas (2026-11-26)

Peticion: zonas mas estrechas y precisas. Esta seccion es la unica que conserva las cifras del **diseno historico** (`PARAMS_HISTORICOS`: cluster <= 3 ATR, sin tope %, anclas sin acotar, HVN y OB completos, cualquier solape con la banda) frente al **diseno vigente**.

### 8.1 Diagnostico
El ancho de los rangos primarios no venia sobre todo de la fusion en cadena de anclas puntuales, sino de **anclas con rango propio**: los HVN (mediana de 3.6 ATR semanal de ancho como nodo completo) y los Order Blocks, que por si solos ya consumian o superaban el tope de 3 ATR. La fusion en cadena era un factor secundario. Por eso el cambio actua sobre las anclas (HVN = pico +- 0.5 ATR, OB <= 1.0 ATR conservando el techo, anclas acotadas al tope, descarte de astillas fuera de la banda) y solo despues reduce el tope del cluster (2 ATR y 5 %). El nucleo del cluster (`NUCLEO_OPERATIVO`) se implemento pero no se activo.

### 8.2 Antes / despues
A/B walk-forward sobre 32 tickers (28 de las listas A/B mas la watchlist) x 10 anios, medido por el agente de zonas (`tests/test_zonas_precision.py` fija propiedades estructurales, no estas cifras):

| Metrica (32 tickers) | Diseno historico | Vigente | Diferencia |
|---|---|---|---|
| Ancho del rango primario, mediana (% del precio) | 6.1 % | 4.0 % | -2.1 pp |
| Ancho del rango primario, p90 | 14.4 % | 5.0 % | -9.4 pp |
| Fill rate | 36.2 % | 32.5 % | -3.7 pp (IC95 [-5.5, -2.0]) |
| Bounce (+5 %/20d) | referencia | -2.2 pp | en parte mecanico |
| MAE60 | referencia | 0.4 pp peor | dentro del ruido |
| Retornos a 60/120/252 ruedas | referencia | sin diferencia detectable | |
| Dias hasta el llenado | referencia | +2.8 | |

Pool documentado (6 tickers, 10 anios; recalculado con las mismas funciones; las cifras del diseno historico salen del respaldo de las cachés anteriores):

| Metrica (pool de 6) | Diseno historico | Vigente |
|---|---|---|
| Ordenes validas / llenadas | 686 / 236 | 682 / 237 |
| Fechas sin rango | 16 de 720 | 20 de 720 |
| Ancho primario mediana / p90 / media | 5.9 % / 16.0 % / 7.7 % | 3.8 % / 5.0 % / 3.7 % |
| Distancia mediana del rango al precio | 14.3 % | 13.7 % |
| Ordenes con >= 3 familias | 40.3 % | 9.4 % |
| Fill rate | 34.4 % | 34.8 % |
| Fill profundo (<= r_inf) | 5.9 % | 11.4 % |
| Dias a fill | 14.4 | 15.1 |
| Absorcion | 26.3 % | 28.7 % |
| Bounce | 66.9 % | 61.2 % |
| Ret. media / mediana 60 ruedas | 9.0 % / 6.2 % | 6.8 % / 6.3 % |
| Ret. media / mediana 120 ruedas | 16.3 % / 12.4 % | 13.8 % / 11.1 % |
| Ret. media / mediana 252 ruedas | 30.3 % / 22.6 % | 27.8 % / 23.3 % |
| MAE60 media / mediana | -11.8 % / -8.4 % | -12.2 % / -9.1 % |
| MAE252 media / mediana | -21.4 % / -16.3 % | -21.1 % / -15.9 % |
| 13F: solape estricto / rodante / toque | 0.0 % / 25.0 % / 18.8 % | 6.2 % / 25.0 % / 37.5 % |
| 13F: control rodante | 34.8 % | 29.8 % |
| Spearman(score, bounce) / (score, ret60) | -0.020 / -0.028 | -0.084 / +0.154 |
| Peso calibrado (respaldo / STOCK / absorcion / backtest / confluencia) | 23.4 / 11.6 / 21.0 / 33.0 / 11.0 % | 20.8 / 9.1 / 33.2 / 23.5 / 13.4 % |

### 8.3 Como leerlo
* Es una **reduccion de ancho sin perdida de calidad detectable**, no una mejora demostrada de rendimiento. El ancho cae de forma clara y robusta (la mediana y, sobre todo, la cola: p90 de 14.4 % a 5.0 %); los retornos y el MAE60 no cambian de forma distinguible del ruido.
* **Trade-off de fill:** zonas mas estrechas y mas cercanas a la estructura se tocan menos (-3.7 pp en 32 tickers, IC95 [-5.5, -2.0], distinto de cero) y tardan mas (+2.8 dias). En el pool de 6 el fill no cambia (34.4 % -> 34.8 %), lo que ilustra que el efecto depende del universo.
* **Bounce:** baja 2.2 pp en 32 tickers y 5.7 pp en el pool de 6. Parte es mecanica: la invalidacion (`r_inf x 0.97`) esta mas cerca de la entrada y un rango estrecho tiene menos holgura. No debe compararse el bounce entre disenos como si fuese el mismo experimento.
* En el pool de 6, las medias de retorno bajan (60 ruedas 9.0 % -> 6.8 %; 252, 30.3 % -> 27.8 %) y las medianas apenas se mueven (252: 22.6 % -> 23.3 %); con n ~ 215-237 solapados y 6 tickers, eso es compatible con ruido. La ventaja en media frente a la linea base se acorta (+3.3 -> +1.1 pp a 60 ruedas, +6.1 -> +3.6 pp a 252).
* **Efectos secundarios:** la confluencia observable cae mucho (>= 3 familias: 40 % -> 9 %), porque las anclas estrechas se solapan menos; el indice, el reparto por familias y el ranking dependen de ello (ver 5). El score cambia de signo en Spearman con ret60 (-0.028 -> +0.154) pero no con bounce (-0.084), con las salvedades de 4.1 (la absorcion es post-entrada).

### 8.4 Chequeos y limitaciones
Chequeos (cubiertos por `tests/test_zonas_precision.py`): ningun cluster supera el tope de ancho (ATR y %); una ancla mas ancha que el tope se acota y el OB conserva su techo; las astillas fuera de la banda se descartan; una cadena de anclas solapadas no forma una zona enorme; los rangos del backtest no dependen del futuro (`df.iloc[:i+1]`); `params_zonas(**PARAMS_HISTORICOS)` reproduce el comportamiento anterior. Ningun nivel depende del cierre del dia: todas las anclas siguen siendo perfil de volumen, swing lows, AVWAP, OB o log-reg.

Limitaciones: (1) **sesgo de supervivencia**: tickers elegidos ex post, 10 anios alcistas; (2) **el mismo pool sirve para elegir y para evaluar**: los parametros se fijaron con el A/B sobre estos datos (los 6 del pool estan dentro de los 32), por lo que las cifras vigentes estan favorecidas por seleccion; no hay conjunto reservado (hold-out); (3) **solapamiento de ordenes**: ordenes mensuales con vida de 63 ruedas y retornos a 252 ruedas no son independientes y los intervalos y t-stat estan subestimados; (4) **parametros fijados por A/B**, no optimizados formalmente ni validados fuera de muestra; las diferencias de MAE y retorno de unas decimas de pp no son distinguibles del ruido; (5) la calibracion de pesos (4.1) usa el mismo pool y las mismas ordenes, y la absorcion que alimenta su mayor peso se observa despues de la entrada; (6) el pool de 6 y el A/B de 32 no son el mismo experimento (distinto universo), por eso difieren las cifras de fill y bounce.

### 8.5 Nucleo operativo ponderado por volumen y niveles superados (2026-12)

**Criterio fijado antes de ver resultados.** Universo: los 32 tickers de `regimen_backtest.UNIVERSO`, precios congelados, 10 anios walk-forward (paso 21, vida 63). Particion: IS = colocacion <= 2021-12-31, OOS = despues (el mismo corte de la seccion 9). Una variante se adopta solo si en OOS: (P) la mediana del ancho del rango primario baja >= 0.5 pp del precio o la mediana de MAE60 mejora >= 1 pp, sin que ninguna empeore (MAE60 <= 0.5 pp); (F) fill rate >= -3 pp y limite inferior del IC95 (bootstrap por bloques de ticker, 2000 remuestras) > -6 pp; (B) bounce >= -3 pp; (R) mediana de retorno a 60 y 252 ruedas >= -1 pp; (C) cobertura >= -3 pp; (S) en IS la precision mejora en el mismo sentido y (F) tambien se cumple. Si pasan varias, la de mayor mejora de precision OOS.

Variantes (todas estructura acumulada; ningun parametro optimizado): V0 vigente (cluster completo); V1 nucleo por densidad de anclas (60 % del peso, peso 1 por ancla); V2 nucleo con cada ancla ponderada por la densidad del perfil de volumen de 5 anios en su centro (bin 0.05 ATR, suavizado 0.1 ATR); V3 "value area" de la zona (sub-ventana mas estrecha con >= 70 % del volumen del perfil dentro del cluster, convencion de Dalton); V4 perfil de anclas mas fino (bin 0.1 ATR, mismo suavizado en precio); V5 un cluster de una sola ancla no puede ser rango primario.

| OOS (2022-2026) | V0 | V1 | V2 | V3 | V4 | V5 |
|---|---|---|---|---|---|---|
| Ordenes validas | 1695 | 1695 | 1695 | 1695 | 1696 | 1334 |
| Cobertura | 96.4 % | 96.4 % | 96.4 % | 96.4 % | 96.4 % | 75.6 % |
| Ancho primario mediana / p90 | 4.13 / 5.00 % | 1.86 / 3.04 % | 1.85 / 3.02 % | 2.75 / 3.63 % | 4.15 / 5.00 % | 4.22 / 4.97 % |
| Fill rate (dif., IC95) | 41.6 % | -2.9 pp [-4.1, -1.8] | -2.8 pp [-3.9, -1.8] | -2.1 pp [-2.8, -1.4] | -0.5 pp [-1.1, 0.1] | -7.3 pp [-10.8, -4.4] |
| Bounce | 60.0 % | 57.8 % | 57.8 % | 61.5 % | 60.8 % | 56.5 % |
| Ret. mediana 60 / 252 | 4.6 / 20.2 % | 5.1 / 21.8 % | 5.1 / 21.8 % | 4.9 / 21.6 % | 4.5 / 20.7 % | 4.6 / 16.3 % |
| MAE60 mediana / media | -8.2 / -10.9 % | -8.3 / -11.1 % | -8.2 / -11.0 % | -8.2 / -10.9 % | -8.2 / -10.9 % | -7.4 / -9.5 % |

| IS (2016-2021) | V0 | V1 | V2 | V3 | V4 | V5 |
|---|---|---|---|---|---|---|
| Ancho primario mediana | 3.85 % | 1.68 % | 1.62 % | 2.49 % | 3.84 % | 3.98 % |
| Fill rate (dif., IC95) | 26.4 % | -2.3 pp [-3.0, -1.6] | -2.3 pp [-3.0, -1.6] | -1.8 pp [-2.8, -1.0] | -0.6 pp [-1.1, -0.1] | -5.0 pp [-7.3, -2.8] |
| Bounce | 59.6 % | 56.6 % | 56.7 % | 58.2 % | 59.2 % | 58.5 % |
| Ret. mediana 60 / 252 | 8.9 / 28.7 % | 8.5 / 30.7 % | 8.6 / 30.5 % | 8.6 / 26.9 % | 8.9 / 28.8 % | 9.2 / 25.4 % |
| MAE60 mediana | -7.8 % | -8.4 % | -8.3 % | -8.1 % | -7.8 % | -7.6 % |

**Decision:** pasan V1, V2 y V3; V4 no mejora la precision (P) y V5 pierde fill y cobertura (F, C). Por la regla se adopta **V2** (`NUCLEO_OPERATIVO = True`, `NUCLEO_PONDERACION = "volumen"`): el ancho mediano OOS baja de 4.1 % a 1.9 % del precio (p90 de 5.0 % a 3.0 %) a cambio de -2.8 pp de fill y -2.2 pp de bounce (en parte mecanico: la invalidacion `r_inf x 0.97` queda mas cerca), sin peor MAE ni retornos. La version implementada anade una regla: si ninguna ancla del cluster tiene volumen en el perfil de 5 anios, el nucleo usa peso 1 por ancla; re-medida, OOS coincide con V2 salvo la mediana de ret60 (5.2 %) e IS salvo el bounce (56.5 %). V1 y V2 son practicamente identicos (0.01 pp de ancho): la conclusion robusta es que el nucleo estrecha la zona sin perdida material, no que el peso por volumen sea superior al peso por ancla. La mejora es de **precision del rango**, no de rendimiento: el MAE no mejora. El cluster completo sigue en `lo_amplio`/`hi_amplio` (y en `r_inf_amplio`/`r_sup_amplio` de cada zona de `main.py`), las anclas del nucleo en `anclas_nucleo` y el peso relativo de cada ancla en `peso_nucleo`. Limitaciones: 5 variantes probadas sobre el mismo OOS (comparaciones multiples), supervivencia y solapamiento de ordenes como en 8.4; la confluencia con valoracion (+-2 % del rango primario) y el ranking se calculan ahora sobre el nucleo, mas estrecho.

**Niveles superados (informativos).** `src/levels/niveles_superados.py`: las mismas anclas y reglas (`backtest_ranges.clusters_banda`) en la banda [precio x 0.995, precio x 1.30]; un cluster cuenta como superado solo si el precio estuvo por encima (cierre > r_sup) y luego cerro bajo r_inf (`fecha_cruce` = ese primer cierre). En la app se anaden zonas de calculos guardados del ticker que el precio cerro por debajo despues de esa fecha y que hoy no quedan bajo el precio. No entran en el ranking, los scores, el reparto de capital ni el backtest (`res["zonas_superadas"]`, separado de `res["zonas"]`).

### 8.6 Revision de la metodologia con literatura y un holdout nuevo (2026-12-22)

Pregunta: hay alguna mejora de los niveles con buena fuente que se sostenga fuera de muestra? **Respuesta: ninguna de las 4 candidatas supero el cribado; no se cambia ningun parametro.** El metodo vigente (V2 de 8.5) se midio ademas, por primera vez, en 33 tickers que nunca intervinieron en su diseno.

**Fuentes consultadas** (entre parentesis, lo que se abrio):

| Fuente | Que aporta | Que implica aqui |
|---|---|---|
| Osler (2000), *Support for Resistance*, FRBNY Economic Policy Review (texto completo) | Divisas intradia, 6 firmas, 1996-98: rebote en 60.8 % de los toques de niveles publicados frente a 56.2 % en niveles arbitrarios; aun hay efecto 5 dias despues. Que varias firmas coincidan en un nivel, o la "fuerza" que le asignan, no mejora el rebote de forma util | Los soportes informan, pero poco. Pone en duda que mas confluencia sea mejor nivel (candidata C3) |
| Osler (2003), *Currency Orders and Exchange Rate Dynamics* (version previa, FRBNY Staff Report 125, texto completo) | ~9700 ordenes de un gran banco: las de toma de beneficios se agrupan en numeros redondos y las stop-loss justo detras | Mecanismo plausible de los soportes, en divisas. No se probo como ancla |
| Chung y Bellotti (2021), arXiv 2101.07410 (texto completo) | EURUSD, Brent y Lloyds, intradia: mas rebotes previos, mas probabilidad de otro; el efecto decae con el tiempo, de forma distinta segun el activo | Dar mas peso a lo reciente (C2) y usar pivotes previos (C4) |
| Grinblatt y Han (2005), *Prospect theory, mental accounting, and momentum* (version previa de 2004, texto completo) | Precio de referencia = costo medio de los tenedores con pesos por rotacion, truncado a 5 anios; la ganancia latente explica el momentum | Ancla de costo (C1) y perfil con decaimiento (C2) |
| Frazzini (2006), *Journal of Finance* 61(4) (solo resumen) | La deriva tras noticias es mayor cuando ganancia latente y noticia tienen el mismo signo | Apoya C1 de forma indirecta; no estudia soportes |
| Lo, Mamaysky y Wang (2000), *Journal of Finance* 55(4) (texto) | Varios patrones tecnicos dan informacion incremental en acciones de EE. UU. 1962-1996, sin que eso implique beneficios de trading | Prudencia al interpretar |
| Linnainmaa (2010), *Journal of Finance* 65(4) (solo resumen) | Las ordenes limite sufren seleccion adversa: se llenan justo cuando el precio cae | Medir por orden colocada, no solo por orden llenada |
| Bhattacharya, Holden y Jacobsen (2012), *Management Science* 58(2) (solo resumen) | Exceso de compras justo por debajo de numeros redondos en acciones | Efecto de un centavo, irrelevante para zonas de ~2 % de ancho |

La busqueda no encontro ningun contraste revisado por pares de que los nodos del perfil de volumen (POC, HVN) predigan rebotes en acciones. El trabajo de George y Hwang (2004) sobre el maximo de 52 semanas no se pudo abrir y no se usa como respaldo.

**Criterio fijado antes de descargar precios.** Cribado en los 32 tickers de 8.5, solo ordenes colocadas hasta 2021-12-31 (el tramo 2022-2026 ya se gasto en V0-V5). Metrica primaria `itt252`: retorno desde la entrada hasta colocacion + 252 ruedas, 0 si la orden no se llena o no hay rango, sobre todas las fechas. La diferencia pareada con el vigente equivale a la diferencia en exceso sobre comprar al cierre. IC95 por bootstrap de bloques de ticker (5000), p unilateral por inversion de signo por ticker (20000) y Holm sobre las 4. Puertas: ancho mediano <= +0.5 pp; fill >= -3 pp y limite inferior > -6 pp; bounce >= -3 pp; medianas de ret60 y ret252 >= -1 pp; mediana de MAE60 >= -0.5 pp; cobertura >= -3 pp. Puerta placebo: la ventaja en `itt252` sobre zonas del mismo ancho con la distancia (en ATR) permutada entre fechas del ticker no puede ser menor que la del vigente, porque `itt252` premia por si sola estar mas cerca del precio en un mercado alcista. Pasa el cribado: diferencia > 0, p de Holm < 0.10 y todas las puertas. Solo los supervivientes se evaluan, una vez, en el holdout.

Candidatas (sin ajuste de parametros): **C1** ancla extra en el costo medio de Grinblatt-Han (rotacion media supuesta del 100 % anual, modulada por el volumen relativo: no hay acciones en circulacion por fecha); **C2** perfil de volumen con esos mismos pesos de decaimiento en lugar de 5 anios planos; **C3** zona primaria = la mas cercana con >= 2 familias (si no hay, la mas cercana); **C4** maximos semanales confirmados (+-10 semanas) hoy bajo el precio como ancla.

| Cribado IS (32 tickers, 2016-2021) | Vigente | C1 costo | C2 decaimiento | C3 cercania | C4 maximos |
|---|---|---|---|---|---|
| Fechas / ordenes validas | 1952 / 1866 | 1952 / 1878 | 1952 / 1938 | 1952 / 1866 | 1952 / 1891 |
| Cobertura | 95.6 % | 96.2 % | 99.3 % | 95.6 % | 96.9 % |
| Ancho mediano | 1.62 % | 1.65 % | 1.60 % | 1.61 % | 1.69 % |
| Distancia mediana al precio | 16.2 % | 15.3 % | 13.8 % | 12.2 % | 16.3 % |
| Fill rate | 24.4 % | 25.9 % | 31.1 % | 30.7 % | 24.7 % |
| Bounce | 55.8 % | 53.5 % | 54.6 % | 53.2 % | 56.8 % |
| Ret. mediana 60 / 252 | 8.5 / 30.3 % | 8.4 / 28.8 % | 7.7 / 25.7 % | 7.0 / 27.4 % | 8.4 / 31.1 % |
| MAE60 mediana | -8.7 % | -8.3 % | -7.8 % | -8.0 % | -8.5 % |
| `itt252` media | 8.9 % | 9.0 % | 10.3 % | 10.2 % | 10.0 % |
| Dif. `itt252` (pp, IC95) | | +0.09 [-0.95, 0.79] | +1.37 [0.14, 2.56] | +1.22 [0.54, 1.96] | +1.09 [-0.13, 2.75] |
| p / p de Holm | | 0.466 / 0.466 | 0.018 / 0.054 | 0.0005 / 0.002 | 0.085 / 0.169 |
| Dif. de ventaja sobre placebo (pp, IC95) | | -0.11 [-1.04, 0.62] | -0.53 [-3.27, 1.35] | +0.06 [-0.60, 0.75] | +0.25 [-0.42, 1.00] |
| Puertas incumplidas | | ret252, placebo | ret252, placebo | ret60, ret252 | ninguna |
| Pasa | | no | no | no | no (Holm) |

**Decision: no se adopta ninguna.** C2 y C3 ganan por orden colocada porque ponen la orden mas cerca y se llenan ~6 pp mas, no porque el nivel sea mejor: frente al placebo no hay ventaja adicional detectable y la entrada empeora (mediana de ret252 -4.6 y -2.8 pp). Es un intercambio entre llenar mas y entrar mejor, no una mejora. C4 es la unica que cumple todas las puertas, pero su ventaja no se distingue del azar tras corregir por 4 pruebas; queda como hipotesis para datos futuros. Por el criterio, ninguna se ejecuto en el holdout.

**El metodo vigente en tickers nuevos.** Lista: constituyentes del S&P 500 a 2016-11-30 (Wikipedia, revision 752336101), menos los 32 y los del pool; 3 por cada uno de los 11 sectores GICS, por sorteo con semilla 20261222, con historia desde antes de 2012 y viva hoy: F, TRIP, SIG, STZ, CPB, BF-B, FTI, APA, RIG, GS, WFC, CME, REGN, BSX, HUM, LUV, NSC, FAST, GEN, EBAY, KLAC, VMC, ALB, EMN, DLR, KIM, VNO, VZ, T, LUMN, NI, NRG, ED. Se saltaron 8 sorteados sin serie utilizable (FOX, APC, MYL, ENDP, AGN, SEE, LVLT, FTR). 3805 ordenes validas, 1651 llenadas; ancho mediano 1.98 % (p90 3.27 %), cobertura 98.6 %. Placebo: 50 zonas por orden, mismo ancho, distancia en ATR sorteada entre las del mismo ticker.

| Holdout, todas las fechas (medias) | Vigente | Placebo | Dif. (pp) | IC95 por ticker | IC95 por anio |
|---|---|---|---|---|---|
| Fill rate | 43.4 % | 42.6 % | +0.8 | [-0.3, 1.9] | [-5.6, 7.3] |
| Bounce | 54.3 % | 50.8 % | +3.6 | [1.5, 5.7] | [1.4, 5.5] |
| Ret. 60 ruedas | 6.1 % | 3.8 % | +2.3 | [1.5, 3.1] | [1.1, 3.6] |
| Ret. 120 ruedas | 9.6 % | 7.4 % | +2.2 | [1.0, 3.4] | [0.0, 4.9] |
| Ret. 252 ruedas | 20.7 % | 14.7 % | +6.0 | [3.7, 8.4] | [1.5, 11.4] |
| Ret. 252 menos comprar al cierre ese dia | 9.2 % | 8.3 % | +0.9 | [0.3, 1.7] | [-0.6, 2.4] |
| MAE 60 | -14.1 % | -13.8 % | -0.3 | [-0.7, 0.0] | [-1.2, 0.6] |
| MAE 252 | -24.8 % | -25.0 % | +0.2 | [-0.7, 1.1] | [-1.9, 1.6] |
| `itt252` (por orden con rango) | 8.5 % | 5.9 % | +2.6 | [1.5, 4.0] | [0.3, 6.1] |

Medianas del vigente: ret60 3.7 %, ret252 10.3 %, MAE60 -10.8 %.

| Holdout por periodo de colocacion (vigente; dif. con el placebo, IC95 por ticker) | Hasta 2021 | Desde 2022 |
|---|---|---|
| Fill rate | 38.8 %; -3.8 pp [-6.7, -0.9] | 48.4 %; +5.8 pp [2.7, 9.0] |
| Bounce | 54.2 %; +5.2 pp [1.0, 9.5] | 54.5 %; +1.8 pp [-0.9, 5.0] |
| Ret. media 252 | 23.0 %; +10.0 pp [6.5, 13.6] | 18.2 %; +1.3 pp [-1.0, 3.5] |
| `itt252` | 8.6 %; +3.4 pp [1.8, 5.4] | 8.3 %; +1.6 pp [0.8, 2.6] |
| `itt252` menos comprar al cierre | -3.8 pp [-6.2, -1.4] | -7.0 pp [-10.9, -3.2] |

Lectura:
* **Se sostiene segun lo fijado de antemano** (ancho <= 2.5 %; fill y bounce a <= 5 pp del OOS de 8.5, 38.8 % y 57.8 %; retorno y MAE no peores que el placebo). El nivel elige mejor que una zona al azar en rebote y retorno, no en caida maxima (MAE).
* **La ventaja es menor en los anios recientes:** desde 2022 solo `itt252` y el retorno a 60 ruedas superan al placebo con IC95 por ticker sobre cero; bounce y ret252 no. Buena parte de los +6.0 pp a 252 ruedas viene de *cuando* se llenan las ordenes: descontando comprar al cierre el mismo dia quedan +0.9 pp.
* **Esperar al nivel tiene costo de oportunidad:** por orden colocada, el metodo rinde 5.2 pp menos a 252 ruedas que comprar al cierre (IC95 [-7.6, -2.8]), porque el 57 % de las ordenes no se llena y ese efectivo se cuenta al 0 %. El +9.2 pp de las ordenes llenadas es casi todo mecanico (el placebo obtiene +8.3): se compro mas barato. Los niveles sirven para decidir a que precio entrar, no demuestran que esperar gane a comprar ya.
* **Los rezagados importan:** la mediana de ret252 tras el llenado es ~0 % en consumo discrecional y energia y -4.0 % en consumo basico (~345 ordenes y 3 tickers por sector: orientativo). El nivel no arregla una empresa que se deteriora; por eso conviene leerlo junto al valor justo y el regimen.

Limitaciones: (1) supervivencia: los 8 saltados pueden incluir empresas que quebraron o fueron adquiridas, y su ausencia favorece las cifras; (2) el holdout es nuevo en tickers, no en calendario: comparte 2016-2026 con los 32; (3) ordenes solapadas, y el bootstrap por ticker no recoge choques comunes de mercado (por eso se da tambien por anio, con solo ~10 bloques); (4) la rotacion del 100 % anual de C1 y C2 es una aproximacion: un fallo de C1 no refuta a Grinblatt-Han; (5) efectivo al 0 %, sin costos ni impuestos; (6) el placebo del cribado uso 20 zonas por orden, numero que el criterio no fijaba. La evidencia de Osler y de Chung y Bellotti es intradia y sobre todo en divisas; extrapolarla a acciones a un anio es una hipotesis, no un resultado.

## 9. Modelo confluente filtrado por regimen (Weinstein + Mansfield)

Modulo: `src/validation/regimen_backtest.py` (reproducir con `.\.venv\Scripts\python.exe -m src.validation.regimen_backtest`);
salida liviana para la UI en `src/validation/resultados_regimen.json`. El regimen lo calcula `src/levels/regimen.py`
(etapas de Stan Weinstein por la SMA de 30 semanas y su pendiente + fuerza relativa de Mansfield frente al S&P 500).
Base metodologica: Weinstein, *Secrets for Profiting in Bull and Bear Markets* (1988); Mansfield (RS normalizada,
*Mansfield Stock Charts*); implementaciones de referencia ksanjay/stage-analysis-stocks, srlcarlg/srl-python-indicators y
twopirllc/pandas-ta; validacion walk-forward / fuera de muestra al estilo de polakowo/vectorbt.

### 9.1 Pre-registro (fijado el 2026-11-29, ANTES de ejecutar el analisis fuera de muestra)

Este apartado se escribio y se guardo antes de calcular ninguna cifra del modelo de regimen (ni IS ni OOS). No se
modificara despues; si algo cambia, se anotara en 9.8 con su motivo, sin reescribir este texto.

**Pregunta.** Las zonas de confluencia institucional vigentes (secciones 2 y 8, sin cambios) ya dan un retorno medio
algo superior a la linea base pero con peor MAE. Se pregunta si filtrar la colocacion de la orden por el regimen de
tendencia del activo (y, de forma secundaria, por su valoracion) mejora la calidad de las entradas fuera de muestra.

**Hipotesis.**
* **H1 (regimen).** Las ordenes colocadas cuando `entrada_permitida(etapa, rs, "weinstein")` es verdadero tienen mayor
  retorno a 60/120/252 ruedas desde el llenado y menor MAE60 (menos negativa) que (H1a) las colocadas en etapa 4 y
  (H1b) el conjunto sin filtro.
* **H2 (evitar caidas libres).** Excluir solo la etapa 4 (`"evitar_declive"`) reduce la MAE60 y la cola de perdidas
  (fraccion de llenados con retorno a 252 ruedas < -20 %) frente a sin filtro, sin destruir el fill rate (no
  inferioridad: limite inferior del IC95 de la diferencia de fill rate > -5 pp).
* **H3 (quantamental, secundaria).** Entre las ordenes permitidas por `"weinstein"`, las colocadas con el precio por debajo
  del valor justo Medio reconstruido tienen mayor retorno a 60/120/252 ruedas que las colocadas por encima. **Advertencia
  fijada de antemano:** el valor justo historico no es plenamente point-in-time (Rf, ERP, beta y sector son los vigentes;
  los datos XBRL pueden incluir reexpresiones). Se usan solo los puntos trimestrales publicados (`puntos_trimestrales`,
  vigentes desde su fecha de publicacion = cierre + 45 dias); el ancla final (valor justo actual) y el tramo suavizado
  hacia ella NO se usan. H3 se limita a las ordenes con un punto publicado en los 200 dias previos.
* **H4 (valor del nivel frente al valor del regimen).** (H4a, regimen) La linea base "comprar al cierre en la fecha de
  colocacion" rinde mas a 60/120/252 ruedas en fechas permitidas por `"weinstein"` que en todas las fechas.
  (H4b, nivel) Dentro de las fechas permitidas por `"weinstein"`, la estrategia de orden limite en la zona, medida por
  intencion de operar (ITT: desde la fecha de colocacion t hasta t + h; si la orden se llena en k <= t + h el retorno es
  Close[t + h] / entrada - 1, si no se llena vale 0, efectivo sin interes), supera a comprar al cierre de t
  (Close[t + h] / Close[t] - 1).

**Muestra.** Universo del A/B de zonas (seccion 8; lista no publicada alli y fijada aqui): AAPL, ADBE, AMD, AMZN, BAC, CAT,
COST, CRM, CSCO, CVX, DIS, GOOGL, HD, INTC, JNJ, JPM, KO, META, MRK, MSFT, NFLX, NVDA, ORCL, OXY, PEP, PFE, PG, TSLA,
UNH, V, WMT, XOM (32 tickers; contiene los 6 del pool y la watchlist). 10 anios de colocaciones, una cada 21 ruedas
(120 fechas por ticker), datos diarios ajustados de yfinance descargados el 2026-11-29 y congelados en cache. Benchmark del
RS de Mansfield: `benchmark_por_defecto()` (S&P 500).

**Motor.** `backtest_ranges.backtest_ticker` sin modificar, con `params_zonas()` vigentes (orden GTC en `r_sup`, vida 63
ruedas, entrada = min(Open, r_sup), metricas de la seccion 2.2). Cada orden se etiqueta con la etapa y el RS de
`etapa_en(etapas, fecha_de_colocacion)` (ultima semana cerrada antes de la fecha; PIT) y con `entrada_permitida` para las
tres politicas. Los parametros del regimen son los de la literatura que trae `regimen.py` por defecto (SMA 30 semanas,
RS 52 semanas); **no se optimiza nada**, ni en IS ni en OOS.

**Particiones.** Por fecha de colocacion: in-sample (IS) hasta 2021-12-31; out-of-sample (OOS) desde 2022-01-01. Como no
se calibra ningun parametro, el IS solo sirve de comparacion (estabilidad). Walk-forward por ventanas anuales
(anio calendario de colocacion) con las mismas reglas fijas. Salvedad: los parametros de ancho de zona (seccion 8) se
eligieron con un A/B que incluia 2022-2026 en estos mismos tickers; el OOS es limpio para el regimen, no para las zonas.

**Metricas por politica (sin_filtro, evitar_declive, weinstein) y por etapa (1-4).** n ordenes validas (con rango y vida
completa), fill rate, bounce, MAE60/MAE252 (media y mediana), retornos 60/120/252 (media y mediana), exceso sobre la
linea base (llenado frente a compra al cierre en la misma fecha, condicional al llenado), retorno ITT menos base, % de
llenados con retorno a 252 ruedas < -20 % y % con MAE60 < -20 %.

**Inferencia.** Los contrastes se hacen sobre medias (y proporciones). (1) IC95 por bootstrap de bloques
(bloque = ticker x anio de colocacion; 2000 remuestreos, percentil, semilla fija) de la DIFERENCIA entre grupos.
(2) p-valor unilateral (en la direccion de la hipotesis) por permutacion con desplazamiento circular: la secuencia de
etiquetas de regimen de cada ticker se desplaza circularmente en el tiempo (conserva la autocorrelacion de las etiquetas
y la composicion por ticker y rompe su alineacion con los resultados), 2000 permutaciones; para diferencias pareadas
(H4b) se usa inversion de signo por bloques ticker-anio. Robustez (no decide el veredicto, se informa): p-valor con un
desplazamiento comun a todos los tickers (conserva la sincronia de mercado; todos los desplazamientos posibles).
(3) Tamano del efecto: g de Hedges (variables continuas) y h de Cohen (proporciones). (4) Correccion de Holm al 5 %
dentro de cada particion para la familia primaria (H1a, H1b, H2, H4a, H4b: 16 contrastes) y por separado para la
familia secundaria (H3: 3 contrastes).

**Criterio de exito (por particion).** Un contraste "favorable" tiene p de Holm < 0.05 **y** su IC95 bootstrap excluye
el cero en la direccion predicha.
* H1a, H1b (cada una): al menos 3 de sus 4 metricas (ret60, ret120, ret252, MAE60) en la direccion predicha y al menos
  1 contraste favorable. H1 se cumple si se cumplen H1a y H1b.
* H2: MAE60 y cola de perdidas en la direccion predicha, al menos una de las dos favorable, y no inferioridad del fill
  rate (limite inferior del IC95 de la diferencia > -5 pp).
* H3, H4a, H4b: al menos 2 de 3 horizontes en la direccion predicha y al menos 1 contraste favorable.
* Datos insuficientes: algun grupo del contraste con < 20 llenados (metricas de llenado) o < 30 fechas (metricas por
  orden), o < 8 bloques ticker-anio, en la particion OOS.

**Veredicto.** "datos insuficientes" si se da lo anterior en OOS; "soportada en OOS" si se cumple el criterio en OOS;
"solo IS" si se cumple en IS pero no en OOS; "no soportada" en otro caso. Un efecto que solo aparece en IS no se
presenta como logro.

### 9.2 Ejecucion (2026-11-29)

* Datos: yfinance ajustado, descargado el 2026-11-29 (ultima vela 2026-11-27) y congelado en `src/validation/_cache/regimen/`
  (ignorado por git). Benchmark del RS: ^GSPC (`benchmark_por_defecto` con la descarga inyectada desde ese cache).
* 32 tickers x 120 fechas = **3840 colocaciones** (2016-11-17 a 2026-10-29); 3601 ordenes validas (con rango y vida
  completa) y 1208 llenadas. IS: 1984 fechas / 1906 validas / 503 llenadas. OOS: 1856 / 1695 / 705.
* Etapas en la fecha de colocacion (PIT, ultima semana cerrada antes de la fecha): etapa 1 = 525, 2 = 2041, 3 = 553,
  4 = 721; ninguna orden sin etapa. La politica `weinstein` de `regimen.py` admite la etapa 2 y la etapa 1 "tardia" con
  RS de Mansfield > 0 (116 ordenes en etapa 1, 64 de ellas en OOS). Los parametros del regimen son los por defecto del
  modulo (SMA 30 semanas, RS 52 semanas, histeresis de 2 semanas); no se calibro ninguno.
* Valor justo (H3): puntos trimestrales publicados para 31 de 32 tickers (ORCL sin puntos; GOOGL solo desde 2023;
  TSLA hasta 2025-05; DIS desde 2017): 3562 de 3840 colocaciones con valor justo vigente (<= 200 dias), 19.8 % de ellas
  bajo el valor justo.

### 9.3 Resultados por politica y por etapa

Retornos desde el llenado; MAE desde la entrada; "Ret252 < -20 %" y "MAE60 < -20 %" son fracciones de los llenados.

**In-sample (colocacion hasta 2021-12-31)**

| Grupo | Ordenes | Fills | Fill rate | Bounce | Ret60 media / mediana | Ret120 media / mediana | Ret252 media / mediana | MAE60 media / mediana | MAE252 media / mediana | Ret252 < -20 % | MAE60 < -20 % |
|---|---|---|---|---|---|---|---|---|---|---|---|
| sin_filtro | 1906 | 503 | 26.4 % | 59.6 % | 10.2 % / 8.9 % | 19.4 % / 13.4 % | 37.6 % / 28.7 % | -11.0 % / -7.8 % | -17.9 % / -11.3 % | 11.9 % | 15.3 % |
| evitar_declive | 1655 | 371 | 22.4 % | 61.2 % | 10.9 % / 9.1 % | 19.4 % / 13.7 % | 33.4 % / 25.8 % | -10.9 % / -7.8 % | -16.7 % / -11.1 % | 10.2 % | 15.9 % |
| weinstein | 1150 | 225 | 19.6 % | 64.9 % | 11.2 % / 9.0 % | 21.3 % / 15.7 % | 39.0 % / 35.4 % | -12.4 % / -9.8 % | -17.4 % / -13.1 % | 9.3 % | 21.3 % |
| etapa 1 | 269 | 96 | 35.7 % | 55.2 % | 7.3 % / 6.1 % | 16.0 % / 11.4 % | 21.8 % / 19.2 % | -8.5 % / -6.0 % | -17.0 % / -10.7 % | 12.5 % | 5.2 % |
| etapa 2 | 1098 | 207 | 18.9 % | 64.7 % | 11.6 % / 9.2 % | 21.8 % / 15.7 % | 39.7 % / 35.4 % | -12.9 % / -9.9 % | -17.5 % / -13.5 % | 9.7 % | 23.2 % |
| etapa 3 | 288 | 68 | 23.6 % | 58.8 % | 14.0 % / 12.6 % | 17.0 % / 15.4 % | 30.3 % / 22.3 % | -8.1 % / -5.2 % | -13.9 % / -7.1 % | 8.8 % | 8.8 % |
| etapa 4 | 251 | 132 | 52.6 % | 55.3 % | 8.4 % / 6.4 % | 19.3 % / 10.4 % | 49.5 % / 32.1 % | -11.5 % / -7.6 % | -21.2 % / -12.6 % | 16.7 % | 13.6 % |
| weinstein + bajo VJ | 145 | 27 | 18.6 % | 63.0 % | 9.6 % / 5.8 % | 18.0 % / 13.7 % | 44.1 % / 24.8 % | -8.5 % / -7.6 % | -13.7 % / -13.9 % | 3.7 % | 3.7 % |
| weinstein + sobre VJ | 881 | 180 | 20.4 % | 65.0 % | 10.6 % / 8.8 % | 22.0 % / 15.6 % | 38.6 % / 35.7 % | -12.9 % / -9.6 % | -17.8 % / -12.3 % | 10.6 % | 23.9 % |

| Grupo | Fechas | Base 60 / 120 / 252 (media) | Exceso condicional al fill 60 / 252 | ITT 60 / 252 | ITT - base 60 / 120 / 252 |
|---|---|---|---|---|---|
| sin_filtro | 1984 | 6.4 % / 11.8 % / 24.6 % | 10.0 % / 11.4 % | 2.0 % / 9.4 % | -4.4 % / -7.3 % / -14.9 % |
| evitar_declive | 1731 | 6.1 % / 11.4 % / 22.5 % | 11.9 % / 12.6 % | 1.7 % / 7.0 % | -4.6 % / -7.7 % / -15.2 % |
| weinstein | 1225 | 5.8 % / 11.1 % / 23.7 % | 13.9 % / 16.0 % | 1.4 % / 7.0 % | -4.6 % / -7.6 % / -16.2 % |
| etapa 1 | 269 | 5.7 % / 10.7 % / 19.4 % | 6.8 % / 8.2 % | 2.2 % / 7.3 % | -3.5 % / -6.1 % / -12.1 % |
| etapa 2 | 1173 | 5.9 % / 11.3 % / 24.1 % | 14.7 % / 16.0 % | 1.3 % / 7.0 % | -4.8 % / -7.9 % / -16.7 % |
| etapa 3 | 289 | 7.5 % / 12.5 % / 19.3 % | 10.3 % / 8.2 % | 2.4 % / 7.0 % | -4.9 % / -8.4 % / -12.0 % |
| etapa 4 | 253 | 7.9 % / 14.5 % / 38.4 % | 4.7 % / 8.3 % | 4.3 % / 24.9 % | -3.4 % / -5.0 % / -13.5 % |

**Out-of-sample (colocacion desde 2022-01-01)**

| Grupo | Ordenes | Fills | Fill rate | Bounce | Ret60 media / mediana | Ret120 media / mediana | Ret252 media / mediana | MAE60 media / mediana | MAE252 media / mediana | Ret252 < -20 % | MAE60 < -20 % |
|---|---|---|---|---|---|---|---|---|---|---|---|
| sin_filtro | 1695 | 705 | 41.6 % | 60.0 % | 7.2 % / 4.6 % | 14.4 % / 8.5 % | 30.6 % / 20.2 % | -10.9 % / -8.2 % | -16.9 % / -11.8 % | 10.1 % | 14.5 % |
| evitar_declive | 1250 | 422 | 33.8 % | 59.0 % | 8.7 % / 5.4 % | 15.9 % / 11.7 % | 25.0 % / 17.6 % | -9.8 % / -7.3 % | -15.9 % / -10.8 % | 11.4 % | 11.6 % |
| weinstein | 808 | 219 | 27.1 % | 63.0 % | 10.9 % / 5.7 % | 21.4 % / 16.1 % | 29.2 % / 24.8 % | -9.5 % / -7.0 % | -15.2 % / -8.9 % | 10.7 % | 11.0 % |
| etapa 1 | 244 | 115 | 47.1 % | 56.5 % | 5.2 % / 4.5 % | 10.9 % / 7.5 % | 28.6 % / 17.3 % | -9.6 % / -6.6 % | -13.5 % / -9.3 % | 6.3 % | 10.4 % |
| etapa 2 | 749 | 200 | 26.7 % | 64.5 % | 11.7 % / 6.0 % | 22.8 % / 17.0 % | 29.0 % / 24.8 % | -9.3 % / -7.1 % | -15.2 % / -10.0 % | 11.3 % | 11.0 % |
| etapa 3 | 257 | 107 | 41.6 % | 51.4 % | 7.0 % / 3.9 % | 8.9 % / 4.9 % | 13.8 % / 8.5 % | -10.8 % / -8.2 % | -20.0 % / -13.6 % | 17.2 % | 14.0 % |
| etapa 4 | 445 | 283 | 63.6 % | 61.5 % | 4.9 % / 2.2 % | 12.2 % / 6.8 % | 38.5 % / 22.5 % | -12.5 % / -10.2 % | -18.3 % / -14.2 % | 8.2 % | 18.9 % |
| weinstein + bajo VJ | 98 | 25 | 25.5 % | 68.0 % | 18.1 % / 6.9 % | 24.3 % / 9.7 % | 32.7 % / 19.2 % | -5.0 % / -3.8 % | -7.5 % / -5.5 % | 4.5 % | 0.0 % |
| weinstein + sobre VJ | 678 | 184 | 27.1 % | 63.0 % | 9.7 % / 4.8 % | 20.2 % / 16.7 % | 29.2 % / 26.1 % | -9.8 % / -7.4 % | -16.1 % / -10.2 % | 10.9 % | 11.4 % |

| Grupo | Fechas | Base 60 / 120 / 252 (media) | Exceso condicional al fill 60 / 252 | ITT 60 / 252 | ITT - base 60 / 120 / 252 |
|---|---|---|---|---|---|
| sin_filtro | 1856 | 4.3 % / 9.6 % / 23.2 % | 7.5 % / 8.9 % | 2.5 % / 12.1 % | -2.0 % / -4.0 % / -10.5 % |
| evitar_declive | 1388 | 4.6 % / 9.8 % / 21.4 % | 9.2 % / 9.9 % | 2.4 % / 7.9 % | -2.5 % / -5.0 % / -12.7 % |
| weinstein | 932 | 5.0 % / 11.1 % / 24.0 % | 11.4 % / 11.3 % | 2.4 % / 7.6 % | -3.1 % / -6.3 % / -15.3 % |
| etapa 1 | 256 | 4.5 % / 8.5 % / 24.5 % | 6.5 % / 8.8 % | 2.1 % / 12.4 % | -2.5 % / -3.7 % / -12.1 % |
| etapa 2 | 868 | 5.0 % / 11.4 % / 23.6 % | 12.0 % / 11.0 % | 2.4 % / 7.5 % | -3.1 % / -6.3 % / -14.9 % |
| etapa 3 | 264 | 3.5 % / 6.3 % / 11.7 % | 6.8 % / 9.0 % | 2.6 % / 4.6 % | -0.8 % / -2.2 % / -7.2 % |
| etapa 4 | 468 | 3.4 % / 8.9 % / 28.4 % | 5.0 % / 7.4 % | 2.7 % / 23.5 % | -0.6 % / -1.3 % / -4.6 % |

"Exceso condicional al fill" = ret(h) desde el llenado menos la base de la misma fecha de colocacion, solo en ordenes
llenadas (como en 2.3). Es positivo por construccion de muestra (solo entran las ordenes cuyo precio cayo hasta la zona y
se mide desde una entrada posterior y mas baja) y **no** mide el valor del nivel; para eso esta el ITT (H4b), que incluye
las ordenes no llenadas.

### 9.4 Contrastes pre-registrados

Diferencias de medias A - B (en MAE, positivo = menos adversa). "p permutacion" = unilateral, desplazamiento circular por
ticker (decide); "p desplaz. comun" = mismo desplazamiento para todos los tickers (robustez); H4b usa inversion de signo
por bloques. Efecto: g de Hedges (h de Cohen en `perdida20`). Holm dentro de la familia primaria (16) y de la secundaria
(H3, 3).

**OOS**

| Contraste | A - B (media) | IC95 bootstrap | n A / n B | p permutacion | p Holm | p desplaz. comun | Efecto | Favorable |
|---|---|---|---|---|---|---|---|---|
| H1a_ret60 | 6.02 % | [0.56 %, 11.22 %] | 219 / 280 | 0.132 | 1.000 | 0.207 | 0.254 | no |
| H1a_ret120 | 9.12 % | [0.70 %, 17.03 %] | 201 / 272 | 0.254 | 1.000 | 0.259 | 0.263 | no |
| H1a_ret252 | -9.31 % | [-28.40 %, 6.52 %] | 177 / 243 | 0.948 | 1.000 | 0.741 | -0.158 | no |
| H1a_mae60 | 2.97 % | [0.77 %, 5.13 %] | 219 / 280 | 0.126 | 1.000 | 0.190 | 0.299 | no |
| H1b_ret60 | 3.71 % | [0.56 %, 6.88 %] | 219 / 702 | 0.048 | 0.720 | 0.190 | 0.154 | no |
| H1b_ret120 | 6.97 % | [2.03 %, 11.96 %] | 201 / 666 | 0.063 | 0.826 | 0.224 | 0.204 | no |
| H1b_ret252 | -1.46 % | [-11.74 %, 7.37 %] | 177 / 584 | 0.948 | 1.000 | 0.741 | -0.027 | no |
| H1b_mae60 | 1.33 % | [0.03 %, 2.77 %] | 219 / 702 | 0.034 | 0.544 | 0.155 | 0.136 | no |
| H2_mae60 | 1.09 % | [0.38 %, 1.87 %] | 422 / 702 | 0.059 | 0.826 | 0.172 | 0.111 | no |
| H2_perdida20 | 1.33 % | [-2.10 %, 4.79 %] | 341 / 584 | 0.993 | 1.000 | 0.897 | 0.043 | no |
| H4a_base60 | 0.69 % | [-0.47 %, 1.85 %] | 889 / 1792 | 0.532 | 1.000 | 0.397 | 0.038 | no |
| H4a_base120 | 1.49 % | [-0.66 %, 3.68 %] | 834 / 1696 | 0.559 | 1.000 | 0.379 | 0.054 | no |
| H4a_base252 | 0.78 % | [-4.42 %, 6.23 %] | 718 / 1472 | 0.905 | 1.000 | 0.552 | 0.017 | no |
| H4b_itt60 | -3.08 % | [-4.53 %, -1.55 %] | 808 / - | 1.000 | 1.000 | n/d | -0.198 | no |
| H4b_itt120 | -6.26 % | [-9.21 %, -3.49 %] | 778 / - | 1.000 | 1.000 | n/d | -0.259 | no |
| H4b_itt252 | -15.26 % | [-21.04 %, -9.58 %] | 674 / - | 1.000 | 1.000 | n/d | -0.398 | no |
| H3_ret60 | 8.43 % | [-4.30 %, 27.24 %] | 25 / 184 | 0.005 | 0.016 | 0.017 | 0.323 | no |
| H3_ret120 | 4.08 % | [-12.92 %, 25.62 %] | 23 / 168 | 0.026 | 0.052 | 0.034 | 0.124 | no |
| H3_ret252 | 3.52 % | [-23.83 %, 35.44 %] | 22 / 147 | 0.075 | 0.075 | 0.086 | 0.079 | no |

No inferioridad del fill (H2), OOS: -7.83 % IC95 [-10.30 %, -5.43 %]; no inferior: False

**IS**

| Contraste | A - B (media) | IC95 bootstrap | n A / n B | p permutacion | p Holm | p desplaz. comun | Efecto | Favorable |
|---|---|---|---|---|---|---|---|---|
| H1a_ret60 | 2.79 % | [-3.73 %, 9.79 %] | 225 / 132 | 0.550 | 1.000 | 0.516 | 0.120 | no |
| H1a_ret120 | 2.01 % | [-11.15 %, 15.92 %] | 225 / 132 | 0.727 | 1.000 | 0.565 | 0.051 | no |
| H1a_ret252 | -10.48 % | [-55.86 %, 27.78 %] | 225 / 132 | 0.803 | 1.000 | 0.758 | -0.131 | no |
| H1a_mae60 | -0.87 % | [-4.75 %, 2.56 %] | 225 / 132 | 0.893 | 1.000 | 0.694 | -0.075 | no |
| H1b_ret60 | 0.92 % | [-1.79 %, 3.81 %] | 225 / 503 | 0.518 | 1.000 | 0.403 | 0.042 | no |
| H1b_ret120 | 1.97 % | [-2.81 %, 7.06 %] | 225 / 503 | 0.514 | 1.000 | 0.435 | 0.053 | no |
| H1b_ret252 | 1.41 % | [-12.54 %, 13.67 %] | 225 / 503 | 0.594 | 1.000 | 0.645 | 0.020 | no |
| H1b_mae60 | -1.37 % | [-2.97 %, 0.18 %] | 225 / 503 | 0.995 | 1.000 | 1.000 | -0.125 | no |
| H2_mae60 | 0.18 % | [-0.65 %, 1.09 %] | 371 / 503 | 0.685 | 1.000 | 0.532 | 0.016 | no |
| H2_perdida20 | -1.69 % | [-6.33 %, 1.39 %] | 371 / 503 | 0.415 | 1.000 | 0.371 | -0.054 | no |
| H4a_base60 | -0.52 % | [-1.35 %, 0.32 %] | 1225 / 1984 | 0.995 | 1.000 | 0.952 | -0.032 | no |
| H4a_base120 | -0.73 % | [-2.45 %, 1.02 %] | 1225 / 1984 | 0.979 | 1.000 | 0.806 | -0.028 | no |
| H4a_base252 | -0.91 % | [-5.41 %, 3.16 %] | 1225 / 1984 | 0.874 | 1.000 | 0.645 | -0.017 | no |
| H4b_itt60 | -4.58 % | [-5.78 %, -3.46 %] | 1150 / - | 1.000 | 1.000 | n/d | -0.294 | no |
| H4b_itt120 | -7.61 % | [-9.63 %, -5.64 %] | 1150 / - | 1.000 | 1.000 | n/d | -0.337 | no |
| H4b_itt252 | -16.22 % | [-21.22 %, -11.70 %] | 1150 / - | 1.000 | 1.000 | n/d | -0.363 | no |
| H3_ret60 | -0.96 % | [-8.31 %, 5.29 %] | 27 / 180 | 0.440 | 0.881 | 0.468 | -0.044 | no |
| H3_ret120 | -4.00 % | [-18.62 %, 7.56 %] | 27 / 180 | 0.442 | 0.881 | 0.548 | -0.105 | no |
| H3_ret252 | 5.50 % | [-33.24 %, 47.50 %] | 27 / 180 | 0.263 | 0.789 | 0.242 | 0.083 | no |

No inferioridad del fill (H2), IS: -3.97 % IC95 [-5.74 %, -2.44 %]; no inferior: False

### 9.5 Walk-forward anual (reglas fijas; diferencias de medias, sin tests)

| Anio | Particion | Ordenes weinstein / sin filtro / etapa 4 | Fills | H1a ret60 | H1a ret252 | H1a MAE60 | H1b ret60 | H1b ret120 | H1b ret252 | H1b MAE60 | H2 MAE60 | H2 fill | H4a base60 | H4b ITT-base60 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2016 | IS | 39 / 62 / 6 | 5 / 11 / 1 | -15.1 % | -28.7 % | -3.5 % | 5.9 % | 2.2 % | 10.1 % | -0.5 % | -0.3 % | 0.1 % | 0.5 % | -8.0 % |
| 2017 | IS | 265 / 372 / 30 | 14 / 38 / 9 | 5.7 % | -17.9 % | -5.1 % | 5.4 % | 3.5 % | -9.2 % | -1.3 % | -1.2 % | -1.7 % | 1.0 % | -7.3 % |
| 2018 | IS | 216 / 352 / 44 | 42 / 95 / 15 | -7.8 % | -16.3 % | -2.2 % | -3.2 % | -2.4 % | -1.4 % | -2.3 % | 0.0 % | -1.0 % | -1.3 % | -2.4 % |
| 2019 | IS | 214 / 383 / 71 | 46 / 120 / 42 | 5.0 % | -15.0 % | 2.0 % | 1.4 % | 2.5 % | 0.8 % | 0.1 % | 1.1 % | -6.3 % | -1.1 % | -3.4 % |
| 2020 | IS | 208 / 373 / 82 | 72 / 155 / 51 | 9.6 % | 4.2 % | 0.0 % | 4.7 % | 7.0 % | 5.2 % | -0.6 % | 0.3 % | -5.8 % | -0.7 % | -4.2 % |
| 2021 | IS | 208 / 364 / 18 | 46 / 84 / 14 | -1.9 % | 21.9 % | -6.8 % | -4.1 % | -3.0 % | 5.8 % | -3.1 % | -0.7 % | -2.8 % | -1.0 % | -4.4 % |
| 2022 | OOS | 134 / 376 / 176 | 47 / 215 / 130 | -0.5 % | -31.6 % | 3.1 % | -0.0 % | -2.6 % | -19.8 % | 2.5 % | 0.9 % | -14.7 % | 0.5 % | 0.4 % |
| 2023 | OOS | 222 / 376 / 73 | 55 / 121 / 38 | 6.6 % | 23.5 % | 0.6 % | 4.1 % | 5.5 % | 13.3 % | 0.4 % | 0.1 % | -4.8 % | 1.6 % | -6.3 % |
| 2024 | OOS | 196 / 361 / 49 | 40 / 125 / 32 | 11.0 % | 3.2 % | 1.5 % | 6.3 % | 8.4 % | 8.6 % | -0.6 % | 0.7 % | -4.8 % | 0.4 % | -1.8 % |
| 2025 | OOS | 151 / 372 / 91 | 46 / 153 / 49 | 0.0 % | -26.7 % | -0.0 % | 0.0 % | 9.2 % | -14.2 % | -0.9 % | 0.4 % | -4.1 % | -2.7 % | -0.9 % |
| 2026 | OOS | 105 / 210 / 56 | 31 / 91 / 34 | 9.6 % | n/d | 4.9 % | 4.0 % | 17.6 % | n/d | 2.2 % | 1.5 % | -6.3 % | 0.8 % | -6.2 % |

Estabilidad del signo (anios en la direccion predicha / anios con dato; en el fill, anios con caida menor que 5 pp):
H1a ret60 3/6 IS y 4/5 OOS; H1a ret120 3/6 y 4/5; H1a ret252 2/6 y 2/4; H1a MAE60 2/6 y 4/5; H1b ret60 4/6 y 4/5;
H1b ret120 4/6 y 4/5; H1b ret252 4/6 y 2/4; H1b MAE60 1/6 y 3/5; H2 MAE60 3/6 y 5/5; H2 cola 4/6 y 1/4; H2 fill 4/6 y
3/5; H4a base60 2/6 y 4/5; H4b ITT-base60 0/6 y 1/5 (120 y 252: 0 en todos los anios). Varios "aciertos" OOS son
diferencias de centesimas (2025: H1a ret60 +0.03 pp, H1b ret60 +0.03 pp; 2022: H1b ret60 -0.02 pp), asi que el 4/5 a
60 ruedas es mas fragil de lo que parece.

### 9.6 Cross-check con vectorbt

Venv aislado fuera del proyecto (vectorbt 1.2.2, pandas 3.1.1, numpy 2.5.5, numba 0.68.1; vectorbt NO es dependencia
del proyecto). Muestra: AAPL, OXY y JPM, colocaciones OOS con rango (170 ordenes). El llenado se re-implemento de forma
independiente (primera barra con Low <= r_sup en las 63 siguientes, entrada = min(Open, r_sup)) y el P&L se calculo con
`vectorbt.Portfolio.from_orders` (una columna por operacion, compra de todo el efectivo al precio de entrada, cierre de la
posicion al cierre de la barra de salida, solo largos, sin comisiones).

| Variable | n | Max. dif. absoluta | Fuera de tolerancia (1e-9) | Media vectorbt | Media backtest_ranges |
|---|---|---|---|---|---|
| Llenados | 170 ordenes | 60 frente a 60, misma barra en todas, entrada identica | 0 | | |
| ret60 / ret120 / ret252 | 59 / 59 / 54 | 2.2e-16 | 0 | 6.77 % / 12.40 % / 20.95 % | identicas |
| ITT 60 / 120 / 252 | 164 / 155 / 134 | 2.2e-16 | 0 | 2.05 % / 4.51 % / 8.15 % | identicas |
| Base 60 / 120 / 252 | 164 / 155 / 134 | 2.2e-16 | 0 | 4.50 % / 8.58 % / 17.77 % | identicas |

Discrepancias: ninguna en la version final. La primera ejecucion dio retornos de hasta -175 % en vectorbt; la causa era
del script de verificacion (con `direction="both"`, `size=-inf` no cierra el largo sino que abre un corto); con
`direction="longonly"` la coincidencia es exacta. Comision informativa de 10 pb por lado: resta 0.21 pp de media a 60
ruedas y 0.24 pp a 252 (no cambia ninguna conclusion). El resultado se guarda en
`src/validation/_cache/regimen/cross_check_vectorbt.json` y se copia en `resultados_regimen.json`.

### 9.7 Veredictos (criterio de 9.1, sin cambios)

| Hipotesis | Veredicto | Resumen |
|---|---|---|
| H1a (weinstein frente a etapa 4) | **no soportada** | OOS: +6.0 pp ret60, +9.1 pp ret120, +3.0 pp MAE60 con IC95 bootstrap que excluyen el 0, pero p de permutacion 0.13-0.25 (Holm 1.0) y ret252 -9.3 pp (signo contrario). IS: nada (p >= 0.55). |
| H1b (weinstein frente a sin filtro) | **no soportada** | OOS: +3.7 pp ret60 (p = 0.048), +7.0 pp ret120 (p = 0.063), +1.3 pp MAE60 (p = 0.034); tras Holm p >= 0.54; ret252 -1.5 pp. IS: nada y MAE60 peor (-1.4 pp). |
| H1 (H1a y H1b) | **no soportada** | |
| H2 (evitar_declive) | **no soportada** | OOS: MAE60 +1.1 pp (IC [0.4, 1.9], Holm 0.83), pero la cola ret252 < -20 % empeora (+1.3 pp) y el fill cae 7.8 pp (IC [-10.3, -5.4]: falla la no inferioridad). IS: fill -4.0 pp, tambien falla. |
| H3 (bajo valor justo, secundaria, no plenamente PIT) | **no soportada** | OOS: +8.4 pp ret60 con p = 0.005 (Holm 0.016) pero IC95 [-4.3, +27.2] con 25 llenados de 10 tickers (CRM, CSCO, CVX, INTC, JPM, NVDA, OXY, PEP, PFE, XOM): no es favorable con el criterio. IS: -1.0 y -4.0 pp a 60 y 120. |
| H4a (valor del regimen en la linea base) | **no soportada** | Comprar al cierre en fechas weinstein frente a todas: +0.7 / +1.5 / +0.8 pp OOS y -0.5 / -0.7 / -0.9 pp IS; nada significativo. |
| H4b (valor del nivel, ITT) | **no soportada** (efecto de signo contrario) | Dentro de weinstein, la orden limite rinde menos que comprar al cierre: -3.1 / -6.3 / -15.3 pp OOS y -4.6 / -7.6 / -16.2 pp IS a 60/120/252, con IC que excluyen el 0 en contra de la hipotesis. |

**Lectura.**
* El filtro de regimen **no tiene soporte empirico fuera de muestra** con el criterio pre-registrado. Hay una senal
  descriptiva en OOS a 60-120 ruedas (la etapa 2 rinde mas y sufre algo menos de MAE60 que la etapa 4 y que el conjunto
  sin filtro, en 4 de 5 anios), pero (i) no existe en IS, (ii) se invierte a 252 ruedas, y (iii) no sobrevive a la prueba
  que conserva la estructura temporal: el bootstrap por bloques ticker-anio trata como independientes bloques del mismo
  anio que estan muy correlacionados (2022 concentra 176 de las 445 ordenes OOS en etapa 4), mientras que el desplazamiento
  circular, y aun mas el comun (p 0.16-0.26), indican que la diferencia es compatible con el calendario del mercado
  (bajista 2022, alcista 2023-2024) y no con una ventaja propia de la etapa. No se presenta como mejora.
* **Comprar zonas en etapa 4 no fue malo a 1 anio en este universo:** OOS ret252 medio 38.5 % (mediana 22.5 %) frente a
  29.2 % (24.8 %) en weinstein; IS 49.5 % frente a 39.0 %. A cambio, peor MAE60 (-12.5 % frente a -9.5 % OOS) y mas
  llenados con MAE60 < -20 % (18.9 % frente a 11.0 %). Es lo esperable en grandes capitalizaciones supervivientes que se
  recuperaron de 2020 y 2022 (sesgo de supervivencia) y contradice, para este universo y horizonte, la regla "nunca
  comprar en etapa 4"; no se generaliza.
* **El nivel no aporta frente a comprar ya (H4b):** el 73 % de las ordenes en weinstein no se llena (fill 27.1 % OOS) y el
  coste de oportunidad en un mercado alcista domina. El "exceso condicional al fill" (+11.4 pp a 60 ruedas) es un artefacto
  de seleccion. Esto no contradice 2.3 (que ya decia que no hay alfa demostrada) y lo precisa: medida por intencion de
  operar, la orden limite en la zona rinde menos que la compra a mercado en todos los horizontes, en IS y en OOS.
* H3 apunta en la direccion esperada en OOS, pero con 22-25 llenados, IC enormes, puntos no plenamente PIT y signo
  contrario en IS; queda como hipotesis abierta que requeriria series de valoracion PIT y mas muestra.
* Para la UI: el regimen puede mostrarse como **contexto descriptivo** (en que etapa esta el activo), no como un filtro
  validado que mejore las entradas.

### 9.8 Cambios respecto al pre-registro y notas de implementacion

* Hipotesis, metricas, muestra, particiones, inferencia y criterios: **sin cambios** respecto a 9.1.
* Etapa nula: `etiquetar_regimen` pasa `etapa=None` a `entrada_permitida` y decide la politica de `regimen.py`
  (`evitar_declive` -> True, `weinstein` -> False). Sin efecto: ninguna orden quedo sin etapa.
* Valor justo: la serie se reconstruye con `anios=12` para que haya puntos publicados en toda la ventana de 10 anios; se
  usan solo `puntos_trimestrales`, como estaba previsto.
* Antes de la ejecucion principal solo se vieron, de la muestra del cross-check (3 tickers, OOS), conteos de llenados y
  medias agregadas sin separar por regimen.
* `src/levels/volume_liquidity.py` fue modificado en paralelo por otro modulo (convenciones del perfil de volumen
  configurables, valores por defecto historicos). Se comprobo que las anclas cacheadas coinciden exactamente con el codigo
  actual (AAPL, AMZN y OXY, 8 fechas cada uno).

### 9.9 Limitaciones

* **Sesgo de supervivencia:** 32 grandes capitalizaciones elegidas hoy; favorece comprar caidas (etapa 4) de empresas que
  sobrevivieron y se recuperaron.
* **Regimen de mercado:** 2016-2026 mayormente alcista; el OOS tiene un unico mercado bajista (2022), de modo que "etapa 4"
  en OOS es en buena parte "2022". Con ~5 anios por particion la potencia para separar regimen de calendario es baja.
* **Solapamiento:** ordenes mensuales con vida de 63 ruedas y horizontes de hasta 252 ruedas; las observaciones no son
  independientes. El bootstrap por bloques ticker-anio no captura la correlacion entre tickers del mismo anio (por eso
  sus IC son mas estrechos que lo que indica la permutacion); los p de permutacion por ticker tampoco capturan del todo la
  sincronia (el desplazamiento comun, con p minimo 1/58 en OOS, es la version conservadora).
* **OOS no limpio para las zonas:** sus parametros de ancho se eligieron con un A/B que incluia 2022-2026 (seccion 8); el
  OOS solo es limpio para el regimen.
* **H3 no plenamente PIT:** Rf, ERP, beta y sector vigentes; XBRL con posibles reexpresiones; universo reducido (ORCL sin
  datos, GOOGL desde 2023).
* **ITT (H4b):** el efectivo no rinde interes y no se ajusta por riesgo (la orden limite esta invertida menos tiempo); no
  hay costos de transaccion ni impuestos (10 pb por lado restan ~0.2 pp, ver 9.6).
* Las metricas de llenado (ret, MAE, cola) son condicionales a que la orden se llene, y la politica cambia que ordenes
  se llenan; por eso H4b compara por intencion de operar.

### 9.10 Reproduccion y tiempos

`.\.venv\Scripts\python.exe -m src.validation.regimen_backtest` (opciones: `--tickers`, `--sin-vj`, `--procesos`,
`--n-boot`, `--n-perm`, `--reusar`). Primera ejecucion (red): descarga de 34 series 22 s; anclas walk-forward de 32
tickers en 7 procesos 194 s; valor justo de 32 tickers (EDGAR) 84 s. Con caches: ordenes etiquetadas 6 s y estadistica
(2000 bootstrap y 2000 permutaciones por contraste, IS y OOS) 30 s. El cross-check con vectorbt (3 s) se ejecuta aparte
en un venv aislado y su JSON se incorpora si existe en el cache. Tests sin red: `tests/test_regimen_backtest.py`.

## 10. Valor justo frente a InvestingPro y fuentes de datos (2026-12-22, v2.2.0)

**Referencias.** 97 valores publicados por InvestingPro de 76 tickers, con los insumos reconstruidos a la fecha de cada valor. Un
valor que el modelo no puede calcular cuenta como error del 100 %.

| Version | Error absoluto medio | Mediano | Sin valor |
|---|---|---|---|
| 2.1.4 | 16.94 % | 12.56 % | 2 |
| 2.2.0 | 14.98 % | 11.84 % | 1 |

Los cambios son correcciones de datos, no ajustes de parametros: historia de la SEC perdida (ORCL por una fecha 2199; SYY, DIS, CI y
MRVL por cambio de CIK), etiquetas IFRS ausentes (SPOT, SAP), ingresos parciales (OWL), acciones x1000 (TBLA), y flujo de caja de
emisores extranjeros tomado de sus 4 ultimos trimestres en vez del campo `freeCashflow` de Yahoo, que no es OCF - CapEx (ASML: 10.4
frente a 21.0 mil M EUR). NVDA, AVGO, NFLX, JPM, O y KO no cambian; ASML y TSM si, y quedan mas cerca de InvestingPro.

| Referencia | InvestingPro | 2.1.4 | 2.2.0 |
|---|---|---|---|
| MELI (2026-11-30) | 1688.99 | +16.2 % | +16.2 % |
| SMEGF (2026-11-30) | 160.64 | +11.8 % | +9.9 % |
| MU (2026-11-30) | 973.36 | -5.3 % | -5.3 % |
| SPOT (2026-11-30) | 544.98 | -7.4 % | -8.3 % |
| TKO (2026-11-30) | 250.51 | -0.9 % | -0.9 % |
| ASML (2026-11-12) | potencial -3.6 % | +22.8 % | +14.2 % |
| TSM (2026-11-12) | potencial +12.9 % | +10.8 % | +4.5 % |

**Cambio de metodo rechazado.** Se probo acercar el metodo a la documentacion publica de Finbox (medianas de todo el sector, DDM con
dividendo ajustado, EPV activo, g de 3.8 %, prima de 5.0 %). La ganancia no se distingue de cero (+0.18 pp, IC95 [-3.3, +3.9]; gana en
43 valores y pierde en 54) y empeora MU, SPOT y TKO. No se adopta.

**Fuentes.** La tasa a 10 anios usa ^TNX y, si falla, US Treasury y FRED; el tipo de cambio usa yfinance y, si falla, Frankfurter. Son
gratuitas y sin clave. Descartadas: Stooq y Nasdaq (sin respuesta), Damodaran (medias anuales), datos masivos de la SEC (duplican
`companyfacts`), FMP (plan gratuito sin confirmar).

**Limites.** InvestingPro no publica sus pares, su consenso ni sus cifras normalizadas: no se puede reproducir exactamente. Las 97
referencias sirvieron para encontrar los defectos, asi que no son una validacion independiente. Pendiente: en algunos emisores de
EE. UU. sin cadena trimestral de CapEx en la SEC (TKO, VZ, FCX, JLL, INCY, CI) sigue usandose el flujo de caja del resumen de Yahoo;
FDX pierde su historia por un cambio de ejercicio fiscal.
