"""Pisos de valoracion: percentiles historicos propios (P/E, EV/FCF), DCF conservador y bandas log-regresion.

Referencias metodologicas
-------------------------
* Percentiles historicos propios: se compara el multiplo actual con la distribucion de la propia empresa
  (P10/P25/P40), cruzando precios historicos con EPS/FCF de XBRL (SEC EDGAR, fuente primaria).
  Base conceptual: Graham & Dodd, *Security Analysis*; Damodaran, *Investment Valuation* (multiplos relativos).
* DCF conservador: Benjamin Graham (*The Intelligent Investor*, margen de seguridad) y Aswath Damodaran
  (*The Dark Side of Valuation*, *Investment Valuation*): FCF a 5 anios, tasa de descuento 10 %,
  crecimiento con tope que decae linealmente hasta el crecimiento terminal, valor terminal de Gordon.
* Bandas de regresion logaritmica: ajuste ln(precio) = a + b*t (tendencia exponencial de largo plazo) y
  bandas a -1.5 / -2.0 desviaciones estandar de los residuos (log-regression channel; ver tambien
  Benoit Mandelbrot sobre escalado logaritmico de precios).

Fuentes y fallbacks (documentados)
----------------------------------
* EPS / OCF / CapEx / acciones / caja / deuda: ``Company.get_facts()`` (XBRL companyfacts) de edgartools.
* Si EDGAR falla o no devuelve EPS: fallback a ``ticker.quarterly_income_stmt`` de yfinance (solo ~5 trimestres:
  los percentiles quedan marcados como ``fuente = 'yfinance'``). Sin historial suficiente se omite el multiplo.
* Split-adjustment: los EPS XBRL antiguos pueden estar en base pre-split; se ajustan con ``ticker.splits``
  para los splits posteriores a la ultima presentacion que contiene el dato.
"""
from __future__ import annotations

import threading
import time
import warnings

import numpy as np
import pandas as pd

# --- Parametros ---------------------------------------------------------------------------------
PERCENTILES = (10, 25, 40)          # Requisito: P10, P25, P40.
PE_MIN, PE_MAX = 3.0, 150.0         # Recorte de outliers (misma convencion que el legado).
MIN_OBS_MULTIPLO = 252              # >= 1 anio de sesiones para estimar percentiles.
REZAGO_PUBLICACION_DIAS = 45        # 10-Q large accelerated filer: 40 d; 10-K: 60 d. Evita look-ahead.
TASA_DESCUENTO = 0.10               # Requisito: 10 %.
CRECIMIENTO_TOPE = 0.10             # Tope de crecimiento FCF anual inicial (conservador).
CRECIMIENTO_HAIRCUT = 0.5           # Se proyecta solo la mitad del CAGR historico observado.
CRECIMIENTO_TERMINAL = 0.025        # < crecimiento nominal del PIB de largo plazo.
HORIZONTE_DCF = 5                   # Requisito: 5 anios.
MARGENES_SEGURIDAD = (0.20, 0.30)   # Requisito: 20 % y 30 %.
BANDAS_SD = (1.5, 2.0)              # Requisito: -1.5 SD y -2.0 SD.


# --- Utilidades XBRL ----------------------------------------------------------------------------
_COLS_FACTS = ["concept", "label", "value", "numeric_value", "unit", "period_type", "period_start", "period_end",
               "fiscal_year", "fiscal_period"]
TOL_INICIO_DIAS = 5  # calendarios 52/53 semanas: el mismo periodo se reporta con inicio distinto en +-1-2 dias


def _orden_presentacion(f: pd.DataFrame) -> pd.Series:
    """Fecha de presentacion de cada fila: ``filed`` (filing_date de EDGAR) si existe; si falta, ``ref_filing``."""
    ref = f["ref_filing"] if "ref_filing" in f.columns else pd.Series(pd.NaT, index=f.index)
    if "filed" in f.columns:
        return pd.to_datetime(f["filed"], errors="coerce").fillna(ref)
    return ref


