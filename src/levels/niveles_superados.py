"""Niveles superados: zonas de compra que el precio ya atraveso a la baja (hoy quedan en o sobre el precio actual).

Son INFORMATIVOS: no entran en el ranking, los scores, el reparto de capital ni las metricas del backtest (que solo
evalua el rango primario activo bajo el precio). Dos fuentes, ambas estructura acumulada (Regla de Invarianza):

1. **Mismo metodo de anclas** (``niveles_superados_pit``): las anclas de ``backtest_ranges.anclas_pit`` (Volume Profile
   POC/VAL/VAH/HVN, Steidlmayer/Dalton; AVWAP multi-ciclo, Shannon; swing lows semanales; bandas log-reg) se agrupan
   con ``backtest_ranges.clusters_banda`` (mismas reglas de estrechado, banda y ancho) en la banda
   [precio x (1 - DIST_MIN), precio x (1 + DIST_MAX)]. Un cluster solo es "superado" si el precio estuvo por encima
   (cierre > r_sup) y despues cerro por debajo de r_inf: ``fecha_cruce`` es ese primer cierre bajo r_inf. Los Order
   Blocks no aparecen: ``order_blocks_semanales`` ya descarta los mitigados (perforados).
2. **Historial de calculos** (``superadas_desde_historial``): zonas guardadas en calculos anteriores del ticker
   (``src/reporting/historial.py``, API publica ``listar``) que, despues de la fecha de ese calculo, el precio cerro
   por debajo de su r_inf y que hoy no quedan por debajo del precio (precio actual <= r_sup).

Trazabilidad: cada nivel conserva ``familias``/``tipos`` (fuente 1) o el id y fecha del calculo de origen (fuente 2).
"""
from __future__ import annotations

import math

import pandas as pd

MAX_SUPERADAS = 4          # mismo tope que las zonas activas (main.MAX_ZONAS)
MAX_SUPERADAS_HISTORIAL = 4


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _cierres(df: pd.DataFrame | None) -> pd.Series | None:
    if df is None or not isinstance(df, pd.DataFrame) or df.empty or "Close" not in df.columns:
        return None
    c = pd.to_numeric(df["Close"], errors="coerce").dropna()
    if getattr(c.index, "tz", None) is not None:
        c.index = c.index.tz_localize(None)
    return c.sort_index()


def fecha_cruce(df: pd.DataFrame | None, r_inf: float, r_sup: float, desde=None) -> str | None:
    """Fecha (YYYY-MM-DD) en que el precio atraveso la zona a la baja, o None si no la atraveso.

    Sin ``desde``: el primer cierre < ``r_inf`` posterior al ultimo cierre > ``r_sup`` (la zona estuvo por debajo del
    precio y fue perforada). Con ``desde`` (fecha del calculo que la propuso): el primer cierre < ``r_inf`` posterior
    a esa fecha. Solo cierres diarios (no el minimo intradia): un pinchazo que recupera la zona no la da por superada."""
    c = _cierres(df)
    if c is None or not len(c):
        return None
    if desde is not None:
        try:
            t = pd.Timestamp(desde)
            t = t.tz_localize(None) if t.tzinfo is not None else t
        except (TypeError, ValueError):
            return None
        c = c[c.index.normalize() > t.normalize()]
    else:
        arriba = (c > r_sup).to_numpy()
        if not arriba.any():
            return None
        j = int(arriba.nonzero()[0][-1])
        c = c.iloc[j + 1:]
    bajo = (c < r_inf).to_numpy()
    if not bajo.any():
        return None
    return str(c.index[int(bajo.nonzero()[0][0])].date())


def niveles_superados_pit(anclas: list[dict], px: float, atr: float, df: pd.DataFrame,
                          params=None, max_n: int = MAX_SUPERADAS) -> list[dict]:
    """Clusters de anclas en la banda sobre el precio que el precio ya atraveso (fuente 1). Orden de relevancia igual
    que las zonas activas (mas familias, mas anclas, mas cercano) y como maximo ``max_n``; devuelve los clusters de
    ``clusters_banda`` con ``fecha_cruce`` anadida."""
    from src.validation import backtest_ranges as br
    if not anclas or not px or px <= 0 or not atr or atr <= 0:
        return []
    cl = br.clusters_banda(anclas, px, atr, px * (1 - br.DIST_MIN), px * (1 + br.DIST_MAX), params)
    out = []
    for c in cl:
        f = fecha_cruce(df, c["lo"], c["hi"])
        if f is not None:
            out.append({**c, "fecha_cruce": f})
    out.sort(key=lambda c: (-c["n_familias"], -c["n_anclas"], c["lo"] - px))
    return out[:max_n]


