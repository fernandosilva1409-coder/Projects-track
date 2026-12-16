"""Sales -> implementation handover with internal contract approval.

Workflow: draft -> waiting for approval -> approved (or changes requested,
back to Sales) -> sent to customer -> signed -> handed over (creates the
project with its contract and files). Any open handover can be marked lost.
"""
import os
import shutil
import uuid
from datetime import date

from flask import (
    Blueprint, abort, current_app, flash, redirect, render_template, request, send_from_directory, url_for,
)
from flask_login import current_user
from werkzeug.utils import secure_filename

from ..extensions import db
from ..forms import Field, apply_form
from ..models import (
    CURRENCIES, HANDOVER_FILE_KINDS, HANDOVER_STATUSES, OPEN_HANDOVER_STATUSES, Attachment, Contract, Customer,
    Handover, HandoverEvent, HandoverFile, Note, Project, ProjectTemplate, User, utcnow,
)
from ..services import create_project_from_template, sync_project_status, user_choices

bp = Blueprint("handovers", __name__, url_prefix="/handovers")


def _customer_choices(ctx=None):
    return [(str(c.id), c.name) for c in Customer.query.order_by(Customer.name)]


def _template_choices(ctx=None):
    return [(str(t.id), t.name) for t in ProjectTemplate.query.filter_by(active=True).order_by(ProjectTemplate.name)]


MAIN_FIELDS = [
    Field("customer_id", "Customer", "fk", choices=_customer_choices,
          help="Not in the list yet? Leave empty and type the name in 'New customer'."),
    Field("new_customer", "New customer", help="Only when the customer is not in the list. Complete its details later."),
    Field("template_id", "Product / template", "fk", required=True, choices=_template_choices),
    Field("project_name", "Project name", required=True),
    Field("sales_owner_id", "Sales owner", "fk", choices=user_choices),
    Field("proposed_pm_id", "Proposed project manager", "fk", choices=user_choices),
    Field("expected_start", "Expected start", "date"),
    Field("target_go_live", "Target go-live", "date"),
]

CONTRACT_FIELDS = [
    Field("contract_reference", "Contract / offer reference"),
    Field("currency", "Currency", "select", choices=CURRENCIES),
    Field("effort_man_days", "Effort (man-days)", "decimal"),
    Field("man_day_rate", "Man-day rate", "decimal"),
    Field("fixed_price", "Fixed price", "decimal", help="Leave empty when the value is effort x rate."),
    Field("payment_terms", "Payment terms", help="E.g. 30% at signature, 70% at go-live; 30 days net."),
    Field("contract_start", "Contract start", "date"),
    Field("contract_end", "Contract end", "date"),
    Field("sharepoint_url", "SharePoint folder", "url"),
    Field("scope", "Scope", "textarea", help="What is sold: modules, environments (INT/PROD), interfaces, trainings..."),
]

INFO_FIELDS = [
    Field("customer_contacts", "Key customer contacts", "textarea",
          help="Name, role, email, phone of the sponsor, project lead, IT and invoicing contacts."),
    Field("sites_cmos", "Sites / CMOs to onboard", "textarea"),
    Field("commitments", "Commitments made to the customer", "textarea",
          help="Dates, discounts, special conditions or promises made during the sale."),
    Field("risks", "Risks and open points", "textarea"),
    Field("notes", "Other notes for the implementation team", "textarea"),
]

ALL_FIELDS = MAIN_FIELDS + CONTRACT_FIELDS + INFO_FIELDS

EVENT_LABELS = {
    "created": "created the handover",
    "submitted": "submitted the contract for approval",
    "withdrawn": "withdrew the approval request",
    "approved": "approved the contract",
    "changes_requested": "requested changes",
    "reopened": "reopened the handover for changes",
    "sent": "marked the contract as sent to the customer",
    "signed": "marked the contract as signed by the customer",
    "handed_over": "handed over to implementation",
    "lost": "marked the deal as lost / cancelled",
}


def approvers():
    return User.query.filter_by(active=True, can_approve_contracts=True).order_by(User.full_name).all()


def can_approve(h, user=None):
    user = user or current_user
    return bool(user.can_approve_contracts and h.status == "submitted" and h.submitted_by_id != user.id)