def _inicio_canonico(inicio: pd.Series) -> pd.Series:
    """Agrupa fechas de inicio que difieren <= TOL_INICIO_DIAS (mismo periodo reportado en filings distintos,
    p. ej. KO 2010-07-02 vs 2010-07-03) bajo la menor de ellas. Los inicios de trimestres/YTD distintos distan
    >= ~90 dias, asi que nunca se fusionan periodos diferentes. NaT (instantaneos) se conserva."""
    ini = pd.to_datetime(inicio)
    u = pd.Series(sorted(ini.dropna().unique()))
    if u.empty:
        return ini
    canon = u.where(u.diff().dt.days.fillna(np.inf) > TOL_INICIO_DIAS).ffill()
    return ini.map(dict(zip(u, canon)))


def _dedup_periodo(f: pd.DataFrame, por_inicio: bool = True) -> pd.DataFrame:
    """Una fila por periodo: conserva la observacion de la presentacion mas reciente (reexpresion vigente).

    ``por_inicio=True`` -> clave (inicio canonico, period_end) (conserva Q1/H1/9M/FY que comparten fin de ano).
    ``por_inicio=False`` -> clave period_end (series puntuales/trimestrales indexadas por fecha)."""
    if f.empty:
        return f
    f = f.copy()
    f["_orden"] = _orden_presentacion(f)
    f["_ini"] = _inicio_canonico(f["period_start"]) if "period_start" in f.columns else pd.NaT
    claves = ["_ini", "period_end"] if por_inicio else ["period_end"]
    f = f.sort_values(["period_end", "_orden"], kind="stable", na_position="first")
    return f.drop_duplicates(claves, keep="last").drop(columns="_orden")


def _a_serie(f: pd.DataFrame, col: str = "numeric_value") -> pd.Series:
    """Serie indexada por period_end con indice unico y ordenado (reexpresion mas reciente)."""
    if f is None or len(f) == 0:
        return pd.Series(dtype=float)
    u = _dedup_periodo(f, por_inicio=False)
    return pd.Series(u[col].values, index=pd.DatetimeIndex(u["period_end"].values)).sort_index()


def _unica(s: pd.Series) -> pd.Series:
    """Indice unico y ordenado (conserva la ultima observacion por fecha) antes de cualquier reindex."""
    s = s[~s.index.duplicated(keep="last")] if s.index.has_duplicates else s
    return s.sort_index()


# Memo de facts por ticker DENTRO de un analisis: ``calcular_pisos_valoracion`` y ``fair_value.extraer_entradas`` piden
# los mismos companyfacts con segundos de diferencia. La primera llamada guarda una copia; la siguiente del mismo ticker
# (antes de ``TTL_MEMO_FACTS_S``) se la lleva (se retira del memo: no queda memoria retenida tras el analisis). Mismos
# datos que una segunda descarga inmediata; los errores no se memorizan. ``vaciar_memo_facts()`` lo vacia.
TTL_MEMO_FACTS_S = 120.0
MAX_MEMO_FACTS = 2
_memo_facts: dict[str, tuple[float, pd.DataFrame]] = {}
_lock_memo_facts = threading.Lock()


def vaciar_memo_facts() -> None:
    with _lock_memo_facts:
        _memo_facts.clear()


def _facts(ticker_symbol: str) -> pd.DataFrame:
    """companyfacts XBRL de ``ticker_symbol`` como DataFrame (ver ``_facts_edgar``), con el memo de un analisis."""
    clave = str(ticker_symbol or "").strip().upper()
    ahora = time.monotonic()
    with _lock_memo_facts:
        for k in [k for k, (t, _) in _memo_facts.items() if ahora - t > TTL_MEMO_FACTS_S]:
            del _memo_facts[k]
        previo = _memo_facts.pop(clave, None)
    if previo is not None:
        return previo[1]
    df = _facts_edgar(ticker_symbol)
    with _lock_memo_facts:
        _memo_facts[clave] = (time.monotonic(), df.copy(deep=True))
        while len(_memo_facts) > MAX_MEMO_FACTS:
            _memo_facts.pop(next(iter(_memo_facts)))
    return df


