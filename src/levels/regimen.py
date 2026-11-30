"""Filtro de regimen: etapas de Stan Weinstein (SMA de 30 semanas) y Fuerza Relativa de Mansfield.

Referencias metodologicas
-------------------------
* Stan Weinstein, *Secrets for Profiting in Bull and Bear Markets* (1988), caps. 2-4: el ciclo de cuatro etapas
  (1 base, 2 avance, 3 techo, 4 declive) se lee en el grafico SEMANAL con la media movil de 30 semanas: su pendiente
  (sube / plana / baja), la posicion del precio respecto de ella y la fuerza relativa frente al mercado. Weinstein solo
  compra en etapa 2 (idealmente en la ruptura desde la etapa 1) y nunca en etapa 4.
* Fuerza Relativa de Mansfield (servicio de graficos de Mansfield, popularizada por Weinstein): RS = close / close del
  indice; Mansfield = (RS / SMA(RS, 52 semanas) - 1) x 100. Positivo = el titulo bate al mercado frente a su propio
  ultimo anio.
* Implementacion de referencia revisada: ksanjay/stage-analysis-stocks (Apache-2.0). Esa implementacion NO usa la
  SMA de 30 semanas ni la RS de Mansfield: clasifica con barras DIARIAS por el cruce de la SMA50 con la SMA200 y la
  posicion del cierre respecto de la SMA200 (2: C > SMA200 y SMA50 > SMA200; 4: C < SMA200 y SMA50 < SMA200;
  1: C < SMA200 y SMA50 > SMA200; 3: C > SMA200 y SMA50 < SMA200), sin pendiente, sin RS, sin histeresis y sin
  dependencia de la etapa previa. Aqui se sigue la definicion del libro (semanal, pendiente de la SMA30, RS de
  Mansfield, 1 y 3 distinguidas por la etapa previa, histeresis). Las diferencias se cuantifican en el informe de
  auditoria; ningun codigo de esa implementacion se copia.

Construccion semanal SIN look-ahead (``semanal``)
-------------------------------------------------
Barras ``W-FRI``: la semana se etiqueta con su viernes; ``close`` es el cierre del ultimo dia habil con datos de esa
semana (``fecha_ultimo_dia``; jueves si el viernes es feriado). Una semana solo se incluye cuando esta CERRADA:
(a) existe un dato diario posterior a su viernes, o (b) la fecha de corte (por defecto, la fecha del ultimo dato
diario) es >= su viernes. Asi, con datos hasta un miercoles la semana en curso se descarta; con datos hasta el viernes
se incluye. Si el viernes es feriado y los datos terminan el jueves, la semana queda "abierta" hasta que llegue el dato
del lunes siguiente o se pase ``fecha_corte`` >= viernes (criterio conservador: como mucho una semana de retraso,
nunca adelanto). Si se pasa ``fecha_corte``, los datos diarios posteriores se descartan (corte point-in-time).

Reglas de clasificacion (``etapas_weinstein``; constantes nombradas abajo, todas sobreescribibles via ``**params``)
------------------------------------------------------------------------------------------------------------------
1. ``pendiente_sma30w`` = cambio % de la SMA30 en ``K_PENDIENTE`` semanas. Tendencia de la media con histeresis de
   Schmitt: pasa a "sube" (+1) si pendiente >= ``UMBRAL_TENDENCIA_PCT`` y a "baja" (-1) si <= -umbral; vuelve a "plana"
   (0) solo cuando |pendiente| <= ``UMBRAL_PLANA_PCT``; entre ambos umbrales conserva el estado anterior.
2. Etapa candidata de la semana (``etapa_candidata``), dada la etapa vigente previa ``p``:
   * media SUBE y precio > SMA30: 2 si RS Mansfield > 0; si RS <= 0 se mantiene 2 (si p == 2), 3 (si p == 3) o 1
     ("base tardia", si p es 1, 4 o ninguna).
   * media SUBE y precio <= SMA30: si p == 2, sigue 2 mientras el precio no caiga mas de ``TOLERANCIA_RETROCESO_PCT``
     bajo la media (retroceso normal de etapa 2); si cae mas, 3. Si p == 3, 3; si no, 1.
   * media BAJA y precio < SMA30: 4.
   * media BAJA y precio >= SMA30: si p == 4, sigue 4 salvo que el precio supere la media en mas de
     ``TOLERANCIA_RETROCESO_PCT`` (entonces 1, inicio de base); si p es 2 o 3, 3; si p == 1, 1; sin previa, 1.
   * media PLANA: 1 si p es 4 o 1; 3 si p es 2 o 3; sin previa, segun la pendiente larga de la media
     (``K_PENDIENTE_LARGA`` semanas): bajaba -> 1, subia -> 3.
3. Histeresis de etapa: la etapa vigente cambia solo cuando la misma candidata se repite ``SEMANAS_CONFIRMACION``
   semanas consecutivas (la primera semana valida toma la candidata directamente). El cambio se fecha en la semana de
   confirmacion (no se reescriben semanas pasadas: point-in-time).
4. Datos insuficientes -> ``etapa`` nula (``<NA>``) con ``motivo``: menos de ``n_sma`` semanas (sin SMA30), menos de
   ``n_sma + K_PENDIENTE`` (sin pendiente) o menos de ``n_rs`` semanas de RS (sin Mansfield).

``confianza`` (0-1) es una puntuacion heuristica, no una probabilidad: media de la holgura de las condiciones de la
etapa (pendiente, distancia a la media y, en 2/4, la RS) x factor de persistencia (0.5 + 0.5 x min(semanas/8, 1)),
y x 0.5 si la candidata de la semana contradice la etapa vigente (transicion pendiente de confirmar).
"""
from __future__ import annotations