@bp.app_context_processor
def inject_pending():
    if not current_user.is_authenticated or not current_user.can_approve_contracts:
        return {"pending_approvals": 0}
    n = Handover.query.filter(Handover.status == "submitted", Handover.submitted_by_id != current_user.id).count()
    return {"pending_approvals": n}


def _event(h, action, comment=None):
    h.events.append(HandoverEvent(user_id=current_user.id, action=action, comment=(comment or "").strip() or None))


# ---------------------------------------------------------------------------
# List / create / edit
# ---------------------------------------------------------------------------
@bp.get("/")
def index():
    status = request.args.get("status", "open")
    q = (request.args.get("q") or "").strip()
    query = Handover.query.join(Customer)
    if status == "open":
        query = query.filter(Handover.status.in_(OPEN_HANDOVER_STATUSES))
    elif status == "mine":
        query = query.filter(Handover.status == "submitted", Handover.submitted_by_id != current_user.id)
    elif status and status != "all":
        query = query.filter(Handover.status == status)
    if q:
        query = query.filter(db.or_(Handover.project_name.ilike(f"%{q}%"), Customer.name.ilike(f"%{q}%")))
    handovers = query.order_by(Handover.created_at.desc()).all()
    return render_template("handovers/index.html", handovers=handovers, status=status, q=q, approvers=approvers())


def _form(h, heading):
    errors = []
    if request.method == "POST":
        with db.session.no_autoflush:
            errors = apply_form(h, ALL_FIELDS, request.form)
            new_customer = getattr(h, "new_customer", None)
            if not errors and not h.customer_id:
                if not new_customer:
                    errors.append("Choose a customer or type the name of a new one.")
                else:
                    existing = Customer.query.filter(Customer.name.ilike(new_customer)).first()
                    h.customer = existing or Customer(name=new_customer)
            if not errors and h.fixed_price is None and (h.effort_man_days is None) != (h.man_day_rate is None):
                errors.append("Give both effort and man-day rate, or a fixed price.")
        if errors:
            db.session.rollback()
        else:
            if not h.id:
                h.created_by_id = current_user.id
                db.session.add(h)
                _event(h, "created")
            db.session.commit()
            flash("Handover saved.", "success")
            return redirect(url_for("handovers.view", id=h.id))
    return render_template(
        "handovers/form.html", h=h, errors=errors, heading=heading,
        sections=[("Customer and product", MAIN_FIELDS), ("Contract", CONTRACT_FIELDS),
                  ("Information for the implementation team", INFO_FIELDS)],
        submitted=request.form if request.method == "POST" else None,
        cancel_url=url_for("handovers.view", id=h.id) if h.id else url_for("handovers.index"),
    )


@bp.route("/new", methods=["GET", "POST"])
def new():
    h = Handover(
        status="draft", currency="EUR", sales_owner_id=current_user.id,
        customer_id=request.args.get("customer_id", type=int),
    )
    return _form(h, "New handover")


@bp.route("/<int:id>/edit", methods=["GET", "POST"])
def edit(id):
    h = db.get_or_404(Handover, id)
    if not h.is_editable:
        flash("This handover is locked while it is approved or waiting for approval. Reopen it to change it.", "error")
        return redirect(url_for("handovers.view", id=id))
    return _form(h, f"Edit handover: {h.project_name}")


@bp.get("/<int:id>")
def view(id):
    h = db.get_or_404(Handover, id)
    return render_template(
        "handovers/view.html", h=h, kinds=HANDOVER_FILE_KINDS, event_labels=EVENT_LABELS,
        can_approve=can_approve(h), approvers=approvers(), users=user_choices(),
    )


@bp.post("/<int:id>/delete")
def delete(id):
    h = db.get_or_404(Handover, id)
    if h.status != "draft" and not current_user.is_admin:
        abort(403)
    stored = [f.stored_name for f in h.files]
    db.session.delete(h)
    db.session.commit()
    for name in stored:
        _remove_file(name)
    flash("Handover deleted.", "success")
    return redirect(url_for("handovers.index"))


# ---------------------------------------------------------------------------
# Workflow
# ---------------------------------------------------------------------------
def _back(h, *errors):
    for e in errors:
        flash(e, "error")
    return redirect(url_for("handovers.view", id=h.id))