def _facts_edgar(ticker_symbol: str) -> pd.DataFrame:
    from src.data.fuentes_alternativas import CIK_PREDECESOR
    from src.data.sec_edgar import _asegurar_identidad
    from edgar import Company
    _asegurar_identidad()
    df = _tabla_facts(Company(ticker_symbol))
    cik0 = CIK_PREDECESOR.get(str(ticker_symbol).upper())
    if cik0:                    # reorganizacion con CIK nuevo (p. ej. SYY 2026): la historia XBRL anterior esta en el CIK antiguo
        try:
            df = pd.concat([_tabla_facts(Company(cik0)), df], ignore_index=True)
        except Exception:  # noqa: BLE001  (el complemento es opcional)
            pass
    # Referencia de fecha de presentacion: fin del periodo principal del mismo (fiscal_year, fiscal_period).
    df["ref_filing"] = df.groupby(["fiscal_year", "fiscal_period"])["period_end"].transform("max")
    return df


def _tabla_facts(compania) -> pd.DataFrame:
    ef = compania.get_facts()
    try:  # filing_date = fecha real de presentacion (misma cantidad de filas; solo agrega columnas)
        df = ef.to_pandas(include_metadata=True, columns=_COLS_FACTS + ["filing_date", "form_type"])
    except Exception:  # noqa: BLE001  (version de edgartools sin metadata: se cae a ref_filing)
        df = ef.to_pandas()
    for c in ("period_start", "period_end"):
        df[c] = pd.to_datetime(df[c])
    if "filing_date" in df.columns:
        df["filed"] = pd.to_datetime(df["filing_date"], errors="coerce")
    df["numeric_value"] = pd.to_numeric(df["numeric_value"], errors="coerce")
    df["dur"] = (df["period_end"] - df["period_start"]).dt.days
    return df


def _factor_split(splits: pd.Series | None, desde: pd.Timestamp) -> float:
    """Producto de factores de split ocurridos despues de ``desde``."""
    if splits is None or len(splits) == 0:
        return 1.0
    s = splits.copy()
    if getattr(s.index, "tz", None) is not None:
        s.index = s.index.tz_localize(None)
    return float(s[s.index > desde].prod()) if (s.index > desde).any() else 1.0


def _serie_concepto(facts, concept, tipo, splits=None, ajusta_split=False, as_of=None):
    """Filas deduplicadas (ultima presentacion) del concepto; opcionalmente ajustadas por splits.

    ``as_of``: si se indica y existe ``filed``, se descartan presentaciones posteriores (sin look-ahead)."""
    f = facts[(facts["concept"] == concept) & (facts["period_type"] == tipo)].dropna(subset=["numeric_value"])
    if as_of is not None and "filed" in f.columns:
        f = f[f["filed"].isna() | (f["filed"] <= pd.Timestamp(as_of))]
    if f.empty:
        return f
    f = _dedup_periodo(f, por_inicio=True)
    if ajusta_split:
        fac = f["ref_filing"].apply(lambda t: _factor_split(splits, t + pd.Timedelta(days=REZAGO_PUBLICACION_DIAS)))
        f["numeric_value"] = f["numeric_value"] / fac
    return f.sort_values("period_end", kind="stable")


