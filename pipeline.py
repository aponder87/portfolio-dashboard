"""
Portfolio data pipeline — builds everything the dashboard needs straight from
the Datastream workbook (Model Performance.xlsx). Ported unchanged from the
Colab notebook "portfolio_data_refresh" (cell 4), wrapped as build().

To refresh the dashboard: refresh the DSGRID in Excel, save, and upload the
workbook to this repo. Streamlit Cloud redeploys and rebuilds automatically.

Valuation: holdings are valued as quantity x Datastream closing price in GBP
(Prices sheet, datatype X(P)~£). Stock returns and contributions use the total
return index (Returns sheet, X(RI)~£), so each company's dividends stay with
that company. Income transfers (EIKON Name "INCOME") count as performance.
No calibration to HL statements is needed.
"""
# Trade price vs that day's close: flag an instrument if its typical gap is
# bigger than this (wrong units, missed split, wrong series).
PRICE_CHECK_TOLERANCE = 0.05

import pandas as pd
import numpy as np
from datetime import timedelta
import warnings
warnings.filterwarnings('ignore')


# ═════════════════════════════════════════════════════════════════════════════
# CONFIGURATION (same as build_v13_data.py)
# ═════════════════════════════════════════════════════════════════════════════
INSTRUMENT_NORMALIZATION = {
    'NIO': 'NIO ADR 1:1',
    'NIO ADR 1:1': 'NIO ADR 1:1',
    "SHOPIFY SUBD.VTG.SHS.'A'": 'SHOPIFY SUBORDINATE(NAS) VOTING A',
    'SHOPIFY SUBORDINATE(NAS) VOTING A': 'SHOPIFY SUBORDINATE(NAS) VOTING A',
    'PORTAGE BIOTECH': 'PORTAGE BIOTECH',
}
INSTRUMENT_TO_COMPANY = {
    'CIRCLE INTERNET': 'CIRCLE INTERNET GROUP A',
    'SPACE EXPLORATION TECHNOLOGIES': 'SPACE EXPLORATION TECHNOLOGIES A',
    'NIO ADR 1:1': 'NIO',
    'PORTAGE BIOTECH': 'ALPHATON CAPITAL',
    'NEXXEN (LON) INTERNATIONAL': 'NEXXEN INTERNATIONAL',
    'SHOPIFY SUBORDINATE(NAS) VOTING A': 'SHOPIFY',
    'CELADON PHARMACEUTICALS SUSP - SUSP.01/07/25': 'CELADON PHARMACEUTICALS',
}
INSTRUMENT_TO_TRI_SOURCE = {
    'CIRCLE INTERNET': 'CIRCLE INTERNET GROUP A',
    'SPACE EXPLORATION TECHNOLOGIES': 'SPACE EXPLORATION TECHNOLOGIES A',
    'NIO ADR 1:1': 'NIO ADR 1:1',
    'PORTAGE BIOTECH': 'ALPHA COMPUTE',
    'NEXXEN (LON) INTERNATIONAL': 'NEXXEN INTERNATIONAL',
    'SHOPIFY SUBORDINATE(NAS) VOTING A': 'SHOPIFY SUBORDINATE(NAS) VOTING A',
    'CELADON PHARMACEUTICALS SUSP - SUSP.01/07/25': 'CELADON PHARMACEUTICALS',
}
# Datastream sometimes returns the same name for two codes. Pin specific
# occurrences (1 = first column with that name, 2 = second...) to a unique name.
# Shopify: Datastream renamed both C:SHOP and @SHOP to the same name in 2026;
# the 2nd one (@SHOP, Nasdaq) is the series the model has always used.
TRI_DUPLICATE_RENAMES = {
    ('SHOPIFY SUBORDINATE VOTING A - TOT RETURN IND', 1): 'SHOPIFY SUBORDINATE (TSX) VOTING A - TOT RETURN IND',
    ('SHOPIFY SUBORDINATE VOTING A - TOT RETURN IND', 2): 'SHOPIFY SUBORDINATE(NAS) VOTING A - TOT RETURN IND',
}
# From this trade date onward, "Value (£)" is entered as the contract-note
# consideration BEFORE charges (earlier rows are the settled amount after
# charges). The pipeline converts these rows to settled amounts using the
# Trading Costs column, so cash and cost basis are consistent throughout.
GROSS_VALUE_FROM = '2026-06-04'

