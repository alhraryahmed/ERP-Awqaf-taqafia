"""Public, read-only API for the external website.

All endpoints allow guests and only return display-safe fields.
Base URL: /api/method/taq_it.api.website.<function>
"""

import frappe
from frappe.utils import cint, getdate, today

CANCELLED_STATE = "نشاط ملغي"
MAX_PAGE_LENGTH = 100


def _preacher_gender_counts():
	"""Count active male/female preachers from the waed_info gender field."""
	filters = {"docstatus": ["<", 2]}
	if not frappe.db.has_column("waed_info", "gender"):
		return {"male_preachers": frappe.db.count("waed_info", filters), "female_preachers": 0}

	# `gender` is a Link field. Classify each linked record by its display value
	# when available, and also support legacy sites that store labels directly.
	gender_doctype = frappe.get_meta("waed_info").get_field("gender").options
	gender_rows = frappe.get_all(gender_doctype, fields=["name"], as_list=True)
	labels = {"male": {"male", "ذكر", "واعظ"}, "female": {"female", "أنثى", "واعظة"}}
	fields = {field.fieldname for field in frappe.get_meta(gender_doctype).fields}
	display_field = next((field for field in ("gender_name", "gender", "name") if field in fields), "name")
	values_by_name = {
		str(name).strip().casefold(): str(label or name).strip().casefold()
		for name, in gender_rows
		for label in [frappe.db.get_value(gender_doctype, name, display_field)]
	}
	male_values = {name for name, label in values_by_name.items() if label in labels["male"]}
	female_values = {name for name, label in values_by_name.items() if label in labels["female"]}
	male_values.update(labels["male"])
	female_values.update(labels["female"])

	return {
		# The existing preacher dashboard treats blank gender as male; preserve that
		# rule here so the homepage agrees with its reported total (306).
		"male_preachers": frappe.db.count("waed_info", {**filters, "gender": ["in", list(male_values)]})
		+ frappe.db.count("waed_info", {**filters, "gender": ["is", "not set"]}),
		"female_preachers": frappe.db.count("waed_info", {**filters, "gender": ["in", list(female_values)]}),
	}


def _page(limit, start):
	return min(cint(limit) or 20, MAX_PAGE_LENGTH), max(cint(start), 0)


def _department_names(names):
	names = {n for n in names if n}
	if not names:
		return {}
	return dict(
		frappe.get_all(
			"Department", filters={"name": ["in", list(names)]}, fields=["name", "department_name"], as_list=True
		)
	)


def _location_coords(loc_json):
	"""Return [lat, lng] from a Geolocation field, or None."""
	try:
		point = frappe.parse_json(loc_json)["features"][0]["geometry"]["coordinates"]
		return [point[1], point[0]]
	except Exception:
		return None


def _activity_filters(category=None, office=None, from_date=None, to_date=None, significant=None):
	filters = [["workflow_state_wa", "!=", CANCELLED_STATE], ["docstatus", "<", 2]]
	if category:
		filters.append(["ty", "=", category])
	if office:
		filters.append(["mak", "=", office])
	if from_date:
		filters.append(["da", ">=", getdate(from_date)])
	if to_date:
		filters.append(["da", "<=", getdate(to_date)])
	if cint(significant):
		filters.append(["significant_event", "=", 1])
	return filters


def _serialize_activities(rows):
	activity_ids = [r.name for r in rows if r.name]
	titles = dict(
		frappe.get_all(
			"mak_taq",
			filters={"name": ["in", [r.en for r in rows if r.en] or [""]]},
			fields=["name", "en_mak"],
			as_list=True,
		)
	)
	offices = _department_names(r.mak for r in rows)
	sessions = frappe.get_all(
		"Active Taq Preachers",
		filters={"parent": ["in", activity_ids or [""]], "parenttype": "active_taq"},
		fields=["parent", "preacher", "title", "lecture_time", "lecture_duration"],
		order_by="idx asc",
	)
	preachers = _preacher_cards([s.preacher for s in sessions])
	sessions_by_activity = {}
	for session in sessions:
		person = preachers.get(session.preacher)
		if person:
			sessions_by_activity.setdefault(session.parent, []).append({
				"preacher": person,
				"topic": session.title,
				"time": session.lecture_time,
				"duration": session.lecture_duration,
			})
	return [
		{
			"id": r.name,
			"title": titles.get(r.en) or r.en,
			"assignment": getattr(r, "assignment_type", None),
			"route": getattr(r, "route", None),
			"category": r.ty,
			"office": offices.get(r.mak) or r.mak,
			"office_id": r.mak,
			"date": r.da,
			"location": r.locc,
			"status": r.workflow_state_wa,
			"significant": bool(r.significant_event),
			"live_stream_url": r.live_stream_url,
			"sessions": sessions_by_activity.get(r.name, []),
		}
		for r in rows
	]


