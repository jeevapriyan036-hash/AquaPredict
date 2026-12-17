-- AquaPredict Database Schema (SQLite & PostgreSQL compatible structure)
-- Note: SQLAlchemy creates these tables automatically on startup; this file documents
-- the canonical relational schema and constraints.

CREATE TABLE IF NOT EXISTS blocks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name VARCHAR(80) NOT NULL UNIQUE,
    description VARCHAR(255),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS flats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    block_id INTEGER NOT NULL REFERENCES blocks(id) ON DELETE CASCADE,
    flat_number VARCHAR(32) NOT NULL,
    floor INTEGER NOT NULL DEFAULT 1,
    occupants INTEGER NOT NULL DEFAULT 2 CHECK (occupants >= 0),
    bedrooms INTEGER NOT NULL DEFAULT 2 CHECK (bedrooms >= 0),
    is_active BOOLEAN NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_flat_block_number UNIQUE (block_id, flat_number)
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username VARCHAR(64) NOT NULL UNIQUE,
    email VARCHAR(120) NOT NULL UNIQUE,
    full_name VARCHAR(120) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role VARCHAR(20) NOT NULL DEFAULT 'resident' CHECK (role IN ('admin', 'resident')),
    flat_id INTEGER REFERENCES flats(id) ON DELETE SET NULL,
    is_active_user BOOLEAN NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    flat_id INTEGER NOT NULL REFERENCES flats(id) ON DELETE CASCADE,
    reading_date DATE NOT NULL,
    consumption_litres FLOAT NOT NULL CHECK (consumption_litres >= 0),
    is_sample BOOLEAN NOT NULL DEFAULT 0,
    is_fault_excluded BOOLEAN NOT NULL DEFAULT 0,
    notes VARCHAR(255),
    created_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    updated_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_reading_flat_date UNIQUE (flat_id, reading_date)
);

CREATE TABLE IF NOT EXISTS common_area_readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    block_id INTEGER REFERENCES blocks(id) ON DELETE SET NULL,
    category VARCHAR(32) NOT NULL CHECK (category IN ('garden', 'cleaning', 'pool', 'other')),
    reading_date DATE NOT NULL,
    consumption_litres FLOAT NOT NULL CHECK (consumption_litres >= 0),
    is_sample BOOLEAN NOT NULL DEFAULT 0,
    is_fault_excluded BOOLEAN NOT NULL DEFAULT 0,
    notes VARCHAR(255),
    created_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    updated_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_common_area_block_cat_date UNIQUE (block_id, category, reading_date)
);

CREATE TABLE IF NOT EXISTS reading_audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reading_type VARCHAR(32) NOT NULL DEFAULT 'flat',
    record_id INTEGER,
    flat_id INTEGER REFERENCES flats(id) ON DELETE SET NULL,
    target_label VARCHAR(100) NOT NULL,
    reading_date DATE NOT NULL,
    action VARCHAR(16) NOT NULL CHECK (action IN ('create', 'update', 'delete')),
    old_value FLOAT,
    new_value FLOAT,
    changed_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    changed_by_username VARCHAR(64) NOT NULL,
    changed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reason VARCHAR(255)
);

CREATE TABLE IF NOT EXISTS model_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    data_mode VARCHAR(32) NOT NULL DEFAULT 'measured_only',
    include_sample BOOLEAN NOT NULL DEFAULT 0,
    train_start_date DATE NOT NULL,
    train_end_date DATE NOT NULL,
    test_start_date DATE NOT NULL,
    test_end_date DATE NOT NULL,
    train_rows INTEGER NOT NULL,
    test_rows INTEGER NOT NULL,
    mae_next_day FLOAT NOT NULL,
    rmse_next_day FLOAT NOT NULL,
    r2_next_day FLOAT NOT NULL,
    mae_7_day FLOAT,
    rmse_7_day FLOAT,
    r2_7_day FLOAT,
    mae_30_day FLOAT,
    rmse_30_day FLOAT,
    r2_30_day FLOAT,
    mae_baseline_next_day FLOAT,
    rmse_baseline_next_day FLOAT,
    r2_baseline_next_day FLOAT,
    mae_baseline_7_day FLOAT,
    rmse_baseline_7_day FLOAT,
    r2_baseline_7_day FLOAT,
    mae_baseline_30_day FLOAT,
    rmse_baseline_30_day FLOAT,
    r2_baseline_30_day FLOAT,
    beats_baseline BOOLEAN NOT NULL DEFAULT 0,
    baseline_comparison_note TEXT NOT NULL,
    model_path VARCHAR(255),
    trained_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS forecasts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_run_id INTEGER NOT NULL REFERENCES model_runs(id) ON DELETE CASCADE,
    target_type VARCHAR(20) NOT NULL CHECK (target_type IN ('flat', 'common_area', 'building')),
    flat_id INTEGER REFERENCES flats(id) ON DELETE CASCADE,
    forecast_date DATE NOT NULL,
    horizon_day INTEGER NOT NULL,
    predicted_litres FLOAT NOT NULL CHECK (predicted_litres >= 0),
    is_estimate BOOLEAN NOT NULL DEFAULT 0,
    method_note VARCHAR(120),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS alert_settings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pct_threshold FLOAT NOT NULL DEFAULT 30.0,
    litres_threshold FLOAT NOT NULL DEFAULT 100.0,
    updated_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    flat_id INTEGER NOT NULL REFERENCES flats(id) ON DELETE CASCADE,
    alert_date DATE NOT NULL,
    actual_litres FLOAT NOT NULL,
    predicted_litres FLOAT NOT NULL,
    excess_litres FLOAT NOT NULL,
    excess_pct FLOAT NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'inspecting', 'resolved', 'false_alarm')),
    message TEXT NOT NULL,
    is_sample BOOLEAN NOT NULL DEFAULT 0,
    reviewed_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    reviewed_at TIMESTAMP,
    resolution_notes VARCHAR(255),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_alert_flat_date UNIQUE (flat_id, alert_date)
);

CREATE TABLE IF NOT EXISTS tank_settings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tank_name VARCHAR(80) NOT NULL DEFAULT 'Main Overhead & Sump Tank',
    capacity_litres FLOAT NOT NULL CHECK (capacity_litres > 0),
    min_reserve_litres FLOAT NOT NULL CHECK (min_reserve_litres >= 0),
    tanker_size_litres FLOAT NOT NULL CHECK (tanker_size_litres > 0),
    updated_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS tank_levels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tank_id INTEGER NOT NULL REFERENCES tank_settings(id) ON DELETE CASCADE,
    level_litres FLOAT NOT NULL CHECK (level_litres >= 0),
    recorded_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    recorded_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    notes VARCHAR(255)
);

CREATE TABLE IF NOT EXISTS water_inflows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tank_id INTEGER NOT NULL REFERENCES tank_settings(id) ON DELETE CASCADE,
    source_type VARCHAR(20) NOT NULL CHECK (source_type IN ('municipal', 'borewell', 'tanker')),
    expected_daily_litres FLOAT NOT NULL DEFAULT 0.0 CHECK (expected_daily_litres >= 0),
    inflow_date DATE,
    actual_litres FLOAT,
    status VARCHAR(20) NOT NULL DEFAULT 'expected',
    notes VARCHAR(255),
    created_by_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS holidays (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    holiday_date DATE NOT NULL UNIQUE,
    name VARCHAR(100) NOT NULL
);
