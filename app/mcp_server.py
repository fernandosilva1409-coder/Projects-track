"""Read-only MCP server (Model Context Protocol) for exporting data.

MCP clients such as a Claude custom connector connect to ``POST /mcp``
(Streamable HTTP transport, stateless, plain JSON responses) and send
``Authorization: Bearer <API key>``. Admins create and revoke the keys in
Administration > MCP / API access.

Every tool only reads: nothing here changes data. Passwords, API keys and
uploaded file contents are never returned.
"""
import json
from datetime import date, datetime, timedelta
from decimal import Decimal

from flask import Blueprint, Response, current_app, jsonify, request
from sqlalchemy import update

from .extensions import csrf, db
from .models import (
    HANDOVER_STATUSES, INVOICE_KINDS, INVOICE_STATUSES, OPEN_HANDOVER_STATUSES, OPEN_PROJECT_STATUSES,
    PROJECT_STATUSES, TASK_STATUSES, ApiToken, AuditLog, Customer, Handover, Invoice, Project, ProjectTask,
    ProjectTemplate, User, label, utcnow,
)

bp = Blueprint("mcp", __name__)
csrf.exempt(bp)

SERVER_INFO = {"name": "project-tracker", "title": "Project Tracker", "version": "1.0.0"}
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
INSTRUCTIONS = (
    "Read-only access to the Project Tracker: customers, projects (tasks, contracts, CMOs, serial numbers, "
    "invoices, notes), invoices and credit notes, yearly customer budgets, sales handovers, users and the change "
    "history. Start with get_overview, then list_* tools to find ids, then get_* tools for details. Amounts are in "
    "the currency given next to them; never add amounts of different currencies together."
)
MAX_LIMIT = 1000


class ToolError(Exception):
    """Shown to the client as a tool result with isError=true."""