@bp.post("/<int:id>/action/<action>")
def action(id, action):
    h = db.get_or_404(Handover, id)
    comment = (request.form.get("comment") or "").strip()

    if action == "submit":
        if not h.is_editable:
            abort(400)
        problems = []
        if not h.files_of("contract_draft"):
            problems.append("Upload the contract to approve first (file type 'Contract to approve').")
        if h.total_value is None:
            problems.append("Fill in the contract value: fixed price, or effort and man-day rate.")
        if not [u for u in approvers() if u.id != current_user.id]:
            problems.append("Nobody else can approve contracts yet. An admin can tick "
                            "'Can approve contracts' for a user in Users.")
        if problems:
            return _back(h, *problems)
        h.status, h.submitted_at, h.submitted_by_id = "submitted", utcnow(), current_user.id
        h.approved_by_id = h.approved_at = None
        _event(h, "submitted", comment)
        msg = "Submitted for approval."

    elif action == "withdraw":
        if h.status != "submitted":
            abort(400)
        h.status = "draft"
        _event(h, "withdrawn", comment)
        msg = "Approval request withdrawn. You can edit the handover again."

    elif action in ("approve", "request_changes"):
        if h.status != "submitted":
            abort(400)
        if not current_user.can_approve_contracts:
            abort(403)
        if h.submitted_by_id == current_user.id:
            return _back(h, "You submitted this contract, so someone else has to approve it.")
        if action == "approve":
            h.status, h.approved_by_id, h.approved_at = "approved", current_user.id, utcnow()
            _event(h, "approved", comment)
            msg = "Contract approved. Sales can now send it to the customer."
        else:
            if not comment:
                return _back(h, "Write what needs to change.")
            h.status = "changes_requested"
            _event(h, "changes_requested", comment)
            msg = "Changes requested. The handover is back with Sales."

    elif action == "reopen":
        if h.status not in ("approved", "sent"):
            abort(400)
        if not comment:
            return _back(h, "Write why the handover is reopened.")
        h.status = "draft"
        h.approved_by_id = h.approved_at = h.sent_at = None
        _event(h, "reopened", comment)
        msg = "Reopened. The contract needs a new approval before it is sent."

    elif action == "sent":
        if h.status != "approved":
            abort(400)
        h.status, h.sent_at = "sent", utcnow()
        _event(h, "sent", comment)
        msg = "Marked as sent to the customer."

    elif action == "signed":
        if h.status != "sent":
            abort(400)
        try:
            h.signed_date = date.fromisoformat(request.form.get("signed_date") or "")
        except ValueError:
            return _back(h, "Enter the date the customer signed.")
        h.status = "signed"
        _event(h, "signed", comment)
        msg = "Marked as signed. Upload the signed contract and hand over to implementation."

    elif action == "lost":
        if not h.is_open:
            abort(400)
        h.status = "lost"
        _event(h, "lost", comment)
        msg = "Marked as lost / cancelled."

    else:
        abort(404)
    db.session.commit()
    flash(msg, "success")
    return redirect(url_for("handovers.view", id=h.id))


@bp.post("/<int:id>/handover")
def create_project(id):
    """Signed contract: create the project with its contract, files and notes."""
    h = db.get_or_404(Handover, id)
    if h.status != "signed":
        abort(400)
    if not h.template:
        return _back(h, "Choose a product / template first.")
    pm_raw = request.form.get("project_manager_id") or ""
    if pm_raw and pm_raw not in {v for v, _ in user_choices()}:
        abort(400)
    start_raw = request.form.get("start_date") or ""
    try:
        start = date.fromisoformat(start_raw) if start_raw else h.expected_start
    except ValueError:
        return _back(h, "Invalid start date.")

    p = Project(
        customer_id=h.customer_id, template=h.template, name=h.project_name, status="pre_project",
        project_manager_id=int(pm_raw) if pm_raw else None, start_date=start,
        target_go_live=h.target_go_live, sharepoint_url=h.sharepoint_url, description=h.scope,
        created_by_id=current_user.id,
    )
    create_project_from_template(p)
    p.contracts.append(Contract(
        reference=h.contract_reference, signed_date=h.signed_date, start_date=h.contract_start,
        end_date=h.contract_end, scope=h.scope, effort_man_days=h.effort_man_days, man_day_rate=h.man_day_rate,
        currency=h.currency, fixed_price=h.fixed_price, payment_terms=h.payment_terms,
        sharepoint_url=h.sharepoint_url, notes=f"From Sales handover #{h.id}.",
    ))
    p.notes.append(Note(user_id=current_user.id, body=_handover_note(h)))

    copied = []
    for f in h.files:
        stored = _copy_file(f.stored_name)
        if not stored:
            continue
        copied.append(stored)
        p.attachments.append(Attachment(
            category="contract" if f.kind in ("contract_draft", "signed_contract") else "documentation",
            description=f"{f.kind_label} (Sales handover){' · ' + f.description if f.description else ''}"[:300],
            original_name=f.original_name, stored_name=stored, size=f.size, uploaded_by_id=f.uploaded_by_id,
        ))

    # the contract is signed and its details are in the project
    for t in p.tasks:
        if t.phase == "pre" and t.name.lower().startswith("contract signed"):
            t.status, t.completed_date, t.assignee_id = "done", date.today(), current_user.id
    sync_project_status(p)

    db.session.add(p)
    db.session.flush()
    h.project_id, h.status, h.handed_over_at = p.id, "handed_over", utcnow()
    _event(h, "handed_over", (request.form.get("comment") or "").strip())
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        for name in copied:
            _remove_file(name)
        raise
    flash("Project created from the handover, with its contract, files and notes.", "success")
    return redirect(url_for("projects.view", id=p.id))