def _flujo_trimestral(facts, concept, splits=None, ajusta_split=False) -> pd.Series:
    """Flujo trimestral aislado (index=period_end). Los XBRL de 10-Q/10-K reportan YTD acumulado:
    se diferencian periodos con el mismo ``period_start`` (Q1, H1, 9M, FY) para obtener Q1..Q4."""
    f = _serie_concepto(facts, concept, "duration", splits, ajusta_split)
    f = f[f["dur"] <= 380]
    if f.empty:
        return pd.Series(dtype=float)
    q = {}
    for _, g in f.groupby(f["_ini"].fillna(f["period_start"])):  # inicio canonico (+-1-2 d entre filings)
        g = g.sort_values("period_end", kind="stable")
        prev = 0.0
        for _, r in g.iterrows():
            if r["dur"] <= 110:
                q[r["period_end"]] = r["numeric_value"]
            else:
                q.setdefault(r["period_end"], r["numeric_value"] - prev)
            prev = r["numeric_value"]
    # Los trimestres aislados prevalecen: se re-escriben con el valor standalone si existe.
    for _, r in f[f["dur"] <= 110].iterrows():
        q[r["period_end"]] = r["numeric_value"]
    return _unica(pd.Series(q, dtype=float))


def _ttm_diario(q: pd.Series, idx: pd.DatetimeIndex) -> pd.Series:
    """TTM = suma 4 trimestres, disponible REZAGO dias despues del cierre del periodo, ffill diario."""
    ttm = _unica(q).rolling(4).sum().dropna()
    ttm.index = ttm.index + pd.Timedelta(days=REZAGO_PUBLICACION_DIAS)
    return ttm.reindex(ttm.index.union(idx)).ffill().reindex(idx)


def _puntual_diario(s: pd.Series, idx: pd.DatetimeIndex) -> pd.Series:
    s = _unica(s).copy()
    s.index = s.index + pd.Timedelta(days=REZAGO_PUBLICACION_DIAS)
    return s.reindex(s.index.union(idx)).ffill().reindex(idx)


def _percentiles(serie: pd.Series) -> dict:
    return {f"P{p}": float(np.percentile(serie, p)) for p in PERCENTILES} | {"P50": float(np.percentile(serie, 50))}


def _primer_concepto(facts, conceptos, tipo, **kw):
    for c in conceptos:
        s = _serie_concepto(facts, c, tipo, **kw)
        if not s.empty:
            return c, s
    return None, pd.DataFrame()


# --- P/E historico propio ------------------------------------------------------------------------
def pe_historico(ticker_symbol, ticker_obj, df, facts=None) -> dict | None:
    """P/E diario = Close / EPS diluido TTM (XBRL). Percentiles P10/P25/P40 y pisos = EPS_TTM * Pxx."""
    d = df.copy()
    if getattr(d.index, "tz", None) is not None:
        d.index = d.index.tz_localize(None)
    splits = getattr(ticker_obj, "splits", None)
    fuente, eps_q = "SEC EDGAR XBRL (EarningsPerShareDiluted)", pd.Series(dtype=float)
    try:
        facts = facts if facts is not None else _facts(ticker_symbol)
        eps_q = _flujo_trimestral(facts, "us-gaap:EarningsPerShareDiluted", splits, True)
    except Exception as e:  # noqa: BLE001
        warnings.warn(f"EDGAR EPS fallo ({e}); fallback yfinance")
    if len(eps_q) < 8:
        try:
            q = ticker_obj.quarterly_income_stmt
            fila = next(r for r in ("Diluted EPS", "Basic EPS") if r in q.index)
            eps_q = pd.to_numeric(q.loc[fila], errors="coerce").dropna()
            eps_q.index = pd.to_datetime(eps_q.index).tz_localize(None)
            eps_q = _unica(eps_q)
            fuente = "FALLBACK yfinance quarterly_income_stmt"
        except Exception:  # noqa: BLE001
            return None
    ttm_d = _ttm_diario(eps_q, d.index)
    pe = (d["Close"] / ttm_d)
    pe = pe[(ttm_d > 0) & (pe > PE_MIN) & (pe < PE_MAX)].dropna()
    ttm_actual = float(eps_q.tail(4).sum())
    if len(pe) < MIN_OBS_MULTIPLO or ttm_actual <= 0:
        return None
    pcts = _percentiles(pe)
    return {"fuente": fuente, "eps_ttm": ttm_actual, "n_obs": int(len(pe)),
            "desde": str(pe.index[0].date()), "pe_actual": float(d["Close"].iloc[-1] / ttm_actual),
            "percentiles": pcts,
            "pisos": {k: ttm_actual * v for k, v in pcts.items() if k != "P50"}}


