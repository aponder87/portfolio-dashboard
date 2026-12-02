# portfolio-dashboard
Portfolio dashboard that allows users to track portfolio values, performance and attribution

## Updating the data
1. In Excel, refresh the Datastream grid in `Model Performance.xlsx` and save.
2. On GitHub: **Add file → Upload files**, drag in the workbook (replace the existing one), commit.
3. Streamlit Cloud redeploys and rebuilds the data from the workbook (first load takes ~20 seconds).

## Calibration anchor
When you have a newer HL statement, edit the three `CALIBRATION_*` values at the top of
`pipeline.py` (pencil icon on GitHub) and commit.

## Files
- `app.py` — the Streamlit dashboard
- `pipeline.py` — builds all dashboard data from the workbook (formerly the Colab notebook)
- `Model Performance.xlsx` — Datastream workbook (Trading + Returns sheets)

If Datastream renames a series or a trade is entered with the wrong sign, the sidebar shows a
**Data warnings** box explaining what to fix.