def zona_superada(c: dict, precio: float, n: int) -> dict:
    """Cluster superado -> dict de zona informativa (mismas claves que ``res["zonas"]`` mas ``superada``)."""
    from src.reporting.charts import dist_a_r_sup_pct
    return {"nivel": n, "r_inf": float(c["lo"]), "r_sup": float(c["hi"]), "p_centro": (c["lo"] + c["hi"]) / 2,
            "dist_pct": dist_a_r_sup_pct(c["hi"], precio), "n_familias": c["n_familias"], "n_anclas": c["n_anclas"],
            "familias": list(c["familias"]), "tipos": list(c["tipos"]), "fuente": "+".join(c["tipos"]),
            "superada": True, "origen": "anclas", "fecha_cruce": c.get("fecha_cruce")}


def _solapa(a_lo: float, a_hi: float, b_lo: float, b_hi: float) -> bool:
    return a_lo <= b_hi and b_lo <= a_hi


def superadas_desde_historial(resumenes: list[dict] | None, df: pd.DataFrame | None, precio: float | None,
                              excluir: list[dict] | None = None, calculo_actual: str | None = None,
                              max_n: int = MAX_SUPERADAS_HISTORIAL) -> list[dict]:
    """Zonas de calculos guardados del ticker que el precio cerro por debajo de su r_inf DESPUES de ese calculo y que
    hoy no quedan bajo el precio (precio <= r_sup). ``resumenes`` = ``Almacen.listar(ticker)`` (mas reciente primero).
    Se omiten las que solapan una zona de ``excluir`` (activas y superadas por anclas) o una ya elegida (gana el
    calculo mas reciente) y el calculo ``calculo_actual``."""
    from src.reporting.charts import dist_a_r_sup_pct
    px = _num(precio)
    if not resumenes or px is None or px <= 0 or _cierres(df) is None:
        return []
    tomadas = [(float(z["r_inf"]), float(z["r_sup"])) for z in excluir or []
               if _num(z.get("r_inf")) is not None and _num(z.get("r_sup")) is not None]
    out: list[dict] = []
    for r in resumenes:
        if not isinstance(r, dict) or (calculo_actual and r.get("id") == calculo_actual):
            continue
        cuando = r.get("fecha_ultimo_cierre") or r.get("calculado_en")
        if not cuando:
            continue
        for z in r.get("zonas") or []:
            lo, hi = _num(z.get("r_inf")), _num(z.get("r_sup"))
            if lo is None or hi is None or hi < lo or px > hi:
                continue
            if any(_solapa(lo, hi, a, b) for a, b in tomadas):
                continue
            f = fecha_cruce(df, lo, hi, desde=cuando)
            if f is None:
                continue
            tomadas.append((lo, hi))
            fams = [str(x) for x in z.get("familias") or []]
            out.append({"nivel": 0, "r_inf": lo, "r_sup": hi, "p_centro": (lo + hi) / 2,
                        "dist_pct": dist_a_r_sup_pct(hi, px), "n_familias": len(fams), "n_anclas": None,
                        "familias": fams, "tipos": [], "fuente": f"historial N{z.get('nivel', '?')}",
                        "superada": True, "origen": "historial", "fecha_cruce": f,
                        "calculo_id": r.get("id"), "calculado_en": str(r.get("calculado_en") or "")[:10]})
            if len(out) >= max_n:
                return out
    return out


def numerar(superadas: list[dict]) -> list[dict]:
    """Copias ordenadas de arriba (mas cercana al precio) hacia lejos, numeradas S1..Sk."""
    out = [dict(z) for z in superadas]
    out.sort(key=lambda z: float(z["r_inf"]))
    for i, z in enumerate(out, 1):
        z["nivel"] = i
    return out