import os
import time
import warnings

import numpy as np
import pandas as pd

# --- Parametros (Weinstein 1988 + convenciones documentadas) ----------------------------------------
N_SMA_SEMANAS = 30               # Weinstein: media movil de 30 semanas.
N_RS_SEMANAS = 52                # Mansfield: SMA de 52 semanas de la RS.
K_PENDIENTE = 4                  # pendiente = cambio % de la SMA30 en 4 semanas (~1 mes).
UMBRAL_TENDENCIA_PCT = 0.75      # >= 0.75 % en 4 sem (~10 % anualizado) -> la media "sube"/"baja".
UMBRAL_PLANA_PCT = 0.25          # <= 0.25 % en 4 sem (~3 % anualizado) -> la media vuelve a "plana".
TOLERANCIA_RETROCESO_PCT = 3.0   # retroceso a traves de la media que no cambia la etapa 2/4 si la pendiente sigue.
SEMANAS_CONFIRMACION = 2         # semanas consecutivas de la misma candidata para cambiar de etapa.
K_RS_PENDIENTE = 4               # rs_pendiente = cambio (puntos) del Mansfield en 4 semanas.
K_PENDIENTE_LARGA = 13           # sin etapa previa, la pendiente de 13 semanas (~trimestre) decide 1 vs 3.
SEMANAS_CONFIANZA_PLENA = 8      # persistencia a partir de la cual la confianza no se penaliza.
ESCALA_DIST_PCT = 10.0           # distancia a la media (%) que satura el componente de precio de la confianza.
ESCALA_RS = 10.0                 # puntos de Mansfield que saturan el componente de RS de la confianza.

BENCHMARK_DEFECTO = "^GSPC"
BENCHMARK_ALTERNATIVO = "SPY"
BENCHMARK_MAX_EDAD_H = 12.0

NOMBRES_ETAPA = {1: "Etapa 1 - Base", 2: "Etapa 2 - Avance", 3: "Etapa 3 - Techo", 4: "Etapa 4 - Declive"}
NOMBRE_SIN_ETAPA = "Sin datos suficientes"
POLITICAS = ("weinstein", "evitar_declive", "sin_filtro")