# Traded instruments that have never been priced by the model (kept as-is so the
# history matches the Colab version). Add a mapping above to start valuing them.
KNOWN_UNPRICED = {
    'HORIZONTE MINERALS DEAD - DELIST.17/06/24',
    'EAST IMPERIAL DEAD - DELIST.02/09/24',
}
STOCK_SPLITS = {
    'TESLA':  [('2020-08-31', 5), ('2022-08-25', 3)],
    'NVIDIA': [('2024-06-10', 10)],
    'AMAZON.COM': [('2022-06-06', 20)],
    'SUPER MICRO COMPUTER': [('2024-10-01', 10)],
    'SERVICENOW': [('2025-12-18', 5)],
}
# Instruments whose Datastream price series doesn't match what was traded, so
# they're valued the old way (return index scaled to your trade prices):
#   iShares R1000 Growth - traded a London share class (~£29), series is the US ETF
#   Portage Biotech      - series is Alpha Compute after reverse splits
#   Nexxen               - series switched listing (steady 0.49 ratio)
PRICE_VIA_RETURN_INDEX = {
    'ISHARES RUSSELL 1000 GROWTH',
    'PORTAGE BIOTECH',
    'NEXXEN (LON) INTERNATIONAL',
}
# Rights issues: Datastream scales prices before the ex-date down; these
# factors restore the price you actually held at (quantity is unchanged because
# the rights were sold, not taken up). Factor = cum-rights price / TERP.
#   IAG: 3-for-2 at EUR0.92, ex-rights 14 Sep 2020, TERP EUR1.44 vs EUR2.21 close
PRICE_ADJUSTMENTS = {
    'INTL.CONS.AIRL.GP.': [('2020-09-14', 2.21 / 1.44)],
}
# Gaps that are genuine, not data errors - don't warn about these.
#   Emmerson, Celadon - illiquid penny stocks with wide spreads
#   Anthropic         - bought at the IPO price, closed higher on day one
PRICE_CHECK_IGNORE = {
    'EMMERSON',
    'CELADON PHARMACEUTICALS SUSP - SUSP.01/07/25',
    'ANTHROPIC A',
}

def normalize_instrument(n): return INSTRUMENT_NORMALIZATION.get(n, n)
def get_display_company(i): return INSTRUMENT_TO_COMPANY.get(i, i)
def get_tri_source(i): return INSTRUMENT_TO_TRI_SOURCE.get(i, i)
def clean_tri_col(c):
    for s in [' - TOT RETURN IND',' DEAD - DELIST.17/02/25',' DEAD - DELIST.17/06/24',
              ' DEAD - DELIST.02/09/24',' DEAD - DELIST.08/08/25',' SUSP - SUSP.01/07/25']:
        c = c.replace(s, '')
    return c.strip()



