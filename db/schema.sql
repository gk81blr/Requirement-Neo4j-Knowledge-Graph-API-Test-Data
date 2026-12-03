-- Payroll database definition: the system of record, written first.
-- The ontology STRUCTURE (classes, properties, types, required, allowed values, keys, relations, load order)
-- is read from this database by kg/introspect.py. ontology/semantics.yaml only adds meaning on top.
--
-- Conventions the introspection understands:
--   declared type   TEXT -> str, INTEGER -> int, REAL -> number, DATE -> date, BOOLEAN -> bool
--   NOT NULL        -> required
--   UNIQUE (...)    -> business key
--   FOREIGN KEY     -> relation (required when the FK columns are NOT NULL)
--   CHECK (c IN ('A', 'B'))  -> allowed values     CHECK (c >= x AND c <= y) -> min / max
--   CHECK (c GLOB '[0-9]...') -> format pattern
-- Other CHECK clauses are kept by the database but not copied into the ontology.

CREATE TABLE IF NOT EXISTS department (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dept_id TEXT NOT NULL,
  name TEXT NOT NULL,
  UNIQUE (dept_id)
);

CREATE TABLE IF NOT EXISTS earning_type (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  earning_type TEXT NOT NULL,
  description TEXT NOT NULL,
  UNIQUE (earning_type)
);

CREATE TABLE IF NOT EXISTS employee (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  emplid TEXT NOT NULL CHECK (emplid GLOB 'KU[0-9][0-9][0-9][0-9]'),
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  hire_date DATE NOT NULL,
  UNIQUE (emplid)
);

CREATE TABLE IF NOT EXISTS location (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  location_id TEXT NOT NULL,
  name TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state GLOB '[A-Z][A-Z]'),
  UNIQUE (location_id)
);

CREATE TABLE IF NOT EXISTS pay_group (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  paygroup_id TEXT NOT NULL,
  name TEXT NOT NULL,
  frequency TEXT NOT NULL CHECK (frequency IN ('BIWEEKLY', 'SEMIMONTHLY', 'MONTHLY')),
  UNIQUE (paygroup_id)
);

CREATE TABLE IF NOT EXISTS soc (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  soc_code TEXT NOT NULL CHECK (soc_code GLOB '[0-9][0-9]-[0-9][0-9][0-9][0-9]'),
  title TEXT NOT NULL,
  parent_code TEXT,
  level TEXT NOT NULL CHECK (level IN ('MAJOR', 'DETAILED')),
  tipped BOOLEAN NOT NULL CHECK (tipped IN (0, 1)),
  UNIQUE (soc_code),
  FOREIGN KEY (parent_code) REFERENCES soc (soc_code)
);

CREATE TABLE IF NOT EXISTS earning_code (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  earn_code TEXT NOT NULL,
  description TEXT NOT NULL,
  earning_type TEXT NOT NULL,
  obbba_category TEXT NOT NULL CHECK (obbba_category IN ('NONE', 'OVERTIME', 'TIPS')),
  UNIQUE (earn_code),
  FOREIGN KEY (earning_type) REFERENCES earning_type (earning_type)
);

CREATE TABLE IF NOT EXISTS job_code (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  jobcode TEXT NOT NULL,
  title TEXT NOT NULL,
  soc_code TEXT NOT NULL,
  UNIQUE (jobcode),
  FOREIGN KEY (soc_code) REFERENCES soc (soc_code)
);

CREATE TABLE IF NOT EXISTS pay_calendar (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id TEXT NOT NULL,
  paygroup_id TEXT NOT NULL,
  period_begin DATE NOT NULL,
  period_end DATE NOT NULL,
  check_date DATE NOT NULL,
  UNIQUE (period_id),
  FOREIGN KEY (paygroup_id) REFERENCES pay_group (paygroup_id)
);

CREATE TABLE IF NOT EXISTS tax_data (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  emplid TEXT NOT NULL,
  tax_year INTEGER NOT NULL CHECK (tax_year >= 2025 AND tax_year <= 2028),
  filing_status TEXT NOT NULL CHECK (filing_status IN ('SINGLE', 'MFJ', 'MFS', 'HOH')),
  projected_magi REAL NOT NULL CHECK (projected_magi >= 0),
  UNIQUE (emplid, tax_year),
  FOREIGN KEY (emplid) REFERENCES employee (emplid)
);

CREATE TABLE IF NOT EXISTS job (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  emplid TEXT NOT NULL,
  empl_rcd INTEGER NOT NULL CHECK (empl_rcd >= 0),
  jobcode TEXT NOT NULL,
  dept_id TEXT NOT NULL,
  location_id TEXT NOT NULL,
  paygroup_id TEXT NOT NULL,
  flsa_status TEXT NOT NULL CHECK (flsa_status IN ('EXEMPT', 'NONEXEMPT')),
  comp_frequency TEXT NOT NULL CHECK (comp_frequency IN ('ANNUAL', 'HOURLY')),
  comp_rate REAL NOT NULL CHECK (comp_rate >= 0.01),
  std_hours REAL NOT NULL CHECK (std_hours >= 1 AND std_hours <= 60),
  UNIQUE (emplid, empl_rcd),
  FOREIGN KEY (emplid) REFERENCES employee (emplid),
  FOREIGN KEY (jobcode) REFERENCES job_code (jobcode),
  FOREIGN KEY (dept_id) REFERENCES department (dept_id),
  FOREIGN KEY (location_id) REFERENCES location (location_id),
  FOREIGN KEY (paygroup_id) REFERENCES pay_group (paygroup_id)
);

CREATE TABLE IF NOT EXISTS earning_entry (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entry_id TEXT NOT NULL,
  emplid TEXT NOT NULL,
  empl_rcd INTEGER NOT NULL CHECK (empl_rcd >= 0),
  period_id TEXT NOT NULL,
  earn_code TEXT NOT NULL,
  hours REAL NOT NULL CHECK (hours >= 0),
  amount REAL NOT NULL CHECK (amount >= 0),
  UNIQUE (entry_id),
  FOREIGN KEY (emplid, empl_rcd) REFERENCES job (emplid, empl_rcd),
  FOREIGN KEY (period_id) REFERENCES pay_calendar (period_id),
  FOREIGN KEY (earn_code) REFERENCES earning_code (earn_code)
);

-- One row per job: the dimensions and measures a data plan may use (see profile in semantics.yaml).
CREATE VIEW IF NOT EXISTS v_job_profile AS
SELECT j.emplid, j.empl_rcd, j.flsa_status, j.paygroup_id, j.jobcode,
       s.soc_code, s.tipped, t.filing_status, t.projected_magi,
       ROUND(COALESCE((SELECT SUM(e.amount) FROM earning_entry e
              WHERE e.emplid = j.emplid AND e.empl_rcd = j.empl_rcd AND e.earn_code = 'TIPS'), 0), 2) AS annual_tips,
       ROUND(COALESCE((SELECT SUM(e.amount) FROM earning_entry e
              WHERE e.emplid = j.emplid AND e.empl_rcd = j.empl_rcd AND e.earn_code = 'OT'), 0), 2) AS annual_ot_premium
FROM job j
JOIN job_code jc ON jc.jobcode = j.jobcode
JOIN soc s ON s.soc_code = jc.soc_code
LEFT JOIN tax_data t ON t.emplid = j.emplid;