PARAMS_DEFECTO = {
    "k_pendiente": K_PENDIENTE,
    "umbral_tendencia_pct": UMBRAL_TENDENCIA_PCT,
    "umbral_plana_pct": UMBRAL_PLANA_PCT,
    "tolerancia_retroceso_pct": TOLERANCIA_RETROCESO_PCT,
    "semanas_confirmacion": SEMANAS_CONFIRMACION,
    "k_rs_pendiente": K_RS_PENDIENTE,
    "k_pendiente_larga": K_PENDIENTE_LARGA,
}

COLUMNAS_ETAPAS = ["close", "sma30w", "pendiente_sma30w", "dist_sma30w_pct", "rs_mansfield", "rs_pendiente",
                   "etapa", "etapa_nombre", "confianza", "semanas_en_etapa"]


# --- Barras semanales cerradas ------------------------------------------------------------------------
def _diario(df: pd.DataFrame, fecha_corte=None) -> pd.DataFrame:
    """OHLCV diario normalizado (columnas en minusculas, indice naive por fecha, ordenado, sin duplicados)."""
    if df is None or len(df) == 0:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"], dtype=float)
    cols = {c.lower(): c for c in df.columns}
    if "close" not in cols:
        raise ValueError("el DataFrame diario necesita la columna Close")
    d = pd.DataFrame(index=df.index)
    d["close"] = pd.to_numeric(df[cols["close"]], errors="coerce")
    for k in ("open", "high", "low"):
        d[k] = pd.to_numeric(df[cols[k]], errors="coerce") if k in cols else d["close"]
    d["volume"] = pd.to_numeric(df[cols["volume"]], errors="coerce") if "volume" in cols else 0.0
    idx = pd.DatetimeIndex(d.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    d.index = idx.normalize()
    d = d[~d.index.duplicated(keep="last")].sort_index()
    d = d.dropna(subset=["close"])
    if fecha_corte is not None:
        d = d[d.index <= _ts(fecha_corte)]
    return d[["open", "high", "low", "close", "volume"]]


def _ts(x) -> pd.Timestamp:
    """Timestamp naive (sin zona horaria)."""
    t = pd.Timestamp(x)
    return t.tz_localize(None) if t.tzinfo is not None else t


def semanal(df_diario: pd.DataFrame, fecha_corte=None) -> pd.DataFrame:
    """Barras semanales CERRADAS (``W-FRI``) a partir de OHLCV diario.

    Columnas: ``open``, ``high``, ``low``, ``close``, ``volume``, ``fecha_ultimo_dia`` (ultimo dia con datos de la
    semana) y ``n_dias``. Indice = viernes de la semana (``semana``). La semana en curso se excluye mientras no este
    cerrada (regla en el docstring del modulo). ``fecha_corte``: fecha "hoy" point-in-time; los datos posteriores se
    descartan y cierra la semana cuyo viernes sea <= ``fecha_corte``."""
    d = _diario(df_diario, fecha_corte)
    vacio = pd.DataFrame(columns=["open", "high", "low", "close", "volume", "fecha_ultimo_dia", "n_dias"])
    vacio.index = pd.DatetimeIndex([], name="semana")
    if d.empty:
        return vacio
    d = d.assign(fecha=d.index)
    w = d.resample("W-FRI", label="right", closed="right").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum", "fecha": ["last", "count"]})
    w.columns = ["open", "high", "low", "close", "volume", "fecha_ultimo_dia", "n_dias"]
    w = w[w["n_dias"] > 0].copy()
    # Cerrada: su viernes <= corte (los datos ya estan truncados a <= corte, asi que cualquier semana con un dato
    # posterior a su viernes tambien cumple la condicion).
    corte = _ts(fecha_corte) if fecha_corte is not None else d.index[-1]
    w = w[w.index <= corte]
    w["n_dias"] = w["n_dias"].astype(int)
    w.index.name = "semana"
    return w


# --- Etapas de Weinstein --------------------------------------------------------------------------------
def _params(params: dict) -> dict:
    desconocidos = set(params) - set(PARAMS_DEFECTO)
    if desconocidos:
        raise TypeError(f"parametros desconocidos: {sorted(desconocidos)}; validos: {sorted(PARAMS_DEFECTO)}")
    p = dict(PARAMS_DEFECTO)
    p.update(params)
    if p["umbral_plana_pct"] > p["umbral_tendencia_pct"]:
        raise ValueError("umbral_plana_pct debe ser <= umbral_tendencia_pct")
    if int(p["semanas_confirmacion"]) < 1:
        raise ValueError("semanas_confirmacion debe ser >= 1")
    return p


def _tendencia_schmitt(pend: np.ndarray, entrada: float, salida: float) -> np.ndarray:
    """+1 / 0 / -1 con histeresis: entra en tendencia con |pend| >= entrada y vuelve a plana con |pend| <= salida."""
    out = np.full(pend.size, np.nan)
    estado = None
    for i, x in enumerate(pend):
        if np.isnan(x):
            estado = None
            continue
        if x >= entrada:
            estado = 1
        elif x <= -entrada:
            estado = -1
        elif abs(x) <= salida or estado is None:
            estado = 0
        elif (estado == 1 and x < 0) or (estado == -1 and x > 0):
            estado = 0  # cambio de signo dentro de la banda: la tendencia previa ya no existe
        out[i] = estado
    return out


def _candidata(prev, tend: int, dist: float, rs: float, pend_larga: float, tol: float) -> int:
    if tend == 1:
        if dist > 0:
            if rs > 0:
                return 2
            return 2 if prev == 2 else (3 if prev == 3 else 1)
        if prev == 2:
            return 2 if dist >= -tol else 3
        return 3 if prev == 3 else 1
    if tend == -1:
        if dist < 0:
            return 4
        if prev == 4:
            return 4 if dist <= tol else 1
        if prev in (2, 3):
            return 3
        return 1
    # media plana
    if prev in (4, 1):
        return 1
    if prev in (2, 3):
        return 3
    return 1 if (np.isnan(pend_larga) or pend_larga < 0) else 3


def _confianza(etapa: int, cand: int, pend: float, dist: float, rs: float, semanas: int, p: dict) -> float:
    def clip(x):
        return float(min(max(x, 0.0), 1.0))
    ut = p["umbral_tendencia_pct"]
    if etapa in (2, 4):
        s = 1.0 if etapa == 2 else -1.0
        comps = [clip(s * pend / (2.0 * ut)), clip(s * dist / ESCALA_DIST_PCT), clip(s * rs / ESCALA_RS)]
    else:
        comps = [clip(1.0 - abs(pend) / ut), clip(1.0 - abs(dist) / ESCALA_DIST_PCT)]
    base = float(np.mean(comps))
    pers = 0.5 + 0.5 * min(semanas / SEMANAS_CONFIANZA_PLENA, 1.0)
    conf = base * pers * (0.5 if cand != etapa else 1.0)
    return round(conf, 4)


def etapas_weinstein(df_diario: pd.DataFrame, df_benchmark: pd.DataFrame, n_sma: int = N_SMA_SEMANAS,
                     n_rs: int = N_RS_SEMANAS, fecha_corte=None, **params) -> pd.DataFrame:
    """Etapas de Weinstein por semana CERRADA (indice = viernes de la semana).

    Columnas del contrato: ``close``, ``sma30w``, ``pendiente_sma30w`` (cambio % de la SMA en ``k_pendiente``
    semanas), ``dist_sma30w_pct`` ((close / sma30w - 1) x 100), ``rs_mansfield`` ((RS / SMA(RS, n_rs) - 1) x 100 con
    RS = close / close_benchmark semanal), ``rs_pendiente`` (cambio en puntos del Mansfield en ``k_rs_pendiente``
    semanas), ``etapa`` (Int64 1-4, ``<NA>`` si datos insuficientes), ``etapa_nombre``, ``confianza`` (0-1) y
    ``semanas_en_etapa`` (Int64, incluye la semana actual). Columnas extra: ``motivo`` (por que la etapa es nula, o
    ""), ``etapa_candidata``, ``tendencia_sma`` (+1/0/-1), ``rs``, ``close_bench`` y ``fecha_ultimo_dia``.

    Todo es causal: la fila de la semana s solo depende de datos diarios <= viernes de s (ver tests de look-ahead).
    ``params``: ``k_pendiente``, ``umbral_tendencia_pct``, ``umbral_plana_pct``, ``tolerancia_retroceso_pct``,
    ``semanas_confirmacion``, ``k_rs_pendiente``, ``k_pendiente_larga``.
    """
    p = _params(params)
    if df_benchmark is None or len(df_benchmark) == 0:
        raise ValueError("etapas_weinstein necesita un benchmark (p. ej. benchmark_por_defecto())")
    corte = fecha_corte
    if corte is None and df_diario is not None and len(df_diario):
        corte = _diario(df_diario).index[-1]
    w = semanal(df_diario, corte)
    wb = semanal(df_benchmark, corte)
    out = pd.DataFrame(index=w.index)
    out["close"] = w["close"].astype(float)
    out["fecha_ultimo_dia"] = w["fecha_ultimo_dia"]
    bench = wb["close"].astype(float).reindex(w.index.union(wb.index)).ffill().reindex(w.index)
    out["close_bench"] = bench
    k = int(p["k_pendiente"])
    sma = out["close"].rolling(n_sma, min_periods=n_sma).mean()
    out["sma30w"] = sma
    out["pendiente_sma30w"] = (sma / sma.shift(k) - 1.0) * 100.0
    out["dist_sma30w_pct"] = (out["close"] / sma - 1.0) * 100.0
    rs = out["close"] / bench
    out["rs"] = rs
    out["rs_mansfield"] = (rs / rs.rolling(n_rs, min_periods=n_rs).mean() - 1.0) * 100.0
    out["rs_pendiente"] = out["rs_mansfield"] - out["rs_mansfield"].shift(int(p["k_rs_pendiente"]))
    kl = int(p["k_pendiente_larga"])
    pend_larga = ((sma / sma.shift(kl) - 1.0) * 100.0).to_numpy()

    pend = out["pendiente_sma30w"].to_numpy(dtype=float)
    dist = out["dist_sma30w_pct"].to_numpy(dtype=float)
    rsm = out["rs_mansfield"].to_numpy(dtype=float)
    tend = _tendencia_schmitt(pend, float(p["umbral_tendencia_pct"]), float(p["umbral_plana_pct"]))

    n = len(out)
    etapa = [None] * n
    cand_l = [None] * n
    semanas = [None] * n
    conf = [np.nan] * n
    motivo = [""] * n
    vigente, racha_cand, racha_n, sem = None, None, 0, 0
    confirmar = int(p["semanas_confirmacion"])
    tol = float(p["tolerancia_retroceso_pct"])
    for i in range(n):
        if np.isnan(sma.iat[i]):
            motivo[i] = f"menos de {n_sma} semanas cerradas: sin SMA de {n_sma} semanas"
        elif np.isnan(pend[i]):
            motivo[i] = f"menos de {n_sma + k} semanas: sin pendiente de la SMA{n_sma} a {k} semanas"
        elif np.isnan(rsm[i]):
            motivo[i] = (f"sin RS de Mansfield: requiere {n_rs} semanas de RS frente al benchmark"
                         if not np.isnan(bench.iat[i]) else "sin datos del benchmark para esta semana")
        if motivo[i]:
            vigente, racha_cand, racha_n, sem = None, None, 0, 0
            continue
        c = _candidata(vigente, int(tend[i]), dist[i], rsm[i], pend_larga[i], tol)
        cand_l[i] = c
        if vigente is None:
            vigente, sem, racha_cand, racha_n = c, 0, None, 0
        elif c == vigente:
            racha_cand, racha_n = None, 0
        else:
            racha_n = racha_n + 1 if c == racha_cand else 1
            racha_cand = c
            if racha_n >= confirmar:
                vigente, sem, racha_cand, racha_n = c, 0, None, 0
        sem += 1
        etapa[i], semanas[i] = vigente, sem
        conf[i] = _confianza(vigente, c, pend[i], dist[i], rsm[i], sem, p)

    out["etapa"] = pd.array(etapa, dtype="Int64")
    out["etapa_nombre"] = [NOMBRES_ETAPA[e] if e is not None else NOMBRE_SIN_ETAPA for e in etapa]
    out["confianza"] = np.asarray(conf, dtype=float)
    out["semanas_en_etapa"] = pd.array(semanas, dtype="Int64")
    out["motivo"] = motivo
    out["etapa_candidata"] = pd.array(cand_l, dtype="Int64")
    out["tendencia_sma"] = pd.array([None if np.isnan(x) else int(x) for x in tend], dtype="Int64")
    return out[COLUMNAS_ETAPAS + ["motivo", "etapa_candidata", "tendencia_sma", "rs", "close_bench",
                                  "fecha_ultimo_dia"]]


# --- Consultas point-in-time ------------------------------------------------------------------------------
def _f(x):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) or x is pd.NA else float(x)


