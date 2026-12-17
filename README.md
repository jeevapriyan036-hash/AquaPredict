# AquaPredict — Smart Apartment Water Consumption Prediction & Monitoring System

AquaPredict is a Flask and Scikit-learn web application that helps apartment administrators record daily water consumption (manual entry or CSV import), forecast demand using Linear Regression, spot unusual consumption spikes for physical inspection, plan water tank refills, and provide data-driven conservation recommendations.

> **Scope Note:** Readings are entered manually or imported from CSV. IoT meters and sensors are outside this version, and alerts flag *unusual consumption that needs inspection* (taps, toilets, pipelines) rather than claiming automated leak detection.

## Tech Stack
- **Backend:** Python, Flask, Flask-SQLAlchemy, Flask-Login, Flask-WTF (CSRF)
- **Machine Learning:** Pandas, NumPy, Scikit-learn (`Pipeline` with `SimpleImputer`, `StandardScaler`, `OneHotEncoder`, and `LinearRegression`)
- **Database:** SQLite by default (`instance/aquapredict.db`), configurable for PostgreSQL via `DATABASE_URL`
- **Frontend:** HTML, CSS, JavaScript, Bootstrap 5, Chart.js
- **Reports:** ReportLab (PDF) and Python `csv` module (CSV)

## Quick Setup

1. Create and activate a virtual environment (or use the included `.venv`):
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. Seed 18+ months (560 days) of deterministic sample data (`seed=42`) and train the initial demo model:
   ```powershell
   python seed_sample_data.py
   ```

3. Run the application:
   ```powershell
   python app.py
   ```
   Open `http://127.0.0.1:5000` in your browser.

### PostgreSQL Configuration
Set `DATABASE_URL` before running:
```powershell
$env:DATABASE_URL = "postgresql://user:password@localhost:5432/aquapredict"
```
The schema is also documented in `schema.sql`.

## Demo Accounts
- **Administrator:** `admin` / `Admin@123`
- **Resident (Flat A-101):** `resident_a101` / `Resident@123` (accounts `resident_a101` through `resident_b502` are created for all 20 flats)

## Running Automated Tests
```powershell
pytest -v
```
