"""CATS review: parse a PFM/CATS timesheet export, classify each entry, check
hour rules and build the corrected CSV for the SAP import.

Ported from the standalone cats_review app (lib/timesheetRules.js,
lib/timesheetParsing.js, lib/csvExport.js), which was checked against a real
PFM export and the real SAP "Import Example EN.csv" template. Keep keywords,
thresholds and the CSV layout identical unless they are re-checked against a
real export.
"""
import io
import re
from datetime import date, datetime, timedelta

# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
BILLABLE_RATIO_THRESHOLD = 0.5
INTERNAL_RATIO_THRESHOLD = 0.3
INTERNAL_PROJECT_KEYWORDS = ["internal work", "vacation", "paid time off", "overhead", "akquise", "service desk"]
BILLABLE_SUB_KEYWORDS = ["billable"]
NON_BILLABLE_SUB_KEYWORDS = [
    "non-billable", "non billable", "not billable", "not accountable",
    "effort not billable", "services not accountable",
]
CATEGORY_KEYS = ["billable", "non-billable", "internal", "vacation", "other"]


def classify(project_text, subproject_text, category_override=None):
    """Category from the catalog override, else from keywords in the texts."""
    if category_override:
        return category_override
    proj = (project_text or "").lower()
    sub = (subproject_text or "").lower()
    # Order matters: "non-billable" contains "billable", so check it first.
    if any(k in sub for k in NON_BILLABLE_SUB_KEYWORDS):
        return "non-billable"
    if any(k in sub for k in BILLABLE_SUB_KEYWORDS):
        return "billable"
    if any(k in proj for k in INTERNAL_PROJECT_KEYWORDS):
        return "internal"
    if not sub:
        return "internal"
    return "other"


def catalog_map(orders):
    """{(project, subproject, contract_position): CatsOrder}"""
    return {(o.project, o.subproject, o.contract_position): o for o in orders}


def _lookup(catalog, project, subproject, contract_position):
    return catalog.get((project or "", subproject or "", contract_position or ""))


def classify_with_catalog(entry, catalog):
    o = _lookup(catalog, entry.project, entry.subproject, entry.contract_position)
    return classify(entry.project_text, entry.subproject_text, o.category_override if o else None)


def effective_category(entry, catalog):
    """Always recomputed against the current catalog (using the corrected order
    when the entry was reclassified), never the category frozen at upload."""
    if entry.corrected:
        o = _lookup(catalog, entry.project, entry.corrected_subproject, entry.corrected_contract_position)
        return classify(entry.project_text, entry.corrected_subproject_text, o.category_override if o else None)
    return classify_with_catalog(entry, catalog)


def is_allowed(entry, catalog):
    o = _lookup(catalog, entry.project, entry.subproject, entry.contract_position)
    return o.allowed if o else True


def is_customer_project(project_text):
    text = (project_text or "").lower()
    return not any(k in text for k in INTERNAL_PROJECT_KEYWORDS)


def is_flagged(entry, catalog):
    """Needs the person's attention: the order is disabled in the catalog, or
    it is customer work classified as non-billable or other."""
    if entry.dismissed or entry.corrected:
        return False
    if not is_allowed(entry, catalog):
        return True
    cat = classify_with_catalog(entry, catalog)
    return is_customer_project(entry.project_text) and cat in ("non-billable", "other")


# ---------------------------------------------------------------------------
# Parsing the export
# ---------------------------------------------------------------------------
# PFM export headers (lowercased) -> CatsEntry field. Other columns are dropped.
HEADER_MAP = {
    "date": "date", "contract position": "contract_position", "contract position text": "contract_position_text",
    "project": "project", "project text": "project_text", "subproject": "subproject",
    "subproject text": "subproject_text", "product": "product", "product text": "product_text",
    "activity": "activity", "activity text": "activity_text", "ticket": "ticket", "ticket system": "ticket_system",
    "comment": "comment", "hours": "hours",
}
TEXT_FIELDS = [
    "contract_position", "contract_position_text", "project", "project_text", "subproject", "subproject_text",
    "product", "product_text", "activity", "activity_text", "ticket", "ticket_system", "comment",
]


class ParseError(ValueError):
    pass


def excel_serial_to_date(serial):
    return date(1899, 12, 30) + timedelta(days=int(serial))