def _i(x):
    return None if x is None or x is pd.NA or (isinstance(x, float) and np.isnan(x)) else int(x)


def _fila_a_dict(fila: pd.Series, semana) -> dict:
    etapa = _i(fila["etapa"])
    return {"etapa": etapa,
            "etapa_nombre": NOMBRES_ETAPA.get(etapa, NOMBRE_SIN_ETAPA),
            "rs_mansfield": _f(fila["rs_mansfield"]),
            "pendiente_sma30w": _f(fila["pendiente_sma30w"]),
            "dist_sma30w_pct": _f(fila["dist_sma30w_pct"]),
            "semanas_en_etapa": _i(fila["semanas_en_etapa"]),
            "confianza": _f(fila["confianza"]),
            "sma30w": _f(fila["sma30w"]),
            "fecha_semana": pd.Timestamp(semana),
            "motivo": fila.get("motivo", "") if etapa is None else "",
            "etapa_candidata": _i(fila.get("etapa_candidata"))}


def _sin_semana(motivo: str) -> dict:
    return {"etapa": None, "etapa_nombre": NOMBRE_SIN_ETAPA, "rs_mansfield": None, "pendiente_sma30w": None,
            "dist_sma30w_pct": None, "semanas_en_etapa": None, "confianza": None, "sma30w": None,
            "fecha_semana": None, "motivo": motivo, "etapa_candidata": None}