def build(INPUT_FILE, as_of=None):
    """Run the full pipeline on the workbook and return the data dict."""
    # ═════════════════════════════════════════════════════════════════════════════
    # LOAD DATA
    # ═════════════════════════════════════════════════════════════════════════════
    print('Loading Excel file...')
    trading_raw = pd.read_excel(INPUT_FILE, sheet_name='Trading')
    trading_raw['Trade date'] = pd.to_datetime(trading_raw['Trade date'], dayfirst=True)
    trading_raw = trading_raw.sort_values('Trade date').reset_index(drop=True)
    trading_raw['Canonical'] = trading_raw['EIKON Name'].apply(normalize_instrument)
    data_warnings = []

    # Convert gross (pre-charge) values to settled amounts - see GROSS_VALUE_FROM.
    # Done after the sign check below.
    # Sign check: buys must be cash out (negative), sells cash in (positive).
    _v = trading_raw['Value (£)']
    _bad = ((trading_raw['Direction'] == 'Buy') & (_v > 0)) | ((trading_raw['Direction'] == 'Sell') & (_v < 0))
    if _bad.any():
        trading_raw.loc[_bad, 'Value (£)'] = -_v[_bad]
        _rows = trading_raw[_bad]
        data_warnings.append(
            f'{int(_bad.sum())} trade(s) had the wrong sign in "Value (£)" (buys should be negative, '
            f'sells positive) and were corrected for this build: '
            + ', '.join(f"{r['Trade date']:%d/%m/%y} {r['Direction']} {r['EIKON Name']}" for _, r in _rows.iterrows())
            + '. Fix them in the Trading sheet to clear this message.')

    _gross = (trading_raw['Direction'].isin(['Buy', 'Sell'])
              & (trading_raw['Trade date'] >= pd.Timestamp(GROSS_VALUE_FROM)))
    _tc = trading_raw['Trading Costs'].fillna(0).abs()
    trading_raw.loc[_gross, 'Value (£)'] = trading_raw.loc[_gross, 'Value (£)'] - _tc[_gross]

    tri_raw = pd.read_excel(INPUT_FILE, sheet_name='Returns', header=None)
    tri_names_raw = tri_raw.iloc[3, 1:].tolist()
    valid_cols = []
    for i, n in enumerate(tri_names_raw):
        if pd.isna(n): continue
        if isinstance(n, str) and '#ERROR' in n: continue
        valid_cols.append(i)
    tri_names = [tri_names_raw[i] for i in valid_cols]
    _seen = {}
    for j, n in enumerate(tri_names):
        _seen[n] = _seen.get(n, 0) + 1
        tri_names[j] = TRI_DUPLICATE_RENAMES.get((n, _seen[n]), n)
    _dups = sorted({n for n in tri_names if tri_names.count(n) > 1})
    for n in _dups:
        data_warnings.append(f'Datastream returned the same name for more than one column: "{n}". '
                             'Add an entry to TRI_DUPLICATE_RENAMES in pipeline.py.')
        # keep only the first so the build doesn't crash
    if _dups:
        _keep = [j for j, n in enumerate(tri_names) if tri_names.index(n) == j]
        valid_cols = [valid_cols[j] for j in _keep]
        tri_names = [tri_names[j] for j in _keep]
    tri_data = tri_raw.iloc[5:, [1 + i for i in valid_cols]].astype(float)
    tri_data.index = pd.to_datetime(tri_raw.iloc[5:, 0])
    tri_data.columns = tri_names
    tri_clean = {clean_tri_col(c): tri_data[c].dropna() for c in tri_names if pd.notna(c)}

    # Prices sheet: same DSGRID layout and column order as Returns, so read it
    # by position and key it with the Returns names.
    price_clean = {}
    try:
        px_raw = pd.read_excel(INPUT_FILE, sheet_name='Prices', header=None)
    except ValueError:
        px_raw = None
        data_warnings.append('No "Prices" sheet in the workbook - falling back to the old '
                             'return-index valuation (less accurate).')
    if px_raw is not None:
        if px_raw.shape[1] != tri_raw.shape[1] or len(px_raw) != len(tri_raw):
            data_warnings.append('The Prices sheet is not the same shape as the Returns sheet - make sure '
                                 'both DSGRIDs use the same ticker list and dates.')
        px_data = px_raw.iloc[5:, [1 + i for i in valid_cols]].apply(pd.to_numeric, errors='coerce')
        px_data.index = pd.to_datetime(px_raw.iloc[5:, 0])
        px_data.columns = tri_names
        price_clean = {clean_tri_col(c): px_data[c].dropna() for c in tri_names if pd.notna(c)}
        for _inst, _adjs in PRICE_ADJUSTMENTS.items():
            _src = get_tri_source(_inst)
            if _src in price_clean:
                _ps = price_clean[_src].copy()
                for _d, _f in _adjs:
                    _ps[_ps.index < pd.Timestamp(_d)] *= _f
                price_clean[_src] = _ps

    AS_OF = tri_data.index.max() if as_of is None else pd.Timestamp(as_of)
    print(f'  AS_OF: {AS_OF.date()}')
    print(f'  Trades: {len(trading_raw)} rows')
    print(f'  TRI series: {len(tri_clean)}')

    # ═════════════════════════════════════════════════════════════════════════════
    # BUILD INSTRUMENT INFO + FEE-CLEAN k
    # ═════════════════════════════════════════════════════════════════════════════
    instruments = trading_raw[trading_raw['Direction'].isin(['Buy','Sell'])]['Canonical'].unique()
    print(f'\nSetting up {len(instruments)} instruments...')

    instrument_info = {}
    for inst in instruments:
        tri_src = get_tri_source(inst)
        tri_s = tri_clean.get(tri_src)
        if tri_s is None:
            if inst in KNOWN_UNPRICED: continue
            data_warnings.append(f'No Datastream return series found for traded instrument "{inst}" '
                                 f'(looked for "{tri_src}") - it is missing from all values and returns. '
                                 'Datastream may have renamed it: update the mappings in pipeline.py.')
            continue
        splits = [(pd.Timestamp(sd), m) for sd, m in STOCK_SPLITS.get(inst, [])]
        buys = trading_raw[(trading_raw['Canonical']==inst) & (trading_raw['Direction']=='Buy')]
        if buys.empty: continue
        num, den = 0.0, 0.0
        for _, tr in buys.iterrows():
            qty, val, td = tr['Quantity'], abs(tr['Value (£)']), tr['Trade date']
            # fee-clean: subtract Trading Costs
            tc = tr.get('Trading Costs', 0)
            if pd.isna(tc): tc = 0
            clean_val = val - abs(tc)
            if pd.isna(qty) or qty == 0 or clean_val <= 0: continue
            split_mult = 1
            for sd, m in splits:
                if sd > td: split_mult *= m
            t_at = tri_s[tri_s.index >= td]
            if t_at.empty: continue
            tv = t_at.iloc[0]
            if tv == 0: continue
            raw_price = clean_val / qty
            k_i = (raw_price / split_mult) / tv
            adj_q = qty * split_mult
            num += adj_q * k_i
            den += adj_q
        if den > 0:
            instrument_info[inst] = {'k': num/den, 'display_co': get_display_company(inst),
                                      'tri_src': tri_src, 'splits': splits}

    # ═════════════════════════════════════════════════════════════════════════════
    # DAILY QUANTITY + VALUE
    # ═════════════════════════════════════════════════════════════════════════════
    all_tri_dates = sorted(set().union(*[s.index for s in tri_clean.values()]))
    all_tri_dates = [d for d in all_tri_dates if d <= AS_OF]
    trading_start = trading_raw['Trade date'].min()
    date_range = pd.DatetimeIndex([d for d in all_tri_dates if d >= trading_start])

    print(f'\nBuilding daily qty/value series (date range: {date_range[0].date()} to {date_range[-1].date()})...')
    instrument_qty = {}
    daily_inst_value = {}
    for inst, info in instrument_info.items():
        trades = trading_raw[trading_raw['Canonical']==inst].sort_values('Trade date').reset_index(drop=True)
        splits = info['splits']
        qty_s = pd.Series(0.0, index=date_range)
        q, ti = 0.0, 0
        for d in date_range:
            while ti < len(trades) and trades.iloc[ti]['Trade date'] <= d:
                tr = trades.iloc[ti]
                td = tr['Trade date']
                trq = tr['Quantity'] if not pd.isna(tr['Quantity']) else 0
                split_mult = 1
                for sd, m in splits:
                    if sd > td: split_mult *= m
                adj_q = trq * split_mult
                if tr['Direction']=='Buy': q += adj_q
                elif tr['Direction']=='Sell': q -= adj_q
                ti += 1
            qty_s[d] = max(q, 0)
        instrument_qty[inst] = qty_s
        px_s = None if inst in PRICE_VIA_RETURN_INDEX else price_clean.get(info['tri_src'])
        if px_s is not None and not px_s.empty:
            px_aligned = px_s.reindex(date_range, method='ffill').fillna(0)
            daily_inst_value[inst] = qty_s * px_aligned
            info['valuation'] = 'price'
        else:
            tri_aligned = tri_clean.get(info['tri_src']).reindex(date_range, method='ffill').fillna(0)
            daily_inst_value[inst] = qty_s * tri_aligned * info['k']
            info['valuation'] = 'tri_k'
            if price_clean and (qty_s > 0).any() and inst not in PRICE_VIA_RETURN_INDEX:
                data_warnings.append(f'No price series for "{inst}" - valued from the return index instead.')

    # ═════════════════════════════════════════════════════════════════════════════
    # PRICE CHECK: traded price vs that day's closing price
    # ═════════════════════════════════════════════════════════════════════════════
    price_check = {}
    for inst, info in instrument_info.items():
        if info.get('valuation') != 'price': continue
        px_s = price_clean.get(info['tri_src'])
        if px_s is None or px_s.empty: continue
        gaps = []
        for _, tr in trading_raw[(trading_raw['Canonical'] == inst)
                                 & trading_raw['Direction'].isin(['Buy', 'Sell'])].iterrows():
            qty = tr['Quantity']
            if pd.isna(qty) or qty == 0 or pd.isna(tr['Value (£)']): continue
            tc = abs(tr['Trading Costs']) if pd.notna(tr['Trading Costs']) else 0
            v = abs(tr['Value (£)'])
            cons = v - tc if tr['Direction'] == 'Buy' else v + tc
            sm = 1
            for sd, m in info['splits']:
                if sd > tr['Trade date']: sm *= m
            p_at = px_s[px_s.index >= tr['Trade date']]
            if p_at.empty or p_at.iloc[0] == 0: continue
            gaps.append((cons / (qty * sm)) / p_at.iloc[0] - 1)
        if gaps:
            med = float(np.median(gaps))
            price_check[inst] = {'median_gap': med, 'n': len(gaps)}
            if abs(med) > PRICE_CHECK_TOLERANCE and inst not in PRICE_CHECK_IGNORE:
                data_warnings.append(
                    f'"{inst}": your traded prices are typically {med*100:+.1f}% away from Datastream\'s '
                    f'close on the trade date ({len(gaps)} trades) - check the price series, units or splits.')

    # ═════════════════════════════════════════════════════════════════════════════
    # COMPANY ROLL-UP + PORTFOLIO/CASH
    # ═════════════════════════════════════════════════════════════════════════════
    company_list = sorted(set(info['display_co'] for info in instrument_info.values()))
    company_values = pd.DataFrame(0.0, index=date_range, columns=company_list)
    for inst, info in instrument_info.items():
        company_values[info['display_co']] += daily_inst_value[inst]
    company_values = company_values.clip(lower=0)

    print('\nBuilding cash and portfolio series...')
    ext_flow = pd.Series(0.0, index=date_range)
    fees     = pd.Series(0.0, index=date_range)
    cash_perf= pd.Series(0.0, index=date_range)
    buy_cost = pd.Series(0.0, index=date_range)
    sell_prc = pd.Series(0.0, index=date_range)
    for _, tr in trading_raw.iterrows():
        valid = date_range[date_range >= tr['Trade date']]
        if valid.empty: continue
        d = valid[0]
        val = tr['Value (£)'] if not pd.isna(tr['Value (£)']) else 0
        dn = tr['Direction']
        if dn == 'Cash In':
            if tr['EIKON Name'] == 'CASH': ext_flow[d] += val
            else: cash_perf[d] += val
        elif dn == 'Cash Out': ext_flow[d] += val
        elif dn == 'Fee':      fees[d] += val
        elif dn == 'Buy':      buy_cost[d] += val
        elif dn == 'Sell':     sell_prc[d] += val

    cash = (ext_flow + fees + cash_perf + buy_cost + sell_prc).cumsum()
    securities = company_values.sum(axis=1)
    portfolio = cash + securities

    # Modified Dietz daily return
    actual_return = pd.Series(0.0, index=date_range)
    d0 = date_range[0]
    if ext_flow[d0] > 0:
        actual_return[d0] = (portfolio[d0] - ext_flow[d0]) / ext_flow[d0]
    for i in range(1, len(date_range)):
        d, dp = date_range[i], date_range[i-1]
        v1, v0, cf = portfolio[d], portfolio[dp], ext_flow[d]
        denom = v0 + cf
        actual_return[d] = (v1 - v0 - cf) / denom if denom != 0 else 0

    growth_100 = pd.Series(100.0, index=date_range)
    growth_100.iloc[0] = 100 * (1 + actual_return.iloc[0])
    for i in range(1, len(date_range)):
        growth_100.iloc[i] = growth_100.iloc[i-1] * (1 + actual_return.iloc[i])

    net_ext = ext_flow.cumsum()
    sinc_pl = portfolio - net_ext
    open_cos = (company_values > 0).sum(axis=1)

    # ═════════════════════════════════════════════════════════════════════════════
    # CONTRIBUTIONS
    # ═════════════════════════════════════════════════════════════════════════════
    print('Computing daily contributions...')
    n_dates, n_cos = len(date_range), len(company_list)
    co_idx = {co: i for i, co in enumerate(company_list)}
    contrib_arr = np.zeros((n_dates, n_cos))
    portfolio_arr = portfolio.values
    for inst, info in instrument_info.items():
        cidx = co_idx[info['display_co']]
        tri_aligned = tri_clean.get(info['tri_src']).reindex(date_range, method='ffill').fillna(0)
        v_arr = daily_inst_value[inst].values
        t_arr = tri_aligned.values
        for i in range(1, n_dates):
            p0 = portfolio_arr[i-1]
            if p0 == 0: continue
            v0 = v_arr[i-1]
            if v0 == 0: continue
            t0, t1 = t_arr[i-1], t_arr[i]
            if t0 == 0: continue
            contrib_arr[i, cidx] += (v0/p0) * (t1/t0 - 1)
    company_contrib = pd.DataFrame(contrib_arr, index=date_range, columns=company_list)

    cum_arr = np.zeros((n_dates, n_cos))
    ar_arr = actual_return.values
    for i in range(1, n_dates):
        cum_arr[i] = cum_arr[i-1] * (1 + ar_arr[i]) + contrib_arr[i]
    company_cum_contrib = pd.DataFrame(cum_arr, index=date_range, columns=company_list)
    link_factor = growth_100[AS_OF] / growth_100

    # ═════════════════════════════════════════════════════════════════════════════
    # PERIODS
    # ═════════════════════════════════════════════════════════════════════════════
    def period_start_date(label):
        ao = AS_OF
        if label == '1D':
            idx = date_range.get_loc(ao)
            return date_range[idx-1] if idx > 0 else date_range[0]
        elif label == 'WTD': target = ao - timedelta(days=ao.weekday())
        elif label == 'MTD': target = ao.replace(day=1)
        elif label == 'QTD': q=((ao.month-1)//3)*3+1; target = ao.replace(month=q, day=1)
        elif label == 'YTD': target = ao.replace(month=1, day=1)
        elif label == '1M':  target = ao - pd.DateOffset(months=1)
        elif label == '3M':  target = ao - pd.DateOffset(months=3)
        elif label == '6M':  target = ao - pd.DateOffset(months=6)
        elif label == '1Y':  target = ao - pd.DateOffset(years=1)
        elif label == '3Y':  target = ao - pd.DateOffset(years=3)
        elif label == 'ITD': return date_range[0]
        valid = date_range[date_range >= target]
        return valid[0] if not valid.empty else date_range[0]

    PERIODS = ['1D','WTD','MTD','QTD','YTD','1M','3M','6M','1Y','3Y','ITD']
    period_data, period_std = {}, {}
    for p in PERIODS:
        sd = period_start_date(p)
        g0, g1 = (100.0 if p == 'ITD' else growth_100[sd]), growth_100[AS_OF]
        period_data[p] = (sd, g1/g0 - 1 if g0 != 0 else None)
        prets = actual_return[(actual_return.index > sd) & (actual_return.index <= AS_OF)]
        period_std[p] = prets.std() * np.sqrt(252) if len(prets) > 1 else None

    def selected_period_contrib(p):
        sd, _ = period_data[p]
        lf_start, lf_end = link_factor[sd], link_factor[AS_OF]
        return {co: company_cum_contrib.loc[AS_OF, co]*lf_end - company_cum_contrib.loc[sd, co]*lf_start
                for co in company_list}
    all_period_contribs = {p: selected_period_contrib(p) for p in PERIODS}
    asof_values = {co: company_values.loc[AS_OF, co] for co in company_list}

    PORTFOLIO_VALUE = float(portfolio[AS_OF]); CASH = float(cash[AS_OF])
    NET_EXT = float(net_ext[AS_OF]); SINC_PL = float(sinc_pl[AS_OF]); OPEN_COS = int(open_cos[AS_OF])

    # ═════════════════════════════════════════════════════════════════════════════
    # BENCHMARK (Russell 1000 Growth)
    # ═════════════════════════════════════════════════════════════════════════════
    print('Computing benchmark series...')
    benchmark_name = 'Russell 1000 Growth'
    benchmark_tri = tri_clean.get('ISHARES RUSSELL 1000 GROWTH')
    if benchmark_tri is None:
        raise RuntimeError('ISHARES RUSSELL 1000 GROWTH not found in TRI data')
    bm_aligned = benchmark_tri.reindex(date_range, method='ffill').bfill()
    bm_growth_100 = bm_aligned / bm_aligned.iloc[0] * 100
    bm_period_returns = {}
    for p in PERIODS:
        sd, _ = period_data[p]
        bg0, bg1 = bm_growth_100[sd], bm_growth_100[AS_OF]
        bm_period_returns[p] = bg1/bg0 - 1 if bg0 != 0 else None
    bm_daily_ret = bm_growth_100.pct_change().fillna(0)

    # ═════════════════════════════════════════════════════════════════════════════
    # STOCK METRICS (Sharpe, Max DD, holding days, etc.)
    # ═════════════════════════════════════════════════════════════════════════════
    print('Computing per-stock risk metrics...')
    def calc_max_dd(price_series):
        if len(price_series) < 2: return 0.0
        running_max = price_series.cummax()
        return float(((price_series - running_max) / running_max).min())

    stock_metrics = {}
    for co in company_list:
        cv = company_values[co]
        held_idx = cv[cv > 0].index
        if held_idx.empty: continue
        first_held, last_held = held_idx[0], held_idx[-1]
        holding_days = (last_held - first_held).days
        insts = [i for i, info in instrument_info.items() if info['display_co'] == co]
        held_range = date_range[(date_range >= first_held) & (date_range <= last_held)]
        if len(held_range) < 2:
            stock_metrics[co] = {'first_held': first_held, 'last_held': last_held,
                                  'holding_days': holding_days, 'std_ann': None,
                                  'sharpe': None, 'max_dd': None, 'total_return': None,
                                  'currently_held': cv[AS_OF] > 0}
            continue
        indexed = pd.Series(100.0, index=held_range)
        daily_rets = pd.Series(0.0, index=held_range)
        for j in range(1, len(held_range)):
            d, dp = held_range[j], held_range[j-1]
            sp = sum(daily_inst_value[i].get(dp, 0) for i in insts)
            if sp == 0:
                indexed.iloc[j] = indexed.iloc[j-1]; continue
            wr = 0
            for inst in insts:
                vp = daily_inst_value[inst].get(dp, 0)
                if vp == 0: continue
                tri_s = tri_clean.get(instrument_info[inst]['tri_src'])
                if tri_s is None: continue
                t0s = tri_s[tri_s.index <= dp].dropna(); t1s = tri_s[tri_s.index <= d].dropna()
                if t0s.empty or t1s.empty: continue
                t0, t1 = t0s.iloc[-1], t1s.iloc[-1]
                if t0 == 0: continue
                wr += (vp/sp) * (t1/t0 - 1)
            daily_rets.iloc[j] = wr
            indexed.iloc[j] = indexed.iloc[j-1] * (1 + wr)
        total_return = indexed.iloc[-1] / 100 - 1
        nz = daily_rets[daily_rets != 0]
        std_ann = nz.std() * np.sqrt(252) if len(nz) > 1 else None
        max_dd = calc_max_dd(indexed)
        if std_ann and std_ann > 0:
            years = holding_days / 365.25 if holding_days > 0 else 1
            ann_ret = (1 + total_return) ** (1/years) - 1 if years > 0 else total_return
            sharpe = ann_ret / std_ann
        else:
            sharpe = None; ann_ret = None
        stock_metrics[co] = {'first_held': first_held, 'last_held': last_held,
                             'holding_days': holding_days, 'std_ann': std_ann,
                             'sharpe': sharpe, 'max_dd': max_dd,
                             'total_return': total_return, 'ann_return': ann_ret,
                             'currently_held': cv[AS_OF] > 0}

    # ═════════════════════════════════════════════════════════════════════════════
    # PER-PERIOD STOCK METRICS (P&L, return, avg weight)
    # ═════════════════════════════════════════════════════════════════════════════
    print('Computing per-period per-stock metrics...')
    ext_cum = ext_flow.cumsum()
    period_portfolio_pl = {}
    for p in PERIODS:
        sd, _ = period_data[p]
        v_start, v_end = portfolio[sd], portfolio[AS_OF]
        flow_during = ext_flow[(ext_flow.index > sd) & (ext_flow.index <= AS_OF)].sum()
        period_portfolio_pl[p] = v_end - v_start - flow_during
        if p == 'ITD': period_portfolio_pl[p] = float(sinc_pl[AS_OF])  # include day one

    # Turnover: min(purchases, sales) / average portfolio value over the period
    # (standard fund-turnover definition, not annualised).
    _bs = trading_raw[trading_raw['Direction'].isin(['Buy', 'Sell'])]
    buy_flow = pd.Series(0.0, index=date_range)
    sell_flow = pd.Series(0.0, index=date_range)
    for _, tr in _bs.iterrows():
        valid = date_range[date_range >= tr['Trade date']]
        if valid.empty: continue
        v = abs(tr['Value (£)']) if not pd.isna(tr['Value (£)']) else 0
        if tr['Direction'] == 'Buy': buy_flow[valid[0]] += v
        else: sell_flow[valid[0]] += v
    period_turnover = {}
    for p in PERIODS:
        sd, _ = period_data[p]
        win = (date_range > sd) & (date_range <= AS_OF)
        buys, sells = buy_flow[win].sum(), sell_flow[win].sum()
        avg_val = portfolio[(date_range >= sd) & (date_range <= AS_OF)].mean()
        _to = min(buys, sells) / avg_val if avg_val > 0 else None
        _yrs = (AS_OF - sd).days / 365.25
        period_turnover[p] = {
            'turnover': _to,
            'turnover_ann': _to / _yrs if (_to is not None and _yrs > 1.01) else None,
            'buys': buys, 'sells': sells, 'avg_value': avg_val,
        }

    def get_display_co(canonical):
        for inst, info in instrument_info.items():
            if inst == canonical: return info['display_co']
        return canonical

    co_trade_flow = pd.DataFrame(0.0, index=date_range, columns=company_list)
    for _, tr in trading_raw.iterrows():
        if tr['Direction'] not in ('Buy', 'Sell'): continue
        co = get_display_co(tr['Canonical'])
        if co not in co_trade_flow.columns: continue
        valid = date_range[date_range >= tr['Trade date']]
        if valid.empty: continue
        d = valid[0]
        val = tr['Value (£)'] if not pd.isna(tr['Value (£)']) else 0
        co_trade_flow.loc[d, co] += val

    period_stock_pl = {p: {} for p in PERIODS}
    for p in PERIODS:
        sd, _ = period_data[p]
        for co in company_list:
            v_start, v_end = company_values.loc[sd, co], company_values.loc[AS_OF, co]
            flows = co_trade_flow[co][(co_trade_flow.index > sd) & (co_trade_flow.index <= AS_OF)].sum()
            period_stock_pl[p][co] = v_end - v_start + flows

    # Daily per-company returns
    company_daily_returns = pd.DataFrame(0.0, index=date_range, columns=company_list)
    for co in company_list:
        insts = [i for i, info in instrument_info.items() if info['display_co'] == co]
        if not insts: continue
        for j in range(1, len(date_range)):
            d, dp = date_range[j], date_range[j-1]
            sp = sum(daily_inst_value[i].get(dp, 0) for i in insts)
            if sp == 0: continue
            dr = 0.0
            for inst in insts:
                vp = daily_inst_value[inst].get(dp, 0)
                if vp == 0: continue
                tri_s = tri_clean.get(instrument_info[inst]['tri_src'])
                if tri_s is None: continue
                t0s = tri_s[tri_s.index <= dp].dropna(); t1s = tri_s[tri_s.index <= d].dropna()
                if t0s.empty or t1s.empty: continue
                t0, t1 = t0s.iloc[-1], t1s.iloc[-1]
                if t0 == 0: continue
                dr += (vp/sp) * (t1/t0 - 1)
            company_daily_returns.loc[d, co] = dr

    period_stock_returns = {p: {} for p in PERIODS}
    for p in PERIODS:
        sd, _ = period_data[p]
        for co in company_list:
            drs = company_daily_returns[co][(company_daily_returns.index > sd) & (company_daily_returns.index <= AS_OF)]
            cum = 1.0
            for r in drs: cum *= (1 + r)
            period_stock_returns[p][co] = cum - 1

    period_stock_avgweight = {p: {} for p in PERIODS}
    for p in PERIODS:
        sd, _ = period_data[p]
        pd_range = date_range[(date_range >= sd) & (date_range <= AS_OF)]
        for co in company_list:
            cvs = company_values.loc[pd_range, co]
            pvs = portfolio.loc[pd_range]
            weights = (cvs / pvs.replace(0, np.nan)).fillna(0)
            period_stock_avgweight[p][co] = weights.mean()

    # ═════════════════════════════════════════════════════════════════════════════
    # SAVE
    # ═════════════════════════════════════════════════════════════════════════════
    out = {
        'date_range': date_range, 'AS_OF': AS_OF,
        'company_values': company_values, 'company_contrib': company_contrib,
        'company_cum_contrib': company_cum_contrib, 'link_factor': link_factor,
        'portfolio': portfolio, 'cash': cash, 'securities': securities,
        'actual_return': actual_return, 'growth_100': growth_100,
        'net_ext': net_ext, 'sinc_pl': sinc_pl, 'open_cos': open_cos,
        'ext_flow': ext_flow, 'fees': fees, 'cash_perf': cash_perf,
        'company_list': company_list, 'instrument_info': instrument_info,
        'instrument_qty': instrument_qty, 'daily_inst_value': daily_inst_value,
        'period_data': period_data, 'period_std': period_std,
        'all_period_contribs': all_period_contribs, 'asof_values': asof_values,
        'PORTFOLIO_VALUE': PORTFOLIO_VALUE, 'CASH': CASH,
        'NET_EXT': NET_EXT, 'SINC_PL': SINC_PL, 'OPEN_COS': OPEN_COS,
        'PERIODS': PERIODS, 'trading_raw': trading_raw, 'tri_clean': tri_clean,
        'benchmark_name': benchmark_name, 'bm_growth_100': bm_growth_100,
        'bm_period_returns': bm_period_returns, 'bm_daily_ret': bm_daily_ret,
        'stock_metrics': stock_metrics,
        'period_portfolio_pl': period_portfolio_pl, 'period_stock_pl': period_stock_pl,
        'period_stock_returns': period_stock_returns,
        'period_stock_avgweight': period_stock_avgweight,
        'co_trade_flow': co_trade_flow, 'company_daily_returns': company_daily_returns,
        'data_warnings': data_warnings, 'price_check': price_check, 'price_clean': price_clean,
        'period_turnover': period_turnover, 'buy_flow': buy_flow, 'sell_flow': sell_flow,
    }


    print('\n' + '═'*60)
    print('✅ BUILD COMPLETE')
    print('═'*60)
    print(f'Portfolio value at {AS_OF.date()}: £{PORTFOLIO_VALUE:,.2f}')
    print(f'Cash: £{CASH:,.2f}')
    print(f'Open positions: {OPEN_COS}')
    print(f'Since-inception P&L: £{SINC_PL:,.2f}')
    print(f'1Y return: {period_data["1Y"][1]*100:+.2f}%')
    print(f'ITD return: {period_data["ITD"][1]*100:+.2f}%')

    return out