# ---------------------------------------------------------------------------
# Serialisation helpers
# ---------------------------------------------------------------------------
def _v(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _clean(d):
    return {k: _v(v) for k, v in d.items()}


def _name(user):
    return user.display_name if user else None


def _limit(args, default=200):
    try:
        n = int(args.get("limit") or default)
    except (TypeError, ValueError):
        raise ToolError("limit must be a number")
    return max(1, min(n, MAX_LIMIT))


def _int(args, key, required=False):
    value = args.get(key)
    if value in (None, ""):
        if required:
            raise ToolError(f"{key} is required")
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ToolError(f"{key} must be a number")


def _choice(args, key, choices, extra=()):
    value = args.get(key) or None
    allowed = [c for c, _ in choices] + list(extra)
    if value is not None and value not in allowed:
        raise ToolError(f"{key} must be one of: {', '.join(allowed)}")
    return value


def _customer_row(c):
    return _clean({
        "id": c.id, "name": c.name, "country": c.country, "vat_number": c.vat_number,
        "cats_number": c.cats_number, "projects": len(c.projects),
        "open_projects": sum(1 for p in c.projects if p.is_open),
    })


def _project_row(p):
    return _clean({
        "id": p.id, "name": p.name, "customer_id": p.customer_id, "customer": p.customer.name,
        "template": p.template.name if p.template else None, "status": p.status, "status_label": p.status_label,
        "project_manager": _name(p.project_manager), "start_date": p.start_date,
        "target_go_live": p.target_go_live, "go_live_date": p.go_live_date, "progress_pct": p.progress,
        "currency": p.currency, "contract_value": p.contract_value, "contracted_man_days": p.contracted_days,
        "invoiced_net": p.net_invoiced, "paid": p.paid_amount, "planned_invoices": p.planned_amount,
        "remaining_to_invoice": p.remaining_to_invoice,
        "controlling_project_ref": p.controlling_project_ref,
    })


def _task_row(t, with_project=False):
    row = {
        "id": t.id, "name": t.name, "phase": t.phase, "status": t.status, "status_label": t.status_label,
        "assignee": _name(t.assignee), "due_date": t.due_date, "completed_date": t.completed_date,
        "overdue": t.is_overdue, "ready_to_start": t.is_ready,
        "depends_on": [d.name for d in t.depends_on], "notes": t.notes,
    }
    if with_project:
        row.update(project_id=t.project_id, project=t.project.name, customer=t.project.customer.name)
    return _clean(row)


def _invoice_row(i, with_project=True):
    row = {
        "id": i.id, "kind": i.kind, "number": i.number, "description": i.description,
        "status": i.status, "status_label": i.status_label, "issue_date": i.issue_date, "due_date": i.due_date,
        "paid_date": i.paid_date, "man_days": i.man_days, "amount": i.amount, "signed_amount": i.signed_amount,
        "currency": i.currency or "EUR", "overdue": i.is_overdue,
        "credit_note_for": str(i.related_invoice) if i.related_invoice else None, "notes": i.notes,
    }
    if with_project:
        row.update(project_id=i.project_id, project=i.project.name, customer_id=i.project.customer_id,
                   customer=i.project.customer.name)
    return _clean(row)


def _contract_row(k):
    return _clean({
        "id": k.id, "reference": k.reference, "signed_date": k.signed_date, "start_date": k.start_date,
        "end_date": k.end_date, "scope": k.scope, "effort_man_days": k.effort_man_days,
        "man_day_rate": k.man_day_rate, "fixed_price": k.fixed_price, "total_value": k.total_value,
        "currency": k.currency, "payment_terms": k.payment_terms, "sharepoint_url": k.sharepoint_url,
        "notes": k.notes,
    })


def _handover_row(h):
    return _clean({
        "id": h.id, "project_name": h.project_name, "customer_id": h.customer_id, "customer": h.customer.name,
        "template": h.template.name if h.template else None, "status": h.status,
        "status_label": label(HANDOVER_STATUSES, h.status), "sales_owner": _name(h.sales_owner),
        "proposed_pm": _name(h.proposed_pm), "contract_reference": h.contract_reference,
        "effort_man_days": h.effort_man_days, "man_day_rate": h.man_day_rate, "fixed_price": h.fixed_price,
        "currency": h.currency, "payment_terms": h.payment_terms, "contract_start": h.contract_start,
        "contract_end": h.contract_end, "expected_start": h.expected_start, "target_go_live": h.target_go_live,
        "scope": h.scope, "commitments": h.commitments, "risks": h.risks, "notes": h.notes,
        "submitted_at": h.submitted_at, "approved_by": _name(h.approved_by),
        "approved_at": h.approved_at, "signed_date": h.signed_date, "project_id": h.project_id,
        "created_at": h.created_at,
    })


def _money_totals(invoices):
    totals = {}
    for i in invoices:
        if i.status == "cancelled":
            continue
        t = totals.setdefault(i.currency or "EUR", {k: Decimal(0) for k in
                                                     ("invoiced", "credited", "net_invoiced", "paid", "open",
                                                      "planned")})
        amount = i.amount or Decimal(0)
        if i.status in ("issued", "sent", "paid"):
            t["invoiced" if i.kind == "invoice" else "credited"] += amount
            t["net_invoiced"] += i.signed_amount or 0
        if i.status == "paid":
            t["paid"] += i.signed_amount or 0
        elif i.status in ("issued", "sent"):
            t["open"] += i.signed_amount or 0
        elif i.status in ("planned", "to_issue"):
            t["planned"] += i.signed_amount or 0
    return {cur: _clean(t) for cur, t in totals.items()}


def _find_customer(args):
    cid = _int(args, "customer_id")
    if cid:
        c = db.session.get(Customer, cid)
    elif args.get("name"):
        name = str(args["name"]).strip()
        c = Customer.query.filter(Customer.name.ilike(name)).first() or \
            Customer.query.filter(Customer.name.ilike(f"%{name}%")).first()
    else:
        raise ToolError("Give customer_id or name")
    if not c:
        raise ToolError("Customer not found")
    return c


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
def tool_get_overview(args):
    year = _int(args, "year") or date.today().year
    projects = Project.query.all()
    by_status = {}
    for p in projects:
        by_status[p.status] = by_status.get(p.status, 0) + 1
    open_tasks = ProjectTask.query.join(Project).filter(
        Project.status.in_(OPEN_PROJECT_STATUSES), ProjectTask.status.notin_(("done", "na"))).all()
    invoices = [i for i in Invoice.query.all() if i.report_year(date.today().year) == year]
    return {
        "today": date.today().isoformat(),
        "year": year,
        "customers": Customer.query.count(),
        "projects_total": len(projects),
        "projects_by_status": {label(PROJECT_STATUSES, k): v for k, v in sorted(by_status.items())},
        "open_tasks_in_open_projects": len(open_tasks),
        "overdue_tasks": sum(1 for t in open_tasks if t.is_overdue),
        "blocked_tasks": sum(1 for t in open_tasks if t.status == "blocked"),
        "open_sales_handovers": Handover.query.filter(Handover.status.in_(OPEN_HANDOVER_STATUSES)).count(),
        "invoices_in_year_by_currency": _money_totals(invoices),
        "note": "Invoices count in the year of their issue date (else due date, else paid date; undated ones in "
                "the current year). Use budget_overview for budget vs. invoiced per customer.",
    }


def tool_list_customers(args):
    q = Customer.query.order_by(Customer.name)
    if args.get("search"):
        q = q.filter(Customer.name.ilike(f"%{args['search']}%"))
    rows = q.limit(_limit(args, 500)).all()
    return {"count": len(rows), "customers": [_customer_row(c) for c in rows]}


def tool_get_customer(args):
    c = _find_customer(args)
    return {
        **_customer_row(c),
        "address": c.address, "website": c.website, "notes": c.notes,
        "contacts": [_clean({"name": x.name, "role": x.role, "email": x.email, "phone": x.phone,
                             "invoice_contact": x.is_invoice_contact, "notes": x.notes}) for x in c.contacts],
        "budgets": [_clean({"year": b.year, "amount": b.amount, "currency": b.currency, "man_days": b.man_days,
                            "notes": b.notes}) for b in c.budgets],
        "projects_detail": [_project_row(p) for p in c.projects],
    }


def tool_list_projects(args):
    status = _choice(args, "status", PROJECT_STATUSES, extra=("open",))
    q = Project.query.join(Customer)
    if status == "open":
        q = q.filter(Project.status.in_(OPEN_PROJECT_STATUSES))
    elif status:
        q = q.filter(Project.status == status)
    if _int(args, "customer_id"):
        q = q.filter(Project.customer_id == _int(args, "customer_id"))
    if args.get("template"):
        q = q.join(ProjectTemplate, Project.template_id == ProjectTemplate.id).filter(
            ProjectTemplate.name.ilike(f"%{args['template']}%"))
    if args.get("search"):
        s = f"%{args['search']}%"
        q = q.filter(db.or_(Project.name.ilike(s), Customer.name.ilike(s)))
    rows = q.order_by(Customer.name, Project.name).limit(_limit(args, 500)).all()
    return {"count": len(rows), "projects": [_project_row(p) for p in rows]}


def tool_get_project(args):
    p = db.session.get(Project, _int(args, "project_id", required=True))
    if not p:
        raise ToolError("Project not found")
    return {
        **_project_row(p),
        "description": p.description, "sharepoint_url": p.sharepoint_url, "jira_url": p.jira_url,
        "created_at": _v(p.created_at),
        "tasks": [_task_row(t) for t in p.tasks],
        "contracts": [_contract_row(k) for k in p.contracts],
        "cmos": [_clean({"name": m.name, "location": m.location, "identifier": m.identifier,
                         "contact_name": m.contact_name, "contact_email": m.contact_email,
                         "int_status": m.int_status, "prod_status": m.prod_status, "notes": m.notes})
                 for m in p.cmos],
        "serial_numbers": [_clean({"serial": s.serial, "description": s.description, "environment": s.environment,
                                   "issued_date": s.issued_date, "notes": s.notes}) for s in p.serials],
        "invoices": [_invoice_row(i, with_project=False) for i in p.invoices],
        "notes": [_clean({"date": n.created_at, "by": _name(n.user), "text": n.body}) for n in p.notes[:50]],
        "attachments": [_clean({"name": a.original_name, "category": a.category, "description": a.description,
                                "uploaded_at": a.uploaded_at, "by": _name(a.uploaded_by)}) for a in p.attachments],
    }


def tool_list_tasks(args):
    status = _choice(args, "status", TASK_STATUSES, extra=("open",))
    q = ProjectTask.query.join(Project).join(Customer)
    if not args.get("include_closed_projects"):
        q = q.filter(Project.status.in_(OPEN_PROJECT_STATUSES))
    if status == "open" or (status is None and args.get("overdue_only")):
        q = q.filter(ProjectTask.status.notin_(("done", "na")))
    elif status:
        q = q.filter(ProjectTask.status == status)
    if _int(args, "project_id"):
        q = q.filter(ProjectTask.project_id == _int(args, "project_id"))
    if args.get("assignee"):
        s = f"%{args['assignee']}%"
        q = q.join(User, ProjectTask.assignee_id == User.id).filter(
            db.or_(User.username.ilike(s), User.full_name.ilike(s)))
    rows = q.order_by(ProjectTask.due_date.is_(None), ProjectTask.due_date, Customer.name, ProjectTask.position).all()
    if args.get("overdue_only"):
        rows = [t for t in rows if t.is_overdue]
    rows = rows[:_limit(args, 300)]
    return {"count": len(rows), "tasks": [_task_row(t, with_project=True) for t in rows]}


def tool_list_invoices(args):
    status = _choice(args, "status", INVOICE_STATUSES, extra=("open",))
    kind = _choice(args, "kind", INVOICE_KINDS)
    year = _int(args, "year")
    q = Invoice.query.join(Project).join(Customer)
    if status == "open":
        q = q.filter(Invoice.status.in_(("planned", "to_issue", "issued", "sent")))
    elif status:
        q = q.filter(Invoice.status == status)
    if kind:
        q = q.filter(Invoice.kind == kind)
    if _int(args, "customer_id"):
        q = q.filter(Project.customer_id == _int(args, "customer_id"))
    if _int(args, "project_id"):
        q = q.filter(Invoice.project_id == _int(args, "project_id"))
    rows = q.order_by(Invoice.issue_date.desc().nulls_last(), Invoice.id.desc()).all()
    if year:
        this_year = date.today().year
        rows = [i for i in rows if i.report_year(this_year) == year]
    totals = _money_totals(rows)
    limited = rows[:_limit(args, 500)]
    return {
        "count": len(rows), "returned": len(limited), "totals_by_currency": totals,
        "invoices": [_invoice_row(i) for i in limited],
        "note": "signed_amount is negative for credit notes. Totals leave out cancelled invoices.",
    }


def tool_budget_overview(args):
    from .services import budget_overview

    year = _int(args, "year") or date.today().year
    template_id = None
    if args.get("template"):
        tpl = ProjectTemplate.query.filter(ProjectTemplate.name.ilike(f"%{args['template']}%")).first()
        if not tpl:
            raise ToolError("Template not found")
        template_id = tpl.id
    rows, totals = budget_overview(year, template_id=template_id)
    out = []
    for r in rows:
        c = r.pop("customer")
        out.append(_clean({"customer_id": c.id, "customer": c.name, **r}))
    return {
        "year": year, "rows": out, "totals_by_currency": {k: _clean(v) for k, v in totals.items()},
        "definitions": {
            "contracted": "contracts signed in the year (signed date, else contract/project start)",
            "invoiced": "issued/sent/paid invoices minus credit notes, by issue date",
            "paid": "paid invoices by paid date",
            "planned": "planned / to-issue invoices in the year",
            "forecast": "invoiced + planned", "remaining": "budget - forecast",
        },
    }


def tool_list_handovers(args):
    status = _choice(args, "status", HANDOVER_STATUSES, extra=("open",))
    q = Handover.query
    if status == "open":
        q = q.filter(Handover.status.in_(OPEN_HANDOVER_STATUSES))
    elif status:
        q = q.filter(Handover.status == status)
    rows = q.order_by(Handover.created_at.desc()).limit(_limit(args)).all()
    return {"count": len(rows), "handovers": [_handover_row(h) for h in rows]}


def tool_get_history(args):
    days = _int(args, "days") or 30
    q = AuditLog.query.filter(AuditLog.created_at >= utcnow() - timedelta(days=days))
    if _int(args, "project_id"):
        q = q.filter(AuditLog.project_id == _int(args, "project_id"))
    if _int(args, "customer_id"):
        q = q.filter(AuditLog.customer_id == _int(args, "customer_id"))
    if args.get("entity"):
        q = q.filter(AuditLog.entity == args["entity"])
    rows = q.order_by(AuditLog.created_at.desc()).limit(_limit(args)).all()
    out = []
    for a in rows:
        try:
            changes = json.loads(a.changes) if a.changes else {}
        except ValueError:
            changes = {}
        out.append(_clean({
            "at": a.created_at, "by": _name(a.user), "action": a.action, "entity": a.entity,
            "entity_id": a.entity_id, "project_id": a.project_id, "customer_id": a.customer_id,
            "summary": a.summary, "changes": changes,
        }))
    return {"count": len(out), "days": days, "entries": out}


def tool_list_users(args):
    users = User.query.order_by(User.full_name).all()
    return {"users": [{
        "id": u.id, "username": u.username, "name": u.display_name, "email": u.email, "admin": u.is_admin,
        "contract_approver": u.can_approve_contracts, "active": u.active,
    } for u in users]}


def _schema(props=None, required=()):
    return {"type": "object", "properties": props or {}, "required": list(required), "additionalProperties": False}


INT = {"type": "integer"}
LIMIT = {"type": "integer", "description": f"Maximum rows to return (1-{MAX_LIMIT})."}
YEAR = {"type": "integer", "description": "Calendar year, e.g. 2026. Default: current year."}


def _enum(choices, extra=(), desc=""):
    return {"type": "string", "enum": list(extra) + [c for c, _ in choices], "description": desc}


TOOLS = {
    "get_overview": (tool_get_overview, "Headline numbers: customers, projects by status, open/overdue/blocked "
                     "tasks, open sales handovers and invoice totals per currency for a year.",
                     _schema({"year": YEAR})),
    "list_customers": (tool_list_customers, "List customers with their number of projects.",
                       _schema({"search": {"type": "string", "description": "Part of the customer name."},
                                "limit": LIMIT})),
    "get_customer": (tool_get_customer, "One customer with contacts, yearly budgets and all its projects "
                     "(with contract value, invoiced and remaining amounts).",
                     _schema({"customer_id": INT, "name": {"type": "string", "description": "Customer name "
                                                           "(exact or partial) when the id is not known."}})),
    "list_projects": (tool_list_projects, "List projects with customer, template, status, PM, dates, progress "
                      "and money (contract value, net invoiced, paid, planned, remaining).",
                      _schema({"status": _enum(PROJECT_STATUSES, ("open",), "'open' = not closed/cancelled."),
                               "customer_id": INT,
                               "template": {"type": "string", "description": "Template (product) name, partial."},
                               "search": {"type": "string", "description": "Part of project or customer name."},
                               "limit": LIMIT})),
    "get_project": (tool_get_project, "Everything about one project: tasks with dependencies, contracts, CMOs, "
                    "serial numbers, invoices/credit notes, notes and attachment names.",
                    _schema({"project_id": INT}, required=("project_id",))),
    "list_tasks": (tool_list_tasks, "List project tasks across projects (only open projects unless "
                   "include_closed_projects), sorted by due date.",
                   _schema({"status": _enum(TASK_STATUSES, ("open",), "'open' = not done / not applicable."),
                            "assignee": {"type": "string", "description": "Username or name, partial."},
                            "project_id": INT, "overdue_only": {"type": "boolean"},
                            "include_closed_projects": {"type": "boolean"}, "limit": LIMIT})),
    "list_invoices": (tool_list_invoices, "List invoices and credit notes with totals per currency. Same data "
                      "as Invoices > Export CSV.",
                      _schema({"year": {"type": "integer", "description": "Year of issue date (else due/paid "
                                        "date; undated invoices count in the current year)."},
                               "status": _enum(INVOICE_STATUSES, ("open",), "'open' = planned/to issue/issued/sent."),
                               "kind": _enum(INVOICE_KINDS), "customer_id": INT, "project_id": INT,
                               "limit": LIMIT})),
    "budget_overview": (tool_budget_overview, "Per customer and currency for one year: budget, contracted, "
                        "invoiced (net), paid, planned, forecast and remaining budget, as in the Overall View.",
                        _schema({"year": YEAR, "template": {"type": "string", "description": "Only projects of "
                                                            "this template (product), partial name."}})),
    "list_handovers": (tool_list_handovers, "List Sales handovers (new deals) with contract terms and status.",
                       _schema({"status": _enum(HANDOVER_STATUSES, ("open",)), "limit": LIMIT})),
    "get_history": (tool_get_history, "Change history (who changed what, with old/new values).",
                    _schema({"days": {"type": "integer", "description": "Look back this many days (default 30)."},
                             "project_id": INT, "customer_id": INT,
                             "entity": {"type": "string", "description": "e.g. Project, ProjectTask, Invoice, "
                                        "Contract, Customer, Handover."},
                             "limit": LIMIT})),
    "list_users": (tool_list_users, "List the app's users (names, roles).", _schema()),
}


def _tool_defs():
    return [{
        "name": name, "title": name.replace("_", " ").capitalize(), "description": desc, "inputSchema": schema,
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True,
                        "openWorldHint": False},
    } for name, (_fn, desc, schema) in TOOLS.items()]