def etapa_en(etapas_df: pd.DataFrame, fecha, inclusive: bool = False) -> dict:
    """Etapa vigente en la fecha diaria ``fecha`` (point-in-time).

    Usa solo la ultima semana CERRADA estrictamente antes de ``fecha`` (viernes de la semana < fecha). Asi, un
    viernes usa la semana anterior (su propia semana cierra con su cierre: ``inclusive=True`` la admite si la decision
    se toma despues del cierre). Devuelve el mismo dict que ``regimen_actual`` sin ``descripcion``."""
    f = _ts(fecha)
    idx = etapas_df.index
    pos = idx.searchsorted(f, side="right" if inclusive else "left") - 1
    if pos < 0:
        return _sin_semana(f"no hay semanas cerradas antes de {f.date()}")
    return _fila_a_dict(etapas_df.iloc[pos], idx[pos])


def _describir(r: dict, nombre_bench: str = "el S&P 500") -> str:
    if r["etapa"] is None:
        return f"Sin datos suficientes para clasificar la etapa: {r.get('motivo') or 'historia insuficiente'}."
    e, d, pend, rs = r["etapa"], r["dist_sma30w_pct"], r["pendiente_sma30w"], r["rs_mansfield"]
    lado = "por encima" if d >= 0 else "por debajo"
    if abs(pend) <= UMBRAL_PLANA_PCT:
        media = f"que esta practicamente plana ({pend:+.1f} % en {K_PENDIENTE} semanas)"
    else:
        media = f"que {'sube' if pend > 0 else 'baja'} {abs(pend):.1f} % en {K_PENDIENTE} semanas"
    fuerza = "mejor" if rs > 0 else "peor"
    resumen = {1: "base: la caida se detuvo y el precio lateraliza; aun no hay tendencia alcista confirmada",
               2: "avance: tendencia alcista sana, la fase en la que Weinstein compra",
               3: "techo: la subida perdio impulso y el precio lateraliza; riesgo de que empiece una caida",
               4: "declive: tendencia bajista; Weinstein no compra en esta fase"}[e]
    sem = r["semanas_en_etapa"]
    txt = (f"Etapa {e} ({resumen}). El precio esta {abs(d):.1f} % {lado} de su media de 30 semanas, {media}, "
           f"y se comporta {fuerza} que {nombre_bench} (fuerza relativa de Mansfield {rs:+.1f}). "
           f"Lleva {sem} semana{'s' if sem != 1 else ''} en esta etapa.")
    cand = r.get("etapa_candidata")
    if cand is not None and cand != e:
        txt += (f" Atencion: esta semana las condiciones ya apuntan a la etapa {cand} "
                f"({NOMBRES_ETAPA[cand].split(' - ')[1].lower()}); el cambio se confirma si las condiciones "
                f"se mantienen en las proximas semanas.")
    return txt


