from __future__ import annotations

import random
import re
import sqlite3
from io import BytesIO

from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st


st.set_page_config(
	page_title="Northstar | Hospital Intelligence",
	page_icon="+",
	layout="wide",
	initial_sidebar_state="auto",
)

DB_PATH = Path(__file__).with_name("hospital_dashboard.db")
DEPARTMENT_BED_WEIGHTS = {
	"Cardiology": 45,
	"Neurology": 35,
	"Orthopedics": 55,
	"Pediatrics": 40,
	"General Medicine": 65,
}
DEPARTMENTS = list(DEPARTMENT_BED_WEIGHTS)
COLORS = {
	"navy": "#16354D",
	"teal": "#078C83",
	"blue": "#5AA9D6",
	"light_blue": "#CDEAF2",
	"mint": "#B5DDD4",
	"coral": "#E58B73",
	"muted": "#6E8492",
}
CHART_COLORS = [COLORS["teal"], COLORS["blue"], COLORS["coral"], "#88B9A8", "#A1C9E2", "#D1AF70"]


def get_connection() -> sqlite3.Connection:
	connection = sqlite3.connect(DB_PATH)
	connection.execute(
		"""CREATE TABLE IF NOT EXISTS admissions (
			record_id INTEGER PRIMARY KEY AUTOINCREMENT,
			patient_id TEXT NOT NULL,
			age INTEGER NOT NULL,
			gender TEXT NOT NULL,
			department TEXT NOT NULL,
			admission_date TEXT NOT NULL,
			discharge_date TEXT,
			diagnosis_category TEXT NOT NULL,
			treatment_status TEXT NOT NULL,
			readmitted INTEGER NOT NULL DEFAULT 0,
			satisfaction REAL
		)"""
	)
	connection.execute(
		"CREATE TABLE IF NOT EXISTS dataset_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
	)
	connection.commit()
	return connection


def create_synthetic_data() -> pd.DataFrame:
	generator = random.Random(41)
	today = date.today()
	departments = {
		"Cardiology": ["Heart disease", "Hypertension", "Heart failure"],
		"Neurology": ["Stroke", "Migraine", "Seizure disorder"],
		"Orthopedics": ["Fracture", "Osteoarthritis", "Joint injury"],
		"Pediatrics": ["Respiratory infection", "Asthma", "Dehydration"],
		"General Medicine": ["Diabetes", "Pneumonia", "Kidney infection", "Hypertension"],
	}
	records = []
	for index in range(420):
		patient_number = generator.randint(1, 320)
		department = generator.choice(DEPARTMENTS)
		admission = today - timedelta(days=generator.randint(0, 364))
		stay_days = generator.randint(1, 14)
		still_admitted = admission + timedelta(days=stay_days) > today and generator.random() < 0.7
		discharge = None if still_admitted else admission + timedelta(days=stay_days)
		if discharge and discharge > today:
			discharge = today
		records.append(
			{
				"patient_id": f"P-{patient_number:04d}",
				"age": generator.randint(1, 94),
				"gender": generator.choice(["Female", "Male", "Non-binary", "Not reported"]),
				"department": department,
				"admission_date": admission.isoformat(),
				"discharge_date": discharge.isoformat() if discharge else None,
				"diagnosis_category": generator.choice(departments[department]),
				"treatment_status": "Inpatient" if still_admitted else generator.choice(["Discharged", "Follow-up"]),
				"readmitted": int(not still_admitted and generator.random() < 0.14),
				"satisfaction": None if still_admitted else generator.randint(2, 5),
			}
		)
	return pd.DataFrame(records)