# --- EV/FCF historico ----------------------------------------------------------------------------
class _SinDato(Exception):
    """Insumo XBRL ausente (p. ej. emisor 20-F/IFRS sin acciones diluidas trimestrales): se omite sin aviso."""


def ev_fcf_historico(ticker_symbol, ticker_obj, df, facts=None) -> dict | None:
    """EV/FCF diario = (Close*acciones_diluidas + deuda - caja) / FCF_TTM, con FCF = OCF - CapEx (XBRL).

    EV_piso(Pxx) = multiplo_Pxx * FCF_TTM -> precio = (EV_piso - deuda + caja) / acciones_actuales.
    Devuelve None si falta algun insumo (no se inventa)."""
    d = df.copy()
    if getattr(d.index, "tz", None) is not None:
        d.index = d.index.tz_localize(None)
    splits = getattr(ticker_obj, "splits", None)
    try:
        facts = facts if facts is not None else _facts(ticker_symbol)
        ocf = _flujo_trimestral(facts, "us-gaap:NetCashProvidedByUsedInOperatingActivities")
        capex = _flujo_trimestral(facts, "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment")
        fcf_q = (ocf - capex.reindex(ocf.index).fillna(0.0)).dropna()
        _, sh = _primer_concepto(facts, ["us-gaap:WeightedAverageNumberOfDilutedSharesOutstanding"],
                                 "duration", splits=splits, ajusta_split=False)
        # Causa raiz del "__rmul__ ... DatetimeArray": sin acciones trimestrales ``sh`` queda vacio y
        # ``Series.apply`` sobre un Series vacio de fechas devuelve dtype datetime64 -> ``float * datetime64``.
        if sh.empty or "dur" not in sh.columns:
            raise _SinDato("sin acciones diluidas XBRL")
        sh = sh[sh["dur"] <= 110]
        if sh.empty:
            raise _SinDato("sin acciones diluidas trimestrales (solo anuales/YTD)")
        fac = pd.Series([_factor_split(splits, t + pd.Timedelta(days=REZAGO_PUBLICACION_DIAS))
                         for t in sh["ref_filing"]], index=sh.index, dtype=float)
        sh_q = _a_serie(sh.assign(numeric_value=sh["numeric_value"] * fac))
        cajas = []
        for c in ("us-gaap:CashAndCashEquivalentsAtCarryingValue", "us-gaap:MarketableSecuritiesCurrent",
                  "us-gaap:ShortTermInvestments"):
            s = _serie_concepto(facts, c, "instant")
            if not s.empty:
                cajas.append(_a_serie(s))
        _, deuda_df = _primer_concepto(facts, ["us-gaap:LongTermDebt", "us-gaap:LongTermDebtNoncurrent"], "instant")
        if len(fcf_q) < 8 or sh_q.empty or not cajas:
            return None
        caja = pd.concat(cajas, axis=1).ffill().sum(axis=1)
        deuda = _a_serie(deuda_df) if not deuda_df.empty else pd.Series(0.0, index=caja.index)
    except _SinDato:
        return None
    except Exception as e:  # noqa: BLE001
        warnings.warn(f"EV/FCF no disponible: {e}")
        return None
    fcf_d = _ttm_diario(fcf_q, d.index)
    sh_d = _puntual_diario(sh_q.sort_index(), d.index)
    caja_d, deuda_d = _puntual_diario(caja, d.index), _puntual_diario(deuda, d.index).fillna(0.0)
    ev = d["Close"] * sh_d + deuda_d - caja_d
    m = (ev / fcf_d)
    m = m[(fcf_d > 0) & (ev > 0) & (m > 0) & (m < 300)].dropna()
    if len(m) < MIN_OBS_MULTIPLO:
        return None
    fcf_act, sh_act = float(fcf_q.tail(4).sum()), float(sh_q.sort_index().iloc[-1])
    caja_act, deuda_act = float(caja.iloc[-1]), float(deuda.iloc[-1])
    pcts = _percentiles(m)
    pisos = {k: (v * fcf_act - deuda_act + caja_act) / sh_act for k, v in pcts.items() if k != "P50"}
    return {"fuente": "SEC EDGAR XBRL (OCF - CapEx)", "fcf_ttm": fcf_act, "acciones": sh_act,
            "caja": caja_act, "deuda": deuda_act, "n_obs": int(len(m)), "desde": str(m.index[0].date()),
            "percentiles": pcts, "pisos": pisos,
            "nota": "caja = efectivo + valores negociables corrientes; deuda = LongTermDebt (sin leases)"}