def regimen_actual(df_diario: pd.DataFrame, df_benchmark: pd.DataFrame, fecha_corte=None,
                   excluir_sesion_en_curso: bool = True, **params) -> dict:
    """Regimen vigente segun la ultima semana cerrada.

    Devuelve ``{etapa, etapa_nombre, rs_mansfield, pendiente_sma30w, dist_sma30w_pct, semanas_en_etapa, confianza,
    sma30w, fecha_semana, descripcion}`` mas ``motivo`` (por que la etapa es nula; "" si no lo es) y
    ``etapa_candidata`` (la etapa que indican las condiciones de esa semana, antes de la histeresis).
    ``excluir_sesion_en_curso``: si el ultimo dato diario es de hoy (hora de Nueva York) y el mercado aun no cerro
    (antes de las 16:15), se descarta, para no tratar una barra intradia como cierre."""
    d = _diario(df_diario, fecha_corte)
    if excluir_sesion_en_curso and fecha_corte is None and not d.empty:
        d = _sin_sesion_en_curso(d)
    if d.empty:
        r = _sin_semana("sin datos diarios")
    else:
        et = etapas_weinstein(d, df_benchmark, fecha_corte=fecha_corte or d.index[-1], **params)
        r = _fila_a_dict(et.iloc[-1], et.index[-1]) if len(et) else _sin_semana("ninguna semana cerrada")
    r["descripcion"] = _describir(r)
    return r