def save_records(records: pd.DataFrame, source: str, append: bool = False) -> None:
	connection = get_connection()
	rows = []
	for row in records.to_dict("records"):
		admission = pd.Timestamp(row["admission_date"]).date().isoformat()
		discharge_value = row["discharge_date"]
		discharge = None if pd.isna(discharge_value) else pd.Timestamp(discharge_value).date().isoformat()
		satisfaction_value = row["satisfaction"]
		satisfaction = None if pd.isna(satisfaction_value) else float(satisfaction_value)
		rows.append(
			(
				str(row["patient_id"]),
				int(row["age"]),
				str(row["gender"]),
				str(row["department"]),
				admission,
				discharge,
				str(row["diagnosis_category"]),
				str(row["treatment_status"]),
				int(bool(row["readmitted"])),
				satisfaction,
			)
		)
	with connection:
		if not append:
			connection.execute("DELETE FROM admissions")
		connection.executemany(
			"""INSERT INTO admissions (
				patient_id, age, gender, department, admission_date, discharge_date,
				diagnosis_category, treatment_status, readmitted, satisfaction
			) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
			rows,
		)
		stored_source = "Combined de-identified dataset" if append else source
		connection.execute(
			"INSERT OR REPLACE INTO dataset_meta (key, value) VALUES ('source', ?)",
			(stored_source,),
		)
	connection.close()


def load_records() -> tuple[pd.DataFrame, str]:
	connection = get_connection()
	count = connection.execute("SELECT COUNT(*) FROM admissions").fetchone()[0]
	if count == 0:
		initial = create_synthetic_data()
		connection.close()
		save_records(initial, "Synthetic demonstration data")
		connection = get_connection()
	records = pd.read_sql_query(
		"""SELECT patient_id, age, gender, department, admission_date, discharge_date,
				  diagnosis_category, treatment_status, readmitted, satisfaction
		   FROM admissions ORDER BY admission_date DESC""",
		connection,
	)
	source_row = connection.execute("SELECT value FROM dataset_meta WHERE key = 'source'").fetchone()
	connection.close()
	for column in ("admission_date", "discharge_date"):
		records[column] = pd.to_datetime(records[column], errors="coerce")
	records["readmitted"] = records["readmitted"].astype(bool)
	records["satisfaction"] = pd.to_numeric(records["satisfaction"], errors="coerce")
	return records, source_row[0] if source_row else "Local SQLite dataset"


def normalize_upload(uploaded_file) -> pd.DataFrame:
	if uploaded_file.name.lower().endswith(".xlsx") or uploaded_file.name.lower().endswith(".xls"):
		raw = pd.read_excel(uploaded_file)
	else:
		raw = pd.read_csv(uploaded_file)
	if raw.empty:
		raise ValueError("The uploaded file has no patient records.")

	raw.columns = [re.sub(r"[^a-z0-9]+", "_", str(column).strip().lower()).strip("_") for column in raw.columns]
	aliases = {
		"age": ["age", "patient_age"],
		"gender": ["gender", "sex"],
		"department": ["department", "department_name", "unit"],
		"admission_date": ["admission_date", "date_of_admission", "admit_date", "admission"],
		"discharge_date": ["discharge_date", "date_of_discharge", "discharge"],
		"diagnosis_category": ["diagnosis_category", "diagnosis", "condition"],
		"treatment_status": ["treatment_status", "status", "outcome"],
		"readmitted": ["readmitted", "readmission", "readmission_flag"],
		"satisfaction": ["satisfaction", "satisfaction_score", "patient_satisfaction"],
	}
	rename = {}
	for target, candidates in aliases.items():
		match = next((candidate for candidate in candidates if candidate in raw.columns), None)
		if match:
			rename[match] = target
	raw = raw.rename(columns=rename)
	required = ["age", "gender", "department", "admission_date"]
	missing = [column for column in required if column not in raw.columns]
	if missing:
		raise ValueError("Missing required columns: " + ", ".join(missing) + ". Required: age, gender, department, admission_date.")

	normalized = pd.DataFrame(index=raw.index)
	normalized["age"] = pd.to_numeric(raw["age"], errors="coerce")
	if normalized["age"].isna().any() or ((normalized["age"] < 0) | (normalized["age"] > 120)).any():
		raise ValueError("Age values must be numeric and between 0 and 120.")
	normalized["age"] = normalized["age"].astype(int)
	for column in ("gender", "department"):
		normalized[column] = raw[column].astype("string").str.strip()
		if normalized[column].isna().any() or normalized[column].eq("").any():
			raise ValueError(f"Every record must have a non-empty {column} value.")
	normalized["department"] = normalized["department"].str.replace(r"\s+", " ", regex=True).str.title()

	normalized["admission_date"] = pd.to_datetime(raw["admission_date"], errors="coerce")
	if normalized["admission_date"].isna().any():
		raise ValueError("Admission dates contain missing or invalid values.")
	if "discharge_date" in raw.columns:
		normalized["discharge_date"] = pd.to_datetime(raw["discharge_date"], errors="coerce")
	else:
		normalized["discharge_date"] = pd.NaT
	invalid_stays = normalized["discharge_date"].notna() & (
		normalized["discharge_date"] < normalized["admission_date"]
	)
	if invalid_stays.any():
		raise ValueError("A discharge date cannot be earlier than its admission date.")

	for column, default in (("diagnosis_category", "Not specified"), ("treatment_status", "Discharged")):
		if column in raw.columns:
			normalized[column] = raw[column].fillna(default).astype(str).str.strip().replace("", default)
		else:
			normalized[column] = default
	if "readmitted" in raw.columns:
		values = raw["readmitted"].fillna("no").astype(str).str.strip().str.lower()
		accepted = {"yes": True, "y": True, "true": True, "1": True, "no": False, "n": False, "false": False, "0": False, "": False}
		unknown = sorted(set(values) - set(accepted))
		if unknown:
			raise ValueError("Readmission values must be yes/no or true/false.")
		normalized["readmitted"] = values.map(accepted).astype(bool)
	else:
		normalized["readmitted"] = False
	if "satisfaction" in raw.columns:
		normalized["satisfaction"] = pd.to_numeric(raw["satisfaction"], errors="coerce")
		invalid_scores = normalized["satisfaction"].notna() & ~normalized["satisfaction"].between(1, 5)
		if invalid_scores.any():
			raise ValueError("Satisfaction scores must be between 1 and 5.")
	else:
		normalized["satisfaction"] = float("nan")

	normalized.insert(0, "patient_id", [f"P-{index:04d}" for index in range(1, len(normalized) + 1)])
	return normalized[
		[
			"patient_id", "age", "gender", "department", "admission_date", "discharge_date",
			"diagnosis_category", "treatment_status", "readmitted", "satisfaction",
		]
	]


def allocate_beds(total_beds: int, departments: list[str]) -> dict[str, int]:
	names = sorted(set(DEPARTMENTS) | set(departments))
	if not names:
		return {}
	weights = {name: DEPARTMENT_BED_WEIGHTS.get(name, 10) for name in names}
	total_weight = sum(weights.values())
	exact = {name: total_beds * weight / total_weight for name, weight in weights.items()}
	result = {name: int(value) for name, value in exact.items()}
	remaining = total_beds - sum(result.values())
	for name in sorted(names, key=lambda item: exact[item] - result[item], reverse=True)[:remaining]:
		result[name] += 1
	return result


def append_import(records: pd.DataFrame) -> int:
	connection = get_connection()
	current_count = connection.execute("SELECT COUNT(*) FROM admissions").fetchone()[0]
	connection.close()
	if current_count:
		existing, _ = load_records()
		current_ids = pd.to_numeric(existing["patient_id"].str.extract(r"(\d+)")[0], errors="coerce")
		first_number = int(current_ids.max()) + 1 if current_ids.notna().any() else 1
	else:
		first_number = 1
	imported = records.copy()
	imported["patient_id"] = [f"P-{number:04d}" for number in range(first_number, first_number + len(imported))]
	save_records(imported, "Uploaded dataset (de-identified)", append=True)
	return len(imported)


def patient_status(records: pd.DataFrame) -> pd.Series:
	status = records["treatment_status"].astype("string").str.lower()
	discharged = records["discharge_date"].notna()
	pending = status.str.contains("pending|follow", na=False)
	return pd.Series("Admitted", index=records.index).mask(pending, "Pending").mask(
		discharged & ~pending, "Discharged"
	)


def patient_table(records: pd.DataFrame) -> pd.DataFrame:
	view = records.copy()
	view["Patient Name"] = view["patient_id"].str.replace("P-", "Patient ", regex=False)
	view["Patient Status"] = patient_status(view)
	view = view.rename(
		columns={
			"patient_id": "Patient ID",
			"age": "Age",
			"gender": "Gender",
			"department": "Department",
			"admission_date": "Admission Date",
			"discharge_date": "Discharge Date",
			"diagnosis_category": "Diagnosis Category",
		}
	)
	view["Admission Date"] = view["Admission Date"].dt.strftime("%Y-%m-%d")
	view["Discharge Date"] = view["Discharge Date"].dt.strftime("%Y-%m-%d").fillna("In care")
	return view[
		[
			"Patient ID", "Patient Name", "Age", "Gender", "Department", "Admission Date",
			"Discharge Date", "Diagnosis Category", "Patient Status",
		]
	]


def excel_bytes(frame: pd.DataFrame, sheet_name: str = "Report") -> bytes:
	buffer = BytesIO()
	with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
		frame.to_excel(writer, index=False, sheet_name=sheet_name[:31])
	return buffer.getvalue()


def build_department_summary(
	filtered: pd.DataFrame,
	admissions: pd.DataFrame,
	discharges: pd.DataFrame,
	date_end: date,
	total_beds: int,
	departments: list[str],
) -> pd.DataFrame:
	rows = []
	for department in sorted(set(DEPARTMENTS) | set(departments)):
		department_admissions = admissions[admissions["department"] == department]
		department_discharges = discharges[discharges["department"] == department]
		active = filtered[
			(filtered["department"] == department)
			& filtered["admission_date"].dt.date.le(date_end)
			& (filtered["discharge_date"].isna() | filtered["discharge_date"].dt.date.gt(date_end))
		]
		capacity = allocate_beds(total_beds, departments).get(department, 0)
		scores = department_admissions["satisfaction"].dropna()
		rows.append(
			{
				"Department": department,
				"Patients": department_admissions["patient_id"].nunique(),
				"Admissions": len(department_admissions),
				"Discharges": len(department_discharges),
				"Occupied beds": active["patient_id"].nunique(),
				"Bed capacity": capacity,
				"Occupancy": f"{rate(active['patient_id'].nunique(), capacity):.1f}%",
				"Positive feedback": f"{rate((scores >= 4).sum(), scores.notna().sum()):.1f}%",
				"Avg. stay": f"{((department_discharges['discharge_date'] - department_discharges['admission_date']).dt.days.mean() if len(department_discharges) else 0):.1f} days",
			}
		)
	return pd.DataFrame(rows)


def apply_chart_style(figure, height: int = 320):
	figure.update_layout(
		height=height,
		template="plotly_white",
		margin=dict(l=8, r=8, t=42, b=8),
		font=dict(family="Aptos, Segoe UI, sans-serif", color=COLORS["navy"], size=12),
		title=dict(font=dict(size=14, color=COLORS["navy"])),
		legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
		paper_bgcolor="rgba(0,0,0,0)",
		plot_bgcolor="rgba(0,0,0,0)",
	)
	figure.update_xaxes(showgrid=False, linecolor="#DCE6EA")
	figure.update_yaxes(showgrid=True, gridcolor="#EAF0F2", zeroline=False)
	return figure


def rate(numerator: int | float, denominator: int | float) -> float:
	return 100 * numerator / denominator if denominator else 0.0


st.markdown(
	"""
	<style>
	:root { --ink:#16354D; --teal:#078C83; --paper:#F3F7F9; --line:#E1EAEE; --muted:#6E8492; }
	.stApp { background:var(--paper); color:var(--ink); }
	section[data-testid="stSidebar"] { width:18rem !important; min-width:18rem !important; max-width:18rem !important; }
	[data-testid="stSidebar"] { background:#102C42; border-right:1px solid #24445A; }
	[data-testid="stSidebar"] * { color:#E8F2F5; }
	[data-testid="stSidebarNav"] { padding-top:1rem; }
	[data-testid="stSidebarNav"] a { border-radius:7px; min-height:2.5rem; }
	[data-testid="stSidebar"] [data-testid="stSelectbox"] input,
	[data-testid="stSidebar"] [data-testid="stMultiSelect"] input { color:#16354D !important; }
	[data-testid="stSidebar"] [data-testid="stSelectbox"] [role="group"],
	[data-testid="stSidebar"] [data-testid="stMultiSelect"] [role="group"] { background:#FFFFFF !important; border-color:#D7E3E8 !important; }
	[data-testid="stSidebar"] [data-testid="stSelectbox"] button { color:#16354D !important; }
	[data-testid="stSidebar"] [data-testid="stNumberInput"] input { background:#FFFFFF !important; border-color:#D7E3E8 !important; color:#16354D !important; }
	[data-testid="stSidebar"] [data-testid="stMultiSelect"] [data-tag] { background:#078C83 !important; color:#FFFFFF !important; }
	[data-testid="stSidebar"] [data-testid="stMultiSelect"] [data-tag] * { color:#FFFFFF !important; }
	h1, h2, h3, h4 { color:var(--ink); letter-spacing:0; }
	[data-testid="stMetric"] { background:#FFFFFF; padding:15px 17px; border:1px solid var(--line); border-radius:8px; min-height:112px; box-shadow:0 2px 8px rgba(22,53,77,.05); }
	[data-testid="stMetricLabel"] { color:var(--muted); font-size:.84rem; }
	[data-testid="stMetricValue"] { color:var(--ink); font-weight:700; }
	div[data-testid="stPlotlyChart"] { background:#FFFFFF; border:1px solid var(--line); border-radius:8px; padding:8px; box-shadow:0 2px 8px rgba(22,53,77,.04); }
	[data-testid="stDataFrame"] { border:1px solid var(--line); border-radius:8px; }
	[data-testid="stButton"] > button, [data-testid="stDownloadButton"] > button { border-radius:6px; min-height:2.5rem; }
	.top-header { padding:5px 0 14px; border-bottom:1px solid #DDE7EB; margin-bottom:18px; }
	.eyebrow { color:var(--teal); font-size:11px; font-weight:700; text-transform:uppercase; }
	.source-note { color:var(--muted); font-size:12px; margin-top:4px; }
	.profile-chip { border-left:1px solid #DDE7EB; padding:8px 0 8px 12px; color:var(--ink); font-size:13px; font-weight:600; white-space:nowrap; }
	@media (max-width: 720px) { section[data-testid="stSidebar"] { width:18rem !important; min-width:18rem !important; } [data-testid="stMetric"] { padding:12px; min-height:100px; } }
	</style>
	""",
	unsafe_allow_html=True,
)


def _navigation_page() -> None:
	return None


records, data_source = load_records()
event_dates = pd.concat([records["admission_date"], records["discharge_date"]]).dropna()
if event_dates.empty:
	st.error("No valid admission or discharge dates are available.")
	st.stop()
min_event_date = event_dates.min().date()
max_event_date = event_dates.max().date()
departments_in_data = sorted(records["department"].dropna().unique().tolist())
today = date.today()

navigation = st.navigation(
	{
		"PATIENT OPERATIONS": [
			st.Page(_navigation_page, title="Dashboard Overview", icon=":material/dashboard:", url_path="dashboard", default=True),
			st.Page(_navigation_page, title="Patient Management", icon=":material/groups:", url_path="patients"),
			st.Page(_navigation_page, title="Patient Admissions", icon=":material/login:", url_path="admissions"),
			st.Page(_navigation_page, title="Patient Discharges", icon=":material/logout:", url_path="discharges"),
			st.Page(_navigation_page, title="Bed Management", icon=":material/bed:", url_path="beds"),
		],
		"ANALYTICS & REPORTS": [
			st.Page(_navigation_page, title="Department Analysis", icon=":material/monitoring:", url_path="departments"),
			st.Page(_navigation_page, title="Healthcare Analytics", icon=":material/insights:", url_path="analytics"),
			st.Page(_navigation_page, title="KPI Reports", icon=":material/assessment:", url_path="reports"),
		],
		"DATA & CONFIGURATION": [
			st.Page(_navigation_page, title="Data Upload", icon=":material/upload_file:", url_path="upload"),
			st.Page(_navigation_page, title="Settings", icon=":material/settings:", url_path="settings"),
		],
	},
	position="sidebar",
	expanded=True,
)
navigation.run()
page = navigation.title

with st.sidebar:
	st.markdown("---")
	st.markdown("### Dashboard filters")
	if page == "Dashboard Overview":
		date_end = min(max_event_date, today)
		date_start = max(min_event_date, date_end - timedelta(days=29))
	else:
		period_options = ["Today", "Last 7 Days", "Last 30 Days", "Last 3 Months", "Custom Range", "Daily", "Weekly", "Monthly", "Yearly"]
		period = st.selectbox("Reporting period", period_options, index=2)
		if period == "Today" or period == "Daily":
			date_start = date_end = today
		elif period in {"Last 7 Days", "Weekly"}:
			date_start, date_end = today - timedelta(days=6), today
		elif period == "Last 30 Days":
			date_start, date_end = today - timedelta(days=29), today
		elif period == "Last 3 Months":
			date_start, date_end = (pd.Timestamp(today) - pd.DateOffset(months=3)).date(), today
		elif period == "Monthly":
			date_start, date_end = today.replace(day=1), today
		elif period == "Yearly":
			date_start, date_end = today.replace(month=1, day=1), today
		else:
			custom_end = max(min_event_date, min(max_event_date, today))
			custom_start = max(min_event_date, custom_end - timedelta(days=29))
			selected_range = st.date_input(
				"Date range",
				value=(custom_start, custom_end),
				min_value=min_event_date,
				max_value=max_event_date,
			)
			if isinstance(selected_range, tuple) and len(selected_range) == 2:
				date_start, date_end = selected_range
			else:
				date_start = date_end = selected_range
	department_filter = st.multiselect("Department", departments_in_data, default=departments_in_data)
	gender_options = sorted(records["gender"].dropna().unique().tolist())
	gender_filter = st.selectbox("Gender", ["All genders", *gender_options])
	total_beds = st.number_input(
		"Staffed bed capacity",
		min_value=1,
		max_value=5000,
		value=240,
		step=5,
		help="Planning value used for the occupancy calculation. Set this to your facility's actual staffed capacity.",
	)
	st.caption("Capacity is configurable for the facility. Data is stored locally in SQLite.")

header_left, header_notifications, header_profile = st.columns([5.5, 1.6, 1.7])
with header_left:
	st.markdown("## Welcome back")
	st.markdown(f"<div class='source-note'>{today:%A, %B %d, %Y} · {data_source}</div>", unsafe_allow_html=True)
with header_notifications:
	with st.popover("Notifications", icon=":material/notifications:"):
		st.markdown("#### Notifications")
		st.caption("No notification service is connected to this local dashboard.")
with header_profile:
	st.markdown("<div class='profile-chip'>Operations admin</div>", unsafe_allow_html=True)
search_query = st.text_input(
	"Search patients, diagnosis, or department",
	placeholder="Search patients, diagnoses, departments...",
	label_visibility="collapsed",
)

if page == "Dashboard Overview":
	date_filter_column, date_range_column = st.columns([1, 2])
	with date_filter_column:
		overview_period = st.selectbox(
			"Date filter",
			["Today", "Last 7 Days", "Last 30 Days", "Monthly", "Custom Date Range"],
			index=2,
			key="overview_date_filter",
		)
	if overview_period == "Today":
		date_start = date_end = today
	elif overview_period == "Last 7 Days":
		date_start, date_end = today - timedelta(days=6), today
	elif overview_period == "Last 30 Days":
		date_start, date_end = today - timedelta(days=29), today
	elif overview_period == "Monthly":
		date_start, date_end = today.replace(day=1), today
	else:
		custom_end = max(min_event_date, min(max_event_date, today))
		custom_start = max(min_event_date, custom_end - timedelta(days=29))
		with date_range_column:
			selected_range = st.date_input(
				"Custom date range",
				value=(custom_start, custom_end),
				min_value=min_event_date,
				max_value=max_event_date,
				key="overview_custom_date_range",
			)
		if isinstance(selected_range, tuple) and len(selected_range) == 2:
			date_start, date_end = selected_range
		else:
			date_start = date_end = selected_range

st.markdown(
	f"<div class='top-header'><div class='eyebrow'>NORTHSTAR HEALTH · PATIENT INTELLIGENCE</div><h1 style='margin:3px 0'>{page}</h1><div class='source-note'>{date_start:%b %d, %Y} — {date_end:%b %d, %Y} · De-identified reporting view</div></div>",
	unsafe_allow_html=True,
)


if department_filter:
	filtered = records[records["department"].isin(department_filter)].copy()
	selected_beds = sum(allocate_beds(int(total_beds), departments_in_data).get(name, 0) for name in department_filter)
else:
	filtered = records.copy()
	selected_beds = int(total_beds)
if gender_filter != "All genders":
	filtered = filtered[filtered["gender"] == gender_filter]
if search_query:
	searchable = filtered[["patient_id", "department", "diagnosis_category", "treatment_status", "gender"]].astype(str)
	searchable["patient_name"] = filtered["patient_id"].str.replace("P-", "Patient ", regex=False)
	search_mask = searchable.apply(
		lambda column: column.str.contains(re.escape(search_query), case=False, na=False)
	).any(axis=1)
	filtered = filtered[search_mask]
admission_mask = filtered["admission_date"].dt.date.between(date_start, date_end)
discharge_mask = filtered["discharge_date"].notna() & filtered["discharge_date"].dt.date.between(date_start, date_end)
admissions = filtered[admission_mask].copy()
discharges = filtered[discharge_mask].copy()
visible_records = filtered[admission_mask | discharge_mask].copy()
stay_days = (discharges["discharge_date"] - discharges["admission_date"]).dt.days.clip(lower=0)
patient_count = admissions["patient_id"].nunique()
admission_count = len(admissions)
discharge_count = len(discharges)
positive_feedback = admissions["satisfaction"].ge(4).sum()
feedback_count = admissions["satisfaction"].notna().sum()
readmitted_count = discharges["readmitted"].sum()
occupied_mask = filtered["admission_date"].dt.date.le(date_end) & (
	filtered["discharge_date"].isna() | filtered["discharge_date"].dt.date.gt(date_end)
)
occupied_beds = int(filtered.loc[occupied_mask, "patient_id"].nunique())
vacant_beds = max(int(selected_beds) - occupied_beds, 0)
occupancy_rate = rate(occupied_beds, int(selected_beds))
readmission_rate = rate(readmitted_count, discharge_count)
average_stay = float(stay_days.mean()) if not stay_days.empty else 0.0
satisfaction_rate = rate(positive_feedback, feedback_count)
admission_rate = rate(admission_count, patient_count)

if filtered.empty:
	st.info("No patient records match these dates and filters. Adjust the reporting period, department, gender, or search.")


def status_style(value: str) -> str:
	styles = {
		"Admitted": "color:#087B72;background-color:#E4F4F1;font-weight:600",
		"Discharged": "color:#245F92;background-color:#EAF3FA;font-weight:600",
		"Pending": "color:#9A6A1D;background-color:#FBF2DF;font-weight:600",
	}
	return styles.get(value, "")


def render_patient_table(data: pd.DataFrame, key: str, filter_status: bool = False) -> None:
	view = patient_table(data)
	if filter_status:
		available_statuses = sorted(view["Patient Status"].unique().tolist())
		selected_statuses = st.multiselect(
			"Patient status",
			available_statuses,
			default=available_statuses,
			key=f"{key}_status",
		)
		view = view[view["Patient Status"].isin(selected_statuses)]
	if view.empty:
		st.info("No patient records match this view and its filters.")
		return
	sort_column = st.selectbox(
		"Sort records by",
		view.columns.tolist(),
		index=5,
		key=f"{key}_sort",
	)
	sort_direction = st.radio(
		"Sort direction",
		["Newest first", "Oldest first"],
		horizontal=True,
		key=f"{key}_direction",
	)
	view = view.sort_values(sort_column, ascending=sort_direction == "Oldest first", na_position="last")
	styled_view = view.style.map(status_style, subset=["Patient Status"])
	st.dataframe(styled_view, hide_index=True, width="stretch", height=430)
	csv_column, excel_column = st.columns(2)
	with csv_column:
		st.download_button(
			"Download filtered CSV",
			data=view.to_csv(index=False).encode("utf-8"),
			file_name=f"{key}_report.csv",
			mime="text/csv",
			key=f"{key}_csv",
			width="stretch",
		)
	with excel_column:
		st.download_button(
			"Download filtered Excel",
			data=excel_bytes(view, "Patient report"),
			file_name=f"{key}_report.xlsx",
			mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
			key=f"{key}_excel",
			width="stretch",
		)


if page == "Patient Admissions":
	st.markdown("#### Admission activity")
	metric_columns = st.columns(3)
	metric_columns[0].metric("Admissions in period", f"{admission_count:,}")
	metric_columns[1].metric("Unique patients", f"{patient_count:,}")
	metric_columns[2].metric("Departments represented", f"{admissions['department'].nunique():,}")
	render_patient_table(admissions, "admissions")

elif page == "Patient Discharges":
	st.markdown("#### Discharge activity")
	metric_columns = st.columns(3)
	metric_columns[0].metric("Discharges in period", f"{discharge_count:,}")
	metric_columns[1].metric("Average length of stay", f"{average_stay:.1f} days")
	metric_columns[2].metric("Readmitted patients", f"{int(readmitted_count):,}")
	render_patient_table(discharges, "discharges")

elif page == "Bed Management":
	st.markdown("#### Current staffed-bed position")
	bed_columns = st.columns(3)
	bed_columns[0].metric("Staffed capacity", f"{int(selected_beds):,}")
	bed_columns[1].metric("Occupied beds", f"{occupied_beds:,}")
	bed_columns[2].metric("Available beds", f"{vacant_beds:,}")
	st.progress(min(occupancy_rate / 100, 1.0), text=f"{occupancy_rate:.1f}% occupancy at period end")
	department_summary = build_department_summary(
		filtered, admissions, discharges, date_end, int(total_beds), departments_in_data
	)
	bed_chart_data = department_summary.copy()
	bed_chart_data["Available beds"] = (
		bed_chart_data["Bed capacity"] - bed_chart_data["Occupied beds"]
	).clip(lower=0)
	bed_chart = go.Figure()
	bed_chart.add_bar(name="Occupied", x=bed_chart_data["Department"], y=bed_chart_data["Occupied beds"], marker_color=COLORS["teal"])
	bed_chart.add_bar(name="Available", x=bed_chart_data["Department"], y=bed_chart_data["Available beds"], marker_color=COLORS["light_blue"])
	bed_chart.update_layout(barmode="stack", title="Bed allocation by department", yaxis_title="Beds", xaxis_title="")
	st.plotly_chart(apply_chart_style(bed_chart), width="stretch", config={"displaylogo": False})
	st.dataframe(department_summary[["Department", "Occupied beds", "Bed capacity", "Occupancy"]], hide_index=True, width="stretch")

elif page == "Healthcare Analytics":
	st.markdown("#### Patient flow and outcomes")
	chart_left, chart_right = st.columns(2)
	daily_admissions = admissions.groupby(admissions["admission_date"].dt.date).size().reset_index(name="Admissions")
	daily_admissions.columns = ["Date", "Admissions"]
	figure = px.line(daily_admissions, x="Date", y="Admissions", markers=True, title="Daily patient admissions", color_discrete_sequence=[COLORS["teal"]])
	with chart_left:
		st.plotly_chart(apply_chart_style(figure), width="stretch", config={"displaylogo": False})
	monthly_stats = admissions.assign(Month=admissions["admission_date"].dt.to_period("M").astype(str)).groupby("Month").size().reset_index(name="Admissions")
	figure = px.bar(monthly_stats, x="Month", y="Admissions", title="Monthly admissions", color_discrete_sequence=[COLORS["blue"]])
	with chart_right:
		st.plotly_chart(apply_chart_style(figure), width="stretch", config={"displaylogo": False})
	chart_left, chart_right = st.columns(2)
	discharge_trend = discharges.assign(Month=discharges["discharge_date"].dt.to_period("M").astype(str)).groupby("Month").size().reset_index(name="Discharges")
	figure = px.line(discharge_trend, x="Month", y="Discharges", markers=True, title="Monthly discharges", color_discrete_sequence=[COLORS["coral"]])
	with chart_left:
		st.plotly_chart(apply_chart_style(figure), width="stretch", config={"displaylogo": False})
	readmission_by_department = discharges.groupby("department")["readmitted"].sum().reset_index(name="Readmissions")
	figure = px.bar(readmission_by_department, x="department", y="Readmissions", title="Readmissions by department", color="department", color_discrete_sequence=CHART_COLORS)
	figure.update_layout(showlegend=False)
	with chart_right:
		st.plotly_chart(apply_chart_style(figure), width="stretch", config={"displaylogo": False})
	chart_left, chart_right = st.columns(2)
	feedback = admissions.dropna(subset=["satisfaction"]).copy()
	if not feedback.empty:
		feedback["Positive feedback"] = feedback["satisfaction"].ge(4).astype(int)
		feedback_by_department = feedback.groupby("department")["Positive feedback"].mean().mul(100).reset_index(name="Positive feedback (%)")
	else:
		feedback_by_department = pd.DataFrame(columns=["department", "Positive feedback (%)"])
	figure = px.bar(feedback_by_department, x="department", y="Positive feedback (%)", title="Patient satisfaction by department", color_discrete_sequence=[COLORS["teal"]])
	with chart_left:
		st.plotly_chart(apply_chart_style(figure), width="stretch", config={"displaylogo": False})
	department_distribution = admissions.groupby("department").size().reset_index(name="Patients")
	figure = px.pie(department_distribution, names="department", values="Patients", title="Department patient mix", hole=0.4, color_discrete_sequence=CHART_COLORS)
	with chart_right:
		st.plotly_chart(apply_chart_style(figure), width="stretch", config={"displaylogo": False})

elif page == "KPI Reports":
	st.markdown("#### Performance indicators")
	kpi_report = pd.DataFrame(
		[
			{"Indicator": "Total Patients", "Value": patient_count, "Calculation": "Unique patients admitted in selected period"},
			{"Indicator": "Total Admissions", "Value": admission_count, "Calculation": "Admissions with admission date in selected period"},
			{"Indicator": "Total Discharges", "Value": discharge_count, "Calculation": "Discharges with discharge date in selected period"},
			{"Indicator": "Available Beds", "Value": vacant_beds, "Calculation": "Staffed capacity minus occupied beds at period end"},
			{"Indicator": "Bed Occupancy Rate", "Value": round(occupancy_rate, 1), "Calculation": "Occupied beds / staffed capacity x 100"},
			{"Indicator": "Readmission Rate", "Value": round(readmission_rate, 1), "Calculation": "Readmitted discharges / total discharges x 100"},
			{"Indicator": "Average Length of Stay", "Value": round(average_stay, 1), "Calculation": "Stay days for discharged patients / discharges"},
			{"Indicator": "Patient Satisfaction", "Value": round(satisfaction_rate, 1), "Calculation": "Feedback scores >= 4 / all feedback scores x 100"},
			{"Indicator": "Admission Rate", "Value": round(admission_rate, 1), "Calculation": "Total admissions / unique patients x 100"},
		]
	)
	st.dataframe(kpi_report, hide_index=True, width="stretch")
	csv_column, excel_column = st.columns(2)
	with csv_column:
		st.download_button("Download KPI report (CSV)", kpi_report.to_csv(index=False).encode("utf-8"), "hospital_kpi_report.csv", "text/csv", width="stretch")
	with excel_column:
		st.download_button("Download KPI report (Excel)", excel_bytes(kpi_report, "KPI report"), "hospital_kpi_report.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", width="stretch")

elif page == "Data Upload":
	st.markdown("#### Add de-identified patient records")
	st.info("Uploads are appended to the existing SQLite dataset. Existing patient records are not replaced or deleted.")
	uploaded_file = st.file_uploader("Choose a CSV or Excel file", type=["csv", "xlsx", "xls"])
	st.caption("Required columns: age, gender, department, admission_date. Optional: discharge_date, diagnosis, treatment_status, readmitted, satisfaction.")
	if uploaded_file is not None and st.button("Validate and append records", type="primary", width="stretch"):
		try:
			imported = normalize_upload(uploaded_file)
			added_count = append_import(imported)
			st.success(f"Added {added_count:,} de-identified records. Existing records were preserved.")
			st.rerun()
		except Exception as error:
			st.error(f"Upload could not be imported: {error}")
	st.caption("Original patient names and source identifiers are not stored. Generated IDs are assigned for display only.")

elif page == "Settings":
	st.markdown("#### Local data and capacity settings")
	setting_columns = st.columns(3)
	setting_columns[0].metric("Stored admission records", f"{len(records):,}")
	setting_columns[1].metric("Departments", f"{records['department'].nunique():,}")
	setting_columns[2].metric("Staffed bed capacity", f"{int(total_beds):,}")
	st.caption(f"Dataset: {data_source}. Storage: local SQLite database. Current reporting filters and capacity can be changed in the sidebar.")
	st.markdown("**Privacy**")
	st.write("Uploaded source names and identifiers are discarded during normalization. Patient labels are generated locally for display.")
	if data_source == "Synthetic demonstration data":
		if st.button("Regenerate synthetic demo data", width="stretch"):
			save_records(create_synthetic_data(), "Synthetic demonstration data")
			st.rerun()
	else:
		st.info("Synthetic data reset is unavailable while imported records are present, to protect existing patient data.")


if page == "Dashboard Overview":
	st.markdown("#### Operational snapshot")
	kpis = [
		("Total patients", f"{patient_count:,}", "Unique patients admitted in period", "👥"),
		("Patient admissions", f"{admission_count:,}", "Admissions in selected period", "🩺"),
		("Patient discharges", f"{discharge_count:,}", "Discharges in selected period", "↗"),
		("Available beds", f"{vacant_beds:,}", f"{int(selected_beds):,} staffed beds", "🛏️"),
		("Occupied beds", f"{occupied_beds:,}", "Occupied at period end", "🏥"),
		("Bed occupancy rate", f"{occupancy_rate:.1f}%", "Occupied beds / staffed capacity", "◉"),
		("Readmission rate", f"{readmission_rate:.1f}%", f"{readmitted_count:,} readmitted of {discharge_count:,} discharged", "↩"),
		("Average length of stay", f"{average_stay:.1f} days", "Completed stays in selected period", "⏱️"),
		("Patient satisfaction", f"{satisfaction_rate:.1f}%", f"{positive_feedback:,} positive of {feedback_count:,} responses", "☺"),
	]
	for row_start in range(0, len(kpis), 3):
		kpi_columns = st.columns(3)
		for column, (label, value, help_text, icon) in zip(kpi_columns, kpis[row_start : row_start + 3]):
			with column:
				st.metric(f"{icon} {label}", value, help=help_text)
	st.caption(f"Admission rate: {admission_rate:.1f} admissions per 100 unique patients; repeat admissions can exceed 100%. Occupancy uses occupied beds ÷ staffed bed capacity.")

	st.markdown("#### Admissions and department mix")
	chart_left, chart_right = st.columns(2)
	daily = admissions.groupby(admissions["admission_date"].dt.date).size().rename("Admissions").reset_index(name="Admissions")
	if not daily.empty:
		daily = daily.rename(columns={"admission_date": "Date"})
		daily_figure = px.line(daily, x="Date", y="Admissions", markers=True, title="Daily patient admissions", color_discrete_sequence=[COLORS["teal"]])
	else:
		daily_figure = px.line(title="Daily patient admissions")
	with chart_left:
		st.plotly_chart(apply_chart_style(daily_figure), width="stretch", config={"displaylogo": False})
	with chart_right:
		dept_counts = admissions.groupby("department").size().reset_index(name="Patients").sort_values("Patients", ascending=False)
		department_figure = px.bar(dept_counts, x="department", y="Patients", title="Department-wise patients", color="department", color_discrete_sequence=CHART_COLORS, text="Patients")
		department_figure.update_layout(showlegend=False)
		department_figure.update_traces(textposition="outside", hovertemplate="<b>%{x}</b><br>Patients: %{y}<extra></extra>")
		department_figure.update_xaxes(title_text="", tickangle=-15)
		department_figure.update_yaxes(title_text="Patients")
		st.plotly_chart(apply_chart_style(department_figure), width="stretch", config={"displaylogo": False})

	st.markdown("#### Patient flow and feedback")
	chart_left, chart_right = st.columns(2)
	monthly_admissions = admissions.assign(Month=admissions["admission_date"].dt.to_period("M").astype(str)).groupby("Month").size().reset_index(name="Admissions")
	monthly_discharges = discharges.assign(Month=discharges["discharge_date"].dt.to_period("M").astype(str)).groupby("Month").size().reset_index(name="Discharges")
	monthly = monthly_admissions.merge(monthly_discharges, on="Month", how="outer").fillna(0)
	monthly_trends = monthly.melt(id_vars="Month", var_name="Activity", value_name="Patients")
	monthly_figure = px.bar(monthly_trends, x="Month", y="Patients", color="Activity", barmode="group", title="Monthly admissions and discharges", color_discrete_map={"Admissions": COLORS["blue"], "Discharges": COLORS["teal"]}, text="Patients")
	monthly_figure.update_traces(textposition="outside", hovertemplate="<b>%{x}</b><br>%{fullData.name}: %{y}<extra></extra>")
	with chart_left:
		st.plotly_chart(apply_chart_style(monthly_figure), width="stretch", config={"displaylogo": False})
	with chart_right:
		department_distribution = admissions.groupby("department").size().reset_index(name="Patients")
		pie_figure = px.pie(department_distribution, names="department", values="Patients", title="Patient distribution", color_discrete_sequence=CHART_COLORS, hole=0.52)
		pie_figure.update_traces(textinfo="label+percent", hovertemplate="<b>%{label}</b><br>Patients: %{value}<br>Share: %{percent}<extra></extra>")
		st.plotly_chart(apply_chart_style(pie_figure), width="stretch", config={"displaylogo": False})

	chart_left, chart_right = st.columns(2)
	with chart_left:
		bed_figure = go.Figure(data=[go.Pie(labels=["Occupied beds", "Available beds"], values=[occupied_beds, vacant_beds], hole=0.76, marker_colors=[COLORS["teal"], COLORS["light_blue"]], sort=False, textinfo="label+value", hovertemplate="<b>%{label}</b><br>Beds: %{value}<extra></extra>")])
		bed_figure.update_layout(title="Bed occupancy vs available beds", annotations=[dict(text=f"{occupancy_rate:.1f}%<br>occupied", x=0.5, y=0.5, showarrow=False, font=dict(size=18, color=COLORS["navy"]))])
		st.plotly_chart(apply_chart_style(bed_figure), width="stretch", config={"displaylogo": False})
	with chart_right:
		department_summary = build_department_summary(
			filtered, admissions, discharges, date_end, int(total_beds), departments_in_data
		)
		if department_filter:
			department_summary = department_summary[department_summary["Department"].isin(department_filter)]
		department_comparison = department_summary.melt(
			id_vars="Department",
			value_vars=["Patients", "Admissions", "Discharges"],
			var_name="Measure",
			value_name="Count",
		)
		performance_figure = px.bar(
			department_comparison,
			x="Department",
			y="Count",
			color="Measure",
			barmode="group",
			text="Count",
			title="Department performance comparison",
			color_discrete_map={"Patients": COLORS["navy"], "Admissions": COLORS["teal"], "Discharges": COLORS["blue"]},
		)
		performance_figure.update_traces(textposition="outside", hovertemplate="<b>%{x}</b><br>%{fullData.name}: %{y}<extra></extra>")
		performance_figure.update_xaxes(title_text="")
		performance_figure.update_yaxes(title_text="Patient activity")
		st.plotly_chart(apply_chart_style(performance_figure), width="stretch", config={"displaylogo": False})

	chart_left, chart_right = st.columns(2)
	with chart_left:
		trend_data = discharges.copy()
		if not trend_data.empty:
			span_days = (date_end - date_start).days
			trend_frequency = "D" if span_days <= 7 else "W-SUN" if span_days <= 90 else "M"
			trend_periods = trend_data["discharge_date"].dt.to_period(trend_frequency)
			trend_format = "%b %Y" if trend_frequency == "M" else "%b %d"
			trend_data["period"] = trend_periods.dt.start_time.dt.strftime(trend_format)
			trend_data = trend_data.groupby("period").agg(readmissions=("readmitted", "sum"), discharges=("patient_id", "size")).reset_index()
			trend_data["Readmission rate"] = (trend_data["readmissions"] / trend_data["discharges"] * 100).round(1)
		else:
			trend_data = pd.DataFrame(columns=["period", "readmissions", "discharges", "Readmission rate"])
		trend_figure = px.area(trend_data, x="period", y="readmissions", title="Patient readmission trends", color_discrete_sequence=[COLORS["coral"]], custom_data=["discharges", "Readmission rate"])
		trend_figure.update_traces(hovertemplate="<b>%{x}</b><br>Readmissions: %{y}<br>Discharges: %{customdata[0]}<br>Readmission rate: %{customdata[1]:.1f}%<extra></extra>")
		trend_figure.update_xaxes(title_text="", tickangle=0)
		trend_figure.update_yaxes(title_text="Readmissions")
		st.plotly_chart(apply_chart_style(trend_figure), width="stretch", config={"displaylogo": False})
	with chart_right:
		feedback = admissions.dropna(subset=["satisfaction"]).copy()
		if not feedback.empty:
			feedback["positive"] = feedback["satisfaction"].ge(4).astype(int)
			satisfaction_by_department = feedback.groupby("department")["positive"].mean().mul(100).reset_index(name="Positive feedback (%)")
		else:
			satisfaction_by_department = pd.DataFrame(columns=["department", "Positive feedback (%)"])
		satisfaction_figure = px.bar(satisfaction_by_department.sort_values("Positive feedback (%)"), x="Positive feedback (%)", y="department", orientation="h", title="Patient satisfaction by department", color_discrete_sequence=[COLORS["teal"]], text="Positive feedback (%)")
		satisfaction_figure.update_traces(texttemplate="%{text:.0f}%", textposition="outside", hovertemplate="<b>%{y}</b><br>Positive feedback: %{x:.1f}%<extra></extra>")
		satisfaction_figure.update_xaxes(title_text="", range=[0, 110])
		satisfaction_figure.update_yaxes(title_text="")
		st.plotly_chart(apply_chart_style(satisfaction_figure), width="stretch", config={"displaylogo": False})

	st.markdown("#### Daily patient flow and status overview")
	chart_left, chart_right = st.columns(2)
	daily_admission_counts = admissions.groupby(admissions["admission_date"].dt.date).size().rename_axis("Date").reset_index(name="Admissions")
	daily_discharge_counts = discharges.groupby(discharges["discharge_date"].dt.date).size().rename_axis("Date").reset_index(name="Discharges")
	daily_flow = daily_admission_counts.merge(daily_discharge_counts, on="Date", how="outer").fillna(0).sort_values("Date")
	daily_flow_figure = go.Figure()
	daily_flow_figure.add_trace(
		go.Scatter(
			x=daily_flow["Date"],
			y=daily_flow["Admissions"],
			mode="lines+markers",
			name="Admissions",
			line=dict(color=COLORS["blue"], width=2),
			fill="tozeroy",
			fillcolor="rgba(90,169,214,0.18)",
			hovertemplate="<b>%{x|%b %d, %Y}</b><br>Admissions: %{y:.0f}<extra></extra>",
		)
	)
	daily_flow_figure.add_trace(
		go.Scatter(
			x=daily_flow["Date"],
			y=daily_flow["Discharges"],
			mode="lines+markers",
			name="Discharges",
			line=dict(color=COLORS["coral"], width=2),
			hovertemplate="<b>%{x|%b %d, %Y}</b><br>Discharges: %{y:.0f}<extra></extra>",
		)
	)
	daily_flow_figure.update_layout(title="Daily patient flow", xaxis_title="", yaxis_title="Patients")
	with chart_left:
		st.plotly_chart(apply_chart_style(daily_flow_figure), width="stretch", config={"displaylogo": False})
	status_counts = patient_status(visible_records).value_counts().reindex(
		["Admitted", "Discharged", "Pending"], fill_value=0
	)
	status_figure = go.Figure(
		data=[
			go.Pie(
				labels=status_counts.index.tolist(),
				values=status_counts.tolist(),
				hole=0.28,
				marker_colors=[COLORS["teal"], COLORS["blue"], COLORS["coral"]],
				textinfo="label+value+percent",
				hovertemplate="<b>%{label}</b><br>Patients: %{value}<br>Share: %{percent}<extra></extra>",
			)
		]
	)
	status_figure.update_layout(title="Patient status overview")
	with chart_right:
		st.plotly_chart(apply_chart_style(status_figure), width="stretch", config={"displaylogo": False})

	st.markdown("#### Recent patient activity")
	recent_admission_column, recent_discharge_column = st.columns(2)
	with recent_admission_column:
		st.markdown("##### Recent admissions")
		recent_admissions = admissions.sort_values("admission_date", ascending=False).head(5)
		if recent_admissions.empty:
			st.info("No admissions in this date range.")
		else:
			st.dataframe(patient_table(recent_admissions), hide_index=True, width="stretch", height=240)
	with recent_discharge_column:
		st.markdown("##### Recent discharges")
		recent_discharges = discharges.sort_values("discharge_date", ascending=False).head(5)
		if recent_discharges.empty:
			st.info("No discharges in this date range.")
		else:
			st.dataframe(patient_table(recent_discharges), hide_index=True, width="stretch", height=240)

	st.markdown("#### Department performance and bed availability")
	department_column, bed_column = st.columns(2)
	with department_column:
		st.markdown("##### Department performance")
		st.dataframe(
			department_summary[["Department", "Patients", "Admissions", "Discharges", "Occupancy"]],
			hide_index=True,
			width="stretch",
		)
	with bed_column:
		st.markdown("##### Bed availability summary")
		bed_summary = department_summary[["Department", "Occupied beds", "Bed capacity"]].copy()
		bed_summary["Available beds"] = (bed_summary["Bed capacity"] - bed_summary["Occupied beds"]).clip(lower=0)
		st.dataframe(bed_summary, hide_index=True, width="stretch")

	st.markdown("#### Patient status overview")
	status_columns = st.columns(3)
	for column, status in zip(status_columns, status_counts.index):
		with column:
			st.metric(status, f"{int(status_counts[status]):,}")

elif page == "Department Analysis":
	st.markdown("#### Department performance")
	summary_rows = []
	for department in sorted(set(DEPARTMENTS) | set(departments_in_data)):
		department_admissions = admissions[admissions["department"] == department]
		department_discharges = discharges[discharges["department"] == department]
		active = filtered[
			(filtered["department"] == department)
			& filtered["admission_date"].dt.date.le(date_end)
			& (filtered["discharge_date"].isna() | filtered["discharge_date"].dt.date.gt(date_end))
		]
		capacity = allocate_beds(int(total_beds), departments_in_data).get(department, 0)
		scores = department_admissions["satisfaction"].dropna()
		summary_rows.append(
			{
				"Department": department,
				"Patients": department_admissions["patient_id"].nunique(),
				"Admissions": len(department_admissions),
				"Discharges": len(department_discharges),
				"Occupied beds": active["patient_id"].nunique(),
				"Bed capacity": capacity,
				"Occupancy": f"{rate(active['patient_id'].nunique(), capacity):.1f}%",
				"Positive feedback": f"{rate((scores >= 4).sum(), scores.notna().sum()):.1f}%",
				"Avg. stay": f"{((department_discharges['discharge_date'] - department_discharges['admission_date']).dt.days.mean() if len(department_discharges) else 0):.1f} days",
			}
		)
	department_summary = pd.DataFrame(summary_rows)
	st.dataframe(department_summary, hide_index=True, width="stretch")
	department_tabs = st.tabs(department_summary["Department"].tolist())
	for tab, department in zip(department_tabs, department_summary["Department"]):
		with tab:
			department_row = department_summary[department_summary["Department"] == department].iloc[0]
			metric_columns = st.columns(4)
			metric_columns[0].metric("Patients", f"{int(department_row['Patients']):,}")
			metric_columns[1].metric("Admissions", f"{int(department_row['Admissions']):,}")
			metric_columns[2].metric("Discharges", f"{int(department_row['Discharges']):,}")
			metric_columns[3].metric("Bed occupancy", department_row["Occupancy"])
	report_csv, report_excel = st.columns(2)
	with report_csv:
		st.download_button("Download department report (CSV)", department_summary.to_csv(index=False).encode("utf-8"), "department_performance.csv", "text/csv", width="stretch")
	with report_excel:
		st.download_button("Download department report (Excel)", excel_bytes(department_summary, "Departments"), "department_performance.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", width="stretch")
	st.markdown("#### Admission volume and bed use")
	chart_left, chart_right = st.columns(2)
	with chart_left:
		dept_admissions = admissions.groupby("department").size().reset_index(name="Admissions")
		figure = px.bar(dept_admissions.sort_values("Admissions"), x="Admissions", y="department", orientation="h", title="Admissions by department", color="department", color_discrete_sequence=CHART_COLORS)
		figure.update_layout(showlegend=False)
		figure.update_xaxes(title_text="")
		figure.update_yaxes(title_text="")
		st.plotly_chart(apply_chart_style(figure), width="stretch", config={"displaylogo": False})
	with chart_right:
		dept_occupied = filtered[
			filtered["admission_date"].dt.date.le(date_end)
			& (filtered["discharge_date"].isna() | filtered["discharge_date"].dt.date.gt(date_end))
		].groupby("department")["patient_id"].nunique().reset_index(name="Occupied beds")
		figure = px.bar(dept_occupied.sort_values("Occupied beds"), x="Occupied beds", y="department", orientation="h", title="Occupied beds by department", color="department", color_discrete_sequence=CHART_COLORS)
		figure.update_layout(showlegend=False)
		figure.update_xaxes(title_text="")
		figure.update_yaxes(title_text="")
		st.plotly_chart(apply_chart_style(figure), width="stretch", config={"displaylogo": False})
	st.caption("Department bed capacity is allocated proportionally from the staffed capacity configured in the sidebar. Update it to reflect facility operations.")

elif page == "Patient Management":
	st.markdown("#### De-identified patient records")
	st.caption("Generated patient labels are used for display. Uploaded names and source identifiers are not retained.")
	render_patient_table(visible_records, "patient_management", filter_status=True)
