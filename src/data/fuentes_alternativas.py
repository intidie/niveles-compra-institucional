"""Fuentes abiertas de respaldo/complemento, sin clave: tasa libre de riesgo, FX y CIK predecesores en la SEC.

Todas se probaron el 2026-12-22 y son opcionales: ante cualquier fallo devuelven None/{} y el llamador sigue como sin ellas.
* Rf: Tesoro de EE. UU. (curva diaria, 10 anios) y, si no responde, FRED ``DGS10`` (el mismo dato con mas rezago), cuando falla ^TNX.
* FX: Frankfurter v2 (tipos de bancos centrales, incluye TWD) si falla yfinance.
* SEC: emisores que cambiaron de CIK al reorganizarse; su historia XBRL anterior esta en el CIK antiguo (``CIK_PREDECESOR``).
Las peticiones no llevan ningun dato del usuario (User-Agent generico); la SEC se consulta solo via edgartools."""
from __future__ import annotations

import csv
import io
import json
import math
import urllib.request
from datetime import date, timedelta
from typing import Any

from src.reporting import cache_local

TIMEOUT_S = 6.0
UA = {"User-Agent": "niveles-screener/1.0", "Accept": "*/*"}        # FRED deja colgada la peticion sin version ni Accept
URL_TESORO = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{anio}/all"
              "?type=daily_treasury_yield_curve&field_tdr_date_value={anio}&page&_format=csv")
URL_FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10&cosd={desde}"
URL_FX = "https://api.frankfurter.dev/v2/rates?base={base}&quotes={cot}"

# CIK anterior del mismo negocio (sucesor por reorganizacion, 1 accion nueva = 1 antigua). Verificado en EDGAR el 2026-12-22.
CIK_PREDECESOR = {"SYY": 96021, "DIS": 1001039, "CI": 701221, "MRVL": 1058057}

_ORIGEN: dict[str, str] = {}


# --- Trazabilidad -----------------------------------------------------------------------------------------------------------------
def anotar_origen(clave: str, fuente: str) -> None:
    """Recuerda de que fuente salio un dato cacheado (memoria y, en local, disco)."""
    _ORIGEN[clave] = fuente
    cache_local.guardar("origen:" + clave, fuente, "rf")


def origen(clave: str, defecto: str, disco: bool = True) -> str:
    """``disco=False`` en el modo nube o con datos inyectados: ni siquiera se abre el cache en disco."""
    return _ORIGEN.get(clave) or (cache_local.obtener("origen:" + clave) if disco else None) or defecto


def _get(url: str) -> str:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=TIMEOUT_S) as r:
        return r.read(2_000_000).decode("utf-8", "replace")


# --- Tasa libre de riesgo y FX -----------------------------------------------------------------------------------------------------
def rf_tesoro(get: Any = None) -> float | None:
    """Ultimo rendimiento a 10 anios del Tesoro en puntos porcentuales (la primera fila del csv es la mas reciente)."""
    for anio in (date.today().year, date.today().year - 1):          # los primeros dias de enero el csv del anio esta vacio
        try:
            for f in csv.DictReader(io.StringIO((get or _get)(URL_TESORO.format(anio=anio)))):
                if f.get("10 Yr"):
                    return float(f["10 Yr"])
        except Exception:  # noqa: BLE001
            return None
    return None


def rf_fred(get: Any = None) -> float | None:
    """Ultimo DGS10 de FRED en puntos porcentuales. Los festivos vienen vacios."""
    try:
        filas = list(csv.reader(io.StringIO((get or _get)(URL_FRED.format(desde=date.today() - timedelta(days=21))))))
        return next((float(f[1]) for f in reversed(filas[1:]) if len(f) >= 2 and f[1] not in ("", ".")), None)
    except Exception:  # noqa: BLE001
        return None


def rf_alternativa() -> tuple[float | None, str | None]:
    """(rendimiento a 10 anios en puntos porcentuales, fuente)."""
    for f, nombre in ((rf_tesoro, "Tesoro de EE. UU. (10 años)"), (rf_fred, "FRED DGS10")):
        v = f()
        if v is not None:
            return v, nombre
    return None, None


def fx_frankfurter(base: str, cot: str, get: Any = None) -> float | None:
    """Unidades de ``cot`` por 1 de ``base``. Solo codigos ISO en mayusculas (GBp, ZAc... no son monedas)."""
    if not all(len(m) == 3 and m.isalpha() and m.isupper() for m in (base, cot)):
        return None
    try:
        d = json.loads((get or _get)(URL_FX.format(base=base, cot=cot)))
        v = next(float(x["rate"]) for x in d if x.get("base") == base and x.get("quote") == cot)
        return v if v > 0 and math.isfinite(v) else None
    except Exception:  # noqa: BLE001
        return None