def parse_date_cell(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return excel_serial_to_date(v)
    if isinstance(v, str):
        s = v.strip()
        try:
            m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", s)  # dd/mm/yyyy (PFM export)
            if m:
                return date(int(m[3]), int(m[2]), int(m[1]))
            m = re.match(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$", s)  # yyyy/mm/dd (import template)
            if m:
                return date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            return None
    return None


def _cell_text(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)  # codes stored as numbers in Excel: 4711.0 -> "4711"
    return str(v).strip()


def _hours(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    try:
        return float(str(v or "0").replace(",", "."))
    except ValueError:
        return 0.0


def _rows_from_table(table):
    """table: list of rows (lists), first row the headers -> list of dicts."""
    if not table:
        return []
    fields = [HEADER_MAP.get(str(h or "").strip().lower()) for h in table[0]]
    out = []
    for raw in table[1:]:
        if not raw or all(c in ("", None) for c in raw):
            continue
        obj = {f: raw[i] for i, f in enumerate(fields) if f and i < len(raw)}
        if not obj.get("date") and not obj.get("contract_position"):
            continue
        out.append(obj)
    return out


def _table_from_csv(text):
    # Understands the SAP import template's trailer ("----- delete from here
    # -----", then "Notes:") and sniffs ; vs , as the delimiter.
    delim = ";" if ";" in text.split("\n")[0] else ","
    lines = [ln for ln in re.split(r"\r?\n", text) if ln.strip() and not ln.startswith("-----")]
    table = []
    for i, ln in enumerate(lines):
        if i and re.match(r"^notes:", ln.strip(), re.I):
            break
        table.append(ln.split(delim))
    return table


def _table_from_xlsx(data):
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # zipfile.BadZipFile, KeyError, ...
        raise ParseError("Could not read that Excel file. Save it as .xlsx or .csv and try again.") from exc
    ws = wb.worksheets[0]
    return [list(r) for r in ws.iter_rows(values_only=True)]


def parse_export(filename, data):
    """Bytes of an .xlsx or .csv export -> list of dicts with CatsEntry fields.
    Rows without a readable date are dropped."""
    name = (filename or "").lower()
    if name.endswith(".csv"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
        table = _table_from_csv(text)
    elif name.endswith(".xlsx") or name.endswith(".xlsm"):
        table = _table_from_xlsx(data)
    else:
        raise ParseError("Upload the .xlsx export from PFM/CATS, or a .csv in the same layout.")
    rows = []
    for r in _rows_from_table(table):
        d = parse_date_cell(r.get("date"))
        if not d:
            continue
        row = {f: _cell_text(r.get(f)) for f in TEXT_FIELDS}
        row["date"] = d
        row["hours"] = _hours(r.get("hours"))
        rows.append(row)
    return rows


MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def period_key(d):
    return f"{d.year}-{d.month:02d}"


def period_label(key):
    try:
        y, m = key.split("-")
        return f"{MONTHS[int(m) - 1]} {y}"
    except (ValueError, IndexError):
        return key


# ---------------------------------------------------------------------------
# Totals and rules
# ---------------------------------------------------------------------------
def entry_order_key(e):
    if e.corrected:
        return (e.project, e.corrected_subproject or "", e.corrected_contract_position or "")
    return (e.project, e.subproject, e.contract_position)


def summarize(entries, catalog):
    total = sum(e.hours for e in entries)
    by_cat = {k: 0.0 for k in CATEGORY_KEYS}
    by_order = {}
    for e in entries:
        by_cat[effective_category(e, catalog)] += e.hours
        k = entry_order_key(e)
        by_order[k] = by_order.get(k, 0.0) + e.hours
    flagged = [e for e in entries if is_flagged(e, catalog)]
    return {
        "total": total,
        "by_category": by_cat,
        "by_order": by_order,
        "flagged": flagged,
        "billable_ratio": by_cat["billable"] / total if total else 0,
        "internal_ratio": by_cat["internal"] / total if total else 0,
    }


def effective_rules(rules, user_id):
    """A rule set for this person replaces the team-wide rule for the same
    category or order; the two never both apply."""
    own = [r for r in rules if r.user_id == user_id]
    team = [r for r in rules if r.user_id is None]
    seen, out = set(), []
    for r in own + team:
        k = (r.scope, r.category if r.scope == "category" else r.order_id)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def rule_violations(rules, summary, orders_by_id, category_labels):
    total = summary["total"]
    out = []
    for rule in rules:
        if rule.scope == "category":
            value = summary["by_category"].get(rule.category, 0.0)
            name = category_labels.get(rule.category, rule.category)
        else:
            order = orders_by_id.get(rule.order_id)
            if not order:
                continue
            value = summary["by_order"].get(order.key, 0.0)
            name = order.label
        if rule.min_hours is not None and value < rule.min_hours:
            out.append({"kind": "under", "pct": False, "label": name, "total": value, "threshold": rule.min_hours})
        if rule.max_hours is not None and value > rule.max_hours:
            out.append({"kind": "over", "pct": False, "label": name, "total": value, "threshold": rule.max_hours})
        if rule.scope == "category" and total > 0:
            pct = value / total * 100
            if rule.min_pct is not None and pct < rule.min_pct:
                out.append({"kind": "under", "pct": True, "label": name, "total": pct, "threshold": rule.min_pct})
            if rule.max_pct is not None and pct > rule.max_pct:
                out.append({"kind": "over", "pct": True, "label": name, "total": pct, "threshold": rule.max_pct})
    return out


# ---------------------------------------------------------------------------
# Corrected CSV for the SAP import
# ---------------------------------------------------------------------------
CSV_HEADER = "Date;Contract Position;Project;Subproject;Product;Activity;Ticket;Ticket System;Comment;Hours"


def build_csv(entries):
    """Same column order and format as the SAP "Import Example EN.csv"
    template: ';' separator, yyyy/mm/dd dates, dot decimals. Corrected values
    win over the original ones."""
    lines = [CSV_HEADER]
    for e in entries:
        cp = e.corrected_contract_position or e.contract_position
        sp = e.corrected_subproject if e.corrected_subproject is not None else e.subproject
        pr = e.corrected_product or e.product
        ac = e.corrected_activity or e.activity
        lines.append(";".join([
            e.date.strftime("%Y/%m/%d"), cp, e.project, sp, pr, ac, e.ticket, e.ticket_system, e.comment,
            f"{e.hours:.2f}",
        ]))
    return "\n".join(lines)


def iso_week_key(d):
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"
