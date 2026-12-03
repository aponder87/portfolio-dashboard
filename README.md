# portfolio-dashboard
Portfolio dashboard that allows users to track portfolio values, performance and attribution

## Updating the data
1. In Excel, refresh the Datastream grid in `Model Performance.xlsx` and save.
2. On GitHub: **Add file → Upload files**, drag in the workbook (replace the existing one), commit.
3. Streamlit Cloud redeploys and rebuilds the data from the workbook (first load takes ~20 seconds).

## How holdings are valued
- **Values:** quantity × Datastream closing price in £ (`Prices` sheet, datatype `X(P)~£`).
  No calibration to HL statements is needed.
- **Stock returns and contributions:** total return index (`Returns` sheet, `X(RI)~£`),
  so each company's dividends stay with that company.
- **Income:** monthly "Transfer from Income Account" rows use EIKON Name `INCOME` and
  count as performance, not new money.
- The `Prices` and `Returns` DSGRIDs must use the same ticker list and dates.
- Splits, rights issues and series exceptions are listed at the top of `pipeline.py`.
  A price check compares every trade with that day's close and flags anything off by
  more than 5% in the sidebar.

## Files
- `app.py` — the Streamlit dashboard
- `pipeline.py` — builds all dashboard data from the workbook (formerly the Colab notebook)
- `Model Performance.xlsx` — Datastream workbook (Trading, Returns and Prices sheets)

If Datastream renames a series or a trade is entered with the wrong sign, the sidebar shows a
**Data warnings** box explaining what to fix.