def _handover_note(h):
    parts = [f"Sales handover #{h.id} (sales owner: {h.sales_owner.display_name if h.sales_owner else '—'}; "
             f"contract approved by {h.approved_by.display_name if h.approved_by else '—'}"
             f"{' on ' + h.approved_at.strftime('%d %b %Y') if h.approved_at else ''})."]
    for title, value in (
        ("Key customer contacts", h.customer_contacts), ("Sites / CMOs", h.sites_cmos),
        ("Commitments made to the customer", h.commitments), ("Risks and open points", h.risks),
        ("Other notes", h.notes),
    ):
        if value:
            parts.append(f"{title}:\n{value}")
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------
def _upload_dir():
    return current_app.config["UPLOAD_DIR"]


def _remove_file(stored_name):
    path = os.path.join(_upload_dir(), stored_name)
    if os.path.exists(path):
        os.remove(path)


def _copy_file(stored_name):
    src = os.path.join(_upload_dir(), stored_name)
    if not os.path.exists(src):
        return None
    new_name = f"{uuid.uuid4().hex}{os.path.splitext(stored_name)[1]}"
    shutil.copyfile(src, os.path.join(_upload_dir(), new_name))
    return new_name


def _kind_allowed(h, kind):
    if h.is_editable:
        return True
    # once submitted, the contract under approval is frozen; other files can still be added
    return h.is_open and kind != "contract_draft"


@bp.post("/<int:id>/files")
def file_upload(id):
    h = db.get_or_404(Handover, id)
    kind = request.form.get("kind")
    if kind not in dict(HANDOVER_FILE_KINDS):
        kind = "other"
    if not _kind_allowed(h, kind):
        return _back(h, "The contract under approval cannot change now. Reopen the handover to replace it.")
    f = request.files.get("file")
    if not f or not f.filename:
        return _back(h, "Choose a file to upload.")
    original = secure_filename(f.filename) or "file"
    stored = f"{uuid.uuid4().hex}{os.path.splitext(original)[1][:10]}"
    path = os.path.join(_upload_dir(), stored)
    f.save(path)
    h.files.append(HandoverFile(
        kind=kind, original_name=original, stored_name=stored, size=os.path.getsize(path),
        description=(request.form.get("description") or "").strip() or None, uploaded_by_id=current_user.id,
    ))
    db.session.commit()
    flash("File uploaded.", "success")
    return redirect(url_for("handovers.view", id=id) + "#files")


@bp.get("/files/<int:id>")
def file_download(id):
    f = db.get_or_404(HandoverFile, id)
    return send_from_directory(_upload_dir(), f.stored_name, as_attachment=True, download_name=f.original_name)


@bp.post("/files/<int:id>/delete")
def file_delete(id):
    f = db.get_or_404(HandoverFile, id)
    h = f.handover
    if not _kind_allowed(h, f.kind):
        return _back(h, "This file is part of the approval and cannot be deleted now.")
    stored = f.stored_name
    db.session.delete(f)
    db.session.commit()
    _remove_file(stored)
    flash("File deleted.", "success")
    return redirect(url_for("handovers.view", id=h.id) + "#files")