# --- EV/FCF actual (fallback sin historico directo) ------------------------------------------------
def ev_fcf_actual(ticker_symbol, info=None, df=None) -> dict | None:
    """EV/FCF ACTUAL = (Market Cap + Deuda total - Caja) / FCF, con datos de yfinance ``info``.

    Es un multiplo puntual (no hay distribucion historica, por eso no genera piso de precio). Market cap en moneda de
    COTIZACION (``currency``); deuda, caja y FCF en moneda de REPORTE (``financialCurrency``) y se convierten con el
    par yfinance ``f"{rep}{cot}=X"`` (``fair_value.obtener_fx``) cuando difieren. Sin avisos: devuelve
    ``None`` si faltan datos y ``{"ev_fcf": None, "nota": ...}`` en financieras o con FCF <= 0."""
    info = info or {}
    try:
        from src.levels.fair_value import es_financiera
        if es_financiera(info.get("sector"), info.get("industry"), ticker_symbol):
            return {"ev_fcf": None, "nota": "EV/FCF no aplica a bancos/aseguradoras (deuda y caja operativas)"}
    except ImportError:  # pragma: no cover
        pass

    def num(k):
        v = info.get(k)
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return v if np.isfinite(v) else None

    fcf, deuda, caja = num("freeCashflow"), num("totalDebt"), num("totalCash")
    mc = num("marketCap")
    if mc is None and df is not None and len(df) and num("sharesOutstanding"):
        mc = float(df["Close"].iloc[-1]) * num("sharesOutstanding")
    if not mc or mc <= 0 or fcf is None or deuda is None or caja is None:
        return None
    if fcf <= 0:
        return {"ev_fcf": None, "nota": "FCF <= 0: EV/FCF no significativo", "fcf": fcf}
    cot, rep_ = info.get("currency"), info.get("financialCurrency")
    fx = 1.0
    if cot and rep_ and cot != rep_:
        if cot in ("GBp", "GBX", "ILA", "ZAc"):  # subunidades: market cap/precio mezclan unidades
            return None
        try:
            from src.levels.fair_value import obtener_fx
            fx = obtener_fx(rep_, cot)
        except Exception:  # noqa: BLE001
            fx = None
        if not fx:
            return None
    ev = mc + (deuda - caja) * fx
    if ev <= 0:
        return None
    return {"fuente": "FALLBACK yfinance info", "market_cap": mc, "deuda": deuda * fx, "caja": caja * fx,
            "fcf": fcf * fx, "ev": ev, "ev_fcf": ev / (fcf * fx), "moneda_cotizacion": cot,
            "moneda_reporte": rep_, "fx": fx,
            "nota": "multiplo actual puntual; sin distribucion historica no genera piso de precio"}