def _sin_sesion_en_curso(d: pd.DataFrame) -> pd.DataFrame:
    try:
        ahora = pd.Timestamp.now(tz="America/New_York")
    except Exception:  # noqa: BLE001 - sin base de zonas horarias: no se descarta nada
        return d
    if d.index[-1] == ahora.tz_localize(None).normalize() and (ahora.hour, ahora.minute) < (16, 15):
        return d.iloc[:-1]
    return d


# --- Politicas de entrada (el auditor las compara; aqui no se elige ninguna) ---------------------------------
def entrada_permitida(etapa, rs_mansfield=None, politica: str = "weinstein") -> bool:
    """Si el regimen permite colocar una orden de compra segun ``politica``:

    * ``"weinstein"``: solo etapa 2, o etapa 1 "tardia" con RS de Mansfield > 0 (base que ya bate al mercado).
      Etapa nula -> False.
    * ``"evitar_declive"``: cualquier etapa salvo la 4 (etapa nula -> True: no hay evidencia de declive).
    * ``"sin_filtro"``: siempre True.
    """
    if politica not in POLITICAS:
        raise ValueError(f"politica desconocida: {politica!r}; opciones {POLITICAS}")
    if politica == "sin_filtro":
        return True
    e = _i(etapa) if not (isinstance(etapa, float) and np.isnan(etapa)) else None
    if politica == "evitar_declive":
        return e != 4
    if e == 2:
        return True
    rs = _f(rs_mansfield) if rs_mansfield is not None else None
    return bool(e == 1 and rs is not None and rs > 0)