# ---------------------------------------------------------------------------
# JSON-RPC / transport
# ---------------------------------------------------------------------------
def _error(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _result(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def handle_message(msg):
    """Handle one JSON-RPC message; returns the response dict, or None for notifications."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid request")
    method, msg_id, params = msg["method"], msg.get("id"), msg.get("params") or {}
    if "id" not in msg:  # notification (e.g. notifications/initialized)
        return None
    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        return _result(msg_id, {
            "protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS,
        })
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(msg_id, {"tools": _tool_defs()})
    if method == "tools/call":
        name = params.get("name")
        if name not in TOOLS:
            return _error(msg_id, -32602, f"Unknown tool: {name}")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return _error(msg_id, -32602, "arguments must be an object")
        try:
            data = TOOLS[name][0](args)
            is_error = False
        except ToolError as e:
            data, is_error = {"error": str(e)}, True
        except Exception:  # pragma: no cover - unexpected bug: report, don't crash
            current_app.logger.exception("MCP tool %s failed", name)
            data, is_error = {"error": "Internal error while reading the data."}, True
        finally:
            db.session.rollback()  # read-only: never keep anything pending
        text = json.dumps(data, ensure_ascii=False, default=str)
        result = {"content": [{"type": "text", "text": text}], "isError": is_error}
        if not is_error:
            result["structuredContent"] = json.loads(text)
        return _result(msg_id, result)
    if method in ("resources/list", "prompts/list"):
        return _result(msg_id, {method.split("/")[0]: []})
    return _error(msg_id, -32601, f"Method not found: {method}")


def _auth_token():
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.headers.get("X-API-Key", "").strip() or None


def _unauthorized():
    resp = jsonify(_error(None, -32001, "Missing or invalid API key. Create one in Project Tracker > "
                                        "Administration > MCP / API access and send it as "
                                        "'Authorization: Bearer <key>'."))
    resp.status_code = 401
    resp.headers["WWW-Authenticate"] = 'Bearer realm="project-tracker"'
    return resp


@bp.route("/mcp", methods=["POST", "GET", "DELETE"])
def endpoint():
    token = ApiToken.find_active(_auth_token())
    if not token:
        return _unauthorized()
    if request.method != "POST":
        # Stateless server: no server-initiated stream and no sessions to end.
        return Response(status=405, headers={"Allow": "POST"})

    # Record use without going through the ORM, so it does not fill the change history.
    db.session.execute(update(ApiToken).where(ApiToken.id == token.id).values(last_used_at=utcnow()))
    db.session.commit()

    payload = request.get_json(silent=True)
    if payload is None:
        return jsonify(_error(None, -32700, "Parse error")), 400
    if isinstance(payload, list):
        responses = [r for r in (handle_message(m) for m in payload) if r is not None]
        return (jsonify(responses), 200) if responses else Response(status=202)
    response = handle_message(payload)
    if response is None:
        return Response(status=202)
    return jsonify(response)


@bp.get("/.well-known/<path:_rest>")
def well_known(_rest):
    """No OAuth here: answer discovery probes with a plain 404 instead of the login page."""
    return jsonify({"error": "not_found"}), 404