# --- DCF conservador ------------------------------------------------------------------------------
def dcf_conservador(ticker_symbol, ticker_obj, info=None, facts=None) -> dict | None:
    """DCF de 5 anios (Graham/Damodaran).

    FCF0 = FCF TTM XBRL (OCF - CapEx). g0 = min(CRECIMIENTO_TOPE, CRECIMIENTO_HAIRCUT * CAGR_FCF_anual),
    con piso 0; g decae linealmente hasta CRECIMIENTO_TERMINAL en el anio 5; VT = FCF5*(1+gT)/(r-gT).
    Valor/accion = (VP(FCF) + VP(VT) + caja - deuda) / acciones. Precios de acumulacion = valor*(1-MoS).
    """
    info = info or {}
    fcf0 = cagr = sh = caja = deuda = None
    fuente = "SEC EDGAR XBRL"
    nota_sin_edgar = None
    try:
        facts = facts if facts is not None else _facts(ticker_symbol)
        ocf = _flujo_trimestral(facts, "us-gaap:NetCashProvidedByUsedInOperatingActivities")
        capex = _flujo_trimestral(facts, "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment")
        fcf_q = (ocf - capex.reindex(ocf.index).fillna(0.0)).dropna()
        if len(fcf_q) < 4:  # emisores 20-F / solo anuales: caso esperado, pasa al fallback sin aviso
            raise _SinDato("sin FCF trimestral XBRL")
        fcf0 = float(fcf_q.tail(4).sum())
        anual = fcf_q.rolling(4).sum().dropna()
        if anual.empty:
            raise _SinDato("sin FCF TTM")
        anual = anual[anual.index >= anual.index[-1] - pd.DateOffset(years=4)].iloc[::-4][::-1]  # anios disjuntos
        if len(anual) >= 2 and anual.iloc[0] > 0 and anual.iloc[-1] > 0:
            cagr = (anual.iloc[-1] / anual.iloc[0]) ** (1.0 / (len(anual) - 1)) - 1.0
        for c in ("us-gaap:CashAndCashEquivalentsAtCarryingValue", "us-gaap:MarketableSecuritiesCurrent",
                  "us-gaap:ShortTermInvestments"):
            s = _serie_concepto(facts, c, "instant")
            caja = (caja or 0.0) + (float(s["numeric_value"].iloc[-1]) if not s.empty else 0.0)
        _, dd = _primer_concepto(facts, ["us-gaap:LongTermDebt", "us-gaap:LongTermDebtNoncurrent"], "instant")
        deuda = float(dd["numeric_value"].iloc[-1]) if not dd.empty else 0.0
        sh_s = _serie_concepto(facts, "dei:EntityCommonStockSharesOutstanding", "instant")
        sh = float(sh_s["numeric_value"].iloc[-1]) if not sh_s.empty else None
    except _SinDato as e:
        nota_sin_edgar = f"{e}: se usa yfinance info"
    except Exception as e:  # noqa: BLE001
        warnings.warn(f"EDGAR DCF fallo ({e}); fallback yfinance")
    if not fcf0 or fcf0 <= 0 or not sh:
        fcf0 = info.get("freeCashflow") or fcf0
        sh = info.get("sharesOutstanding") or sh
        caja = info.get("totalCash") if caja is None else caja
        deuda = info.get("totalDebt") if deuda is None else deuda
        fuente = "FALLBACK yfinance info"
    if not fcf0 or fcf0 <= 0 or not sh:
        return None
    caja, deuda = caja or 0.0, deuda or 0.0
    g0 = 0.0 if cagr is None else min(CRECIMIENTO_TOPE, max(0.0, CRECIMIENTO_HAIRCUT * cagr))
    gs = np.linspace(g0, CRECIMIENTO_TERMINAL, HORIZONTE_DCF)
    flujos, f = [], fcf0
    for g in gs:
        f *= 1.0 + g
        flujos.append(f)
    vp = sum(fl / (1 + TASA_DESCUENTO) ** (t + 1) for t, fl in enumerate(flujos))
    vt = flujos[-1] * (1 + CRECIMIENTO_TERMINAL) / (TASA_DESCUENTO - CRECIMIENTO_TERMINAL)
    vp_vt = vt / (1 + TASA_DESCUENTO) ** HORIZONTE_DCF
    valor = (vp + vp_vt + caja - deuda) / sh
    return {"fuente": fuente, "fcf0": fcf0, "cagr_fcf_hist": cagr, "g_inicial": float(g0),
            "g_terminal": CRECIMIENTO_TERMINAL, "tasa": TASA_DESCUENTO, "caja": caja, "deuda": deuda,
            "acciones": sh, "vp_flujos": float(vp), "vp_terminal": float(vp_vt),
            "valor_intrinseco": float(valor),
            "precios_mos": {f"MoS{int(m * 100)}": float(valor * (1 - m)) for m in MARGENES_SEGURIDAD},
            **({"nota": nota_sin_edgar} if nota_sin_edgar and fuente != "SEC EDGAR XBRL" else {})}