# --- Benchmark por defecto (con cache local) ------------------------------------------------------------
_MEMO_BENCH: dict[str, tuple[float, pd.DataFrame]] = {}


def _ruta_cache_bench(ticker: str) -> str:
    from src.reporting import userdata
    limpio = "".join(ch for ch in ticker if ch.isalnum())
    return os.path.join(userdata.directorio_datos(), f"benchmark_{limpio}.csv")


def _leer_cache_bench(ruta: str):
    try:
        d = pd.read_csv(ruta, index_col=0, parse_dates=True)
        return d if len(d) else None
    except Exception:  # noqa: BLE001 - cache ilegible = sin cache
        return None


def _descargar_bench(ticker: str) -> pd.DataFrame:
    from src.data.market_data import descargar_historial  # lectura: no se modifica src/data
    _, df = descargar_historial(ticker, "max")
    return df


def benchmark_por_defecto(ticker: str = BENCHMARK_DEFECTO, usar_cache: bool = True, descargar=None,
                          max_edad_h: float = BENCHMARK_MAX_EDAD_H) -> pd.DataFrame:
    """OHLCV diario del benchmark (por defecto ^GSPC; si falla, SPY) con cache en memoria y en disco
    (``userdata.directorio_datos()/benchmark_<ticker>.csv``, TTL ``max_edad_h``). Si la descarga falla se usa el cache
    aunque este vencido (con aviso). ``descargar(ticker) -> DataFrame`` permite inyectar la fuente (tests sin red)."""
    descargar = descargar or _descargar_bench
    ahora = time.time()
    if usar_cache and ticker in _MEMO_BENCH and ahora - _MEMO_BENCH[ticker][0] < max_edad_h * 3600:
        return _MEMO_BENCH[ticker][1].copy()
    ruta = _ruta_cache_bench(ticker)
    if usar_cache and os.path.exists(ruta) and ahora - os.path.getmtime(ruta) < max_edad_h * 3600:
        d = _leer_cache_bench(ruta)
        if d is not None:
            _MEMO_BENCH[ticker] = (ahora, d)
            return d.copy()
    errores = []
    for tk in [ticker] + ([BENCHMARK_ALTERNATIVO] if ticker == BENCHMARK_DEFECTO else []):
        try:
            df = descargar(tk)
            if df is None or len(df) == 0:
                raise RuntimeError("descarga vacia")
            d = _diario(df).rename(columns=str.capitalize)
            if usar_cache:
                try:
                    os.makedirs(os.path.dirname(ruta), exist_ok=True)
                    d.to_csv(ruta)
                except OSError:
                    pass
                _MEMO_BENCH[ticker] = (ahora, d)
            if tk != ticker:
                warnings.warn(f"benchmark {ticker} no disponible; usando {tk}")
            return d.copy()
        except Exception as e:  # noqa: BLE001
            errores.append(f"{tk}: {e}")
    if os.path.exists(ruta):
        d = _leer_cache_bench(ruta)
        if d is not None:
            warnings.warn(f"benchmark sin conexion ({'; '.join(errores)}); usando cache vencido {ruta}")
            return d.copy()
    raise RuntimeError(f"no se pudo obtener el benchmark: {'; '.join(errores)}")