ACTIVITY_LIST_FIELDS = [
	"name", "en", "ty", "mak", "da", "locc", "assignment_type", "route", "workflow_state_wa", "significant_event", "live_stream_url",
]


@frappe.whitelist(allow_guest=True, methods=["GET"])
def get_activities(
	limit=20, start=0, category=None, office=None, from_date=None, to_date=None, significant=None, approved_only=None, order="desc"
):
	limit, start = _page(limit, start)
	filters = _activity_filters(category, office, from_date, to_date, significant)
	if cint(approved_only):
		filters.extend([["docstatus", "=", 0], ["workflow_state_wa", "=", "تكليف معتمد"]])
	rows = frappe.get_all(
		"active_taq",
		filters=filters,
		fields=ACTIVITY_LIST_FIELDS,
		order_by="da asc" if order == "asc" else "da desc",
		limit_start=start,
		limit_page_length=limit,
	)
	return {
		"data": _serialize_activities(rows),
		"total": frappe.db.count("active_taq", filters),
		"limit": limit,
		"start": start,
	}


@frappe.whitelist(allow_guest=True, methods=["GET"])
def get_activity(id):
	doc = frappe.db.get_value("active_taq", id, ACTIVITY_LIST_FIELDS + ["target_audience", "over_view"], as_dict=True)
	if not doc or doc.workflow_state_wa == CANCELLED_STATE:
		raise frappe.DoesNotExistError

	activity = _serialize_activities([doc])[0]

	program = frappe.db.get_value("mak_taq", doc.en, ["da", "daa", "over_view", "target_audience"], as_dict=True) or {}
	activity.update(
		{
			"start_date": program.get("da") or doc.da,
			"end_date": program.get("daa"),
			"overview": program.get("over_view") or doc.over_view,
			"target_audience": program.get("target_audience") or doc.target_audience,
		}
	)

	if doc.locc:
		location = frappe.db.get_value("loc_taq", doc.locc, ["name_loc", "loc"], as_dict=True) or {}
		activity["location"] = location.get("name_loc") or doc.locc
		activity["coordinates"] = _location_coords(location.get("loc"))

	sessions = frappe.get_all(
		"Active Taq Preachers",
		filters={"parent": id, "parenttype": "active_taq"},
		fields=["preacher", "title", "lecture_time", "lecture_duration"],
		order_by="idx asc",
	)
	preachers = _preacher_cards([s.preacher for s in sessions])
	activity["sessions"] = [
		{
			"preacher": preachers.get(s.preacher),
			"topic": s.title,
			"time": s.lecture_time,
			"duration": s.lecture_duration,
		}
		for s in sessions
	]
	return activity


def _preacher_cards(ids):
	ids = [i for i in set(ids) if i]
	if not ids:
		return {}
	rows = frappe.get_all(
		"waed_info", filters={"name": ["in", ids]}, fields=["name", "namee", "office", "profile_picture"]
	)
	office_names = dict(frappe.get_all(
		"Offices", filters={"name": ["in", [r.office for r in rows if r.office] or [""]]},
		fields=["name", "office_name"], as_list=True
	))
	return {
		r.name: {"id": r.name, "name": r.namee, "office": office_names.get(r.office) or r.office, "photo": r.profile_picture} for r in rows
	}