# --- Regresion logaritmica ------------------------------------------------------------------------
def bandas_log_regresion(df: pd.DataFrame) -> dict:
    """ln(Close) = a + b*t sobre todo el historial recibido; bandas = exp(fit_hoy - k*SD_residuos)."""
    d = df["Close"].dropna()
    t = (d.index.tz_localize(None) if getattr(d.index, "tz", None) is not None else d.index)
    x = (t - t[0]).days.values / 365.25
    y = np.log(d.values)
    b, a = np.polyfit(x, y, 1)
    res = y - (a + b * x)
    sd = float(res.std(ddof=2))
    fit_hoy = a + b * x[-1]
    return {"anios": float(x[-1]), "cagr_tendencia": float(np.exp(b) - 1), "sd_log": sd,
            "fit_hoy": float(np.exp(fit_hoy)),
            "bandas": {f"-{k}SD": float(np.exp(fit_hoy - k * sd)) for k in BANDAS_SD},
            "r2": float(1 - res.var() / y.var())}


# --- Orquestacion del modulo ----------------------------------------------------------------------
def calcular_pisos_valoracion(ticker_symbol, ticker_obj, df, info=None) -> dict:
    """Devuelve dict con cada modelo y la lista plana 'anclas' (clase 'valoracion')."""
    try:
        facts = _facts(ticker_symbol)
    except Exception as e:  # noqa: BLE001
        warnings.warn(f"EDGAR facts no disponible: {e}")
        facts = None
    pe = pe_historico(ticker_symbol, ticker_obj, df, facts)
    evf = ev_fcf_historico(ticker_symbol, ticker_obj, df, facts) if facts is not None else None
    ev_act = None
    if evf is None:
        try:
            ev_act = ev_fcf_actual(ticker_symbol, info, df)
        except Exception:  # noqa: BLE001  (fallback opcional: nunca rompe ni avisa)
            ev_act = None
    dcf = dcf_conservador(ticker_symbol, ticker_obj, info, facts)
    lg = bandas_log_regresion(df)

    anclas = []

    def add(tipo, nombre, precio, **meta):
        if precio and precio > 0 and np.isfinite(precio):
            anclas.append({"tipo": tipo, "clase": "valoracion", "nombre": nombre, "lo": float(precio),
                           "hi": float(precio), "precio": float(precio), "meta": meta})

    if pe:
        for k, v in pe["pisos"].items():
            add(f"PE_{k}", f"P/E propio {k} ({pe['percentiles'][k]:.1f}x * EPS TTM {pe['eps_ttm']:.2f})", v,
                fuente=pe["fuente"])
    if evf:
        for k, v in evf["pisos"].items():
            add(f"EVFCF_{k}", f"EV/FCF propio {k} ({evf['percentiles'][k]:.1f}x)", v, fuente=evf["fuente"])
    if dcf:
        for k, v in dcf["precios_mos"].items():
            add(f"DCF_{k}", f"DCF 5a r=10% con margen de seguridad {k[3:]}%", v, fuente=dcf["fuente"])
    for k, v in lg["bandas"].items():
        add(f"LOG_{k}", f"Regresion logaritmica {k}", v)
    return {"pe": pe, "ev_fcf": evf, "ev_fcf_actual": ev_act, "dcf": dcf, "log_regresion": lg, "anclas": anclas}