@frappe.whitelist(allow_guest=True, methods=["GET"])
def get_preachers(limit=20, start=0, search=None, office=None):
	limit, start = _page(limit, start)
	filters = {"docstatus": ["<", 2]}
	if office:
		filters["office"] = office
	if search:
		filters["namee"] = ["like", f"%{search}%"]
	rows = frappe.get_all(
		"waed_info",
		filters=filters,
		fields=["name", "namee", "office", "profile_picture"],
		order_by="namee asc",
		limit_start=start,
		limit_page_length=limit,
	)
	office_names = dict(frappe.get_all(
		"Offices", filters={"name": ["in", [r.office for r in rows if r.office] or [""]]},
		fields=["name", "office_name"], as_list=True
	))
	return {
		"data": [{"id": r.name, "name": r.namee, "office": office_names.get(r.office) or r.office, "office_id": r.office, "photo": r.profile_picture} for r in rows],
		"total": frappe.db.count("waed_info", filters),
		"limit": limit,
		"start": start,
	}


@frappe.whitelist(allow_guest=True, methods=["GET"])
def get_preacher_offices():
	"""Return office choices used by preacher profiles."""
	return frappe.get_all("Offices", fields=["name as id", "office_name as title"], order_by="office_name asc")


@frappe.whitelist(allow_guest=True, methods=["GET"])
def get_categories():
	return frappe.get_all("tyac_taq", fields=["name as id", "na as title"], order_by="na asc")


@frappe.whitelist(allow_guest=True, methods=["GET"])
def get_offices():
	used = frappe.get_all("active_taq", filters={"mak": ["is", "set"]}, pluck="mak", distinct=True)
	names = _department_names(used)
	return [{"id": k, "title": v} for k, v in sorted(names.items(), key=lambda x: x[1] or "")]


@frappe.whitelist(allow_guest=True, methods=["GET"])
def get_locations():
	"""Locations with coordinates, for a map."""
	rows = frappe.get_all("loc_taq", fields=["name", "name_loc", "loc"])
	return [{"id": r.name, "title": r.name_loc, "coordinates": _location_coords(r.loc)} for r in rows]


@frappe.whitelist(allow_guest=True, methods=["GET"])
def get_homepage_activities():
	"""Return published homepage activities that are currently in their display period."""
	meta = frappe.get_meta("Homepage Activity")
	fields = {field.fieldname for field in meta.fields}
	required = {"title", "overview", "logo", "publish", "permanent", "start_date", "end_date", "index_order"}
	if not required.issubset(fields):
		return []

	filters = {"publish": 1}
	if "docstatus" in fields:
		filters["docstatus"] = ["<", 2]
	rows = frappe.get_all(
		"Homepage Activity",
		filters=filters,
		fields=["name", "title", "overview", "logo", "banner", "permanent", "start_date", "end_date", "index_order"],
		order_by="index_order asc, modified desc",
	)
	current_date = getdate(today())
	return [
		{
			"id": row.name,
			"title": row.title,
			"overview": row.overview,
			"logo": row.logo,
			"banner": row.banner,
			"permanent": bool(row.permanent),
			"start_date": row.start_date,
			"end_date": row.end_date,
			"index_order": row.index_order or 0,
		}
		for row in rows
		if row.permanent or (
			row.start_date and row.end_date and getdate(row.start_date) <= current_date <= getdate(row.end_date)
		)
	]


@frappe.whitelist(allow_guest=True, methods=["GET"])
def get_home():
	"""Everything the homepage needs in one request."""
	base = _activity_filters()
	preacher_counts = _preacher_gender_counts()
	upcoming = frappe.get_all(
		"active_taq",
		filters=base + [["da", ">=", today()]],
		fields=ACTIVITY_LIST_FIELDS,
		order_by="da asc",
		limit_page_length=6,
	)
	latest = frappe.get_all(
		"active_taq",
		filters=base + [["da", "<", today()]],
		fields=ACTIVITY_LIST_FIELDS,
		order_by="da desc",
		limit_page_length=6,
	)
	return {
		"stats": {
			"activities": frappe.db.count("active_taq", base),
			**preacher_counts,
			"preachers": sum(preacher_counts.values()),
			"offices": frappe.db.count("Offices"),
		},
		"upcoming": _serialize_activities(upcoming),
		"latest": _serialize_activities(latest),
	}


@frappe.whitelist(allow_guest=True, methods=["GET"])
def get_preacher_counts():
	"""Return male and female preacher totals for clients that need fresh counts."""
	return _preacher_gender_counts()
