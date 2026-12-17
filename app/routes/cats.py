"""CATS review module: each person uploads their PFM/CATS export, checks the
entries the app flags, moves wrong ones to the right order and downloads a
corrected CSV for the SAP import. See app/cats.py for the rules."""
from datetime import date, timedelta

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy.exc import IntegrityError

from .. import cats
from ..extensions import db
from ..models import (
    CATS_CATEGORIES, CatsEntry, CatsOrder, CatsReviewSummary, CatsRule, CatsUpload, Customer, User, utcnow,
)

bp = Blueprint("cats", __name__, url_prefix="/cats")

CATEGORY_LABELS = dict(CATS_CATEGORIES)
ORDER_FIELDS = ["subproject", "subproject_text", "contract_position", "contract_position_text", "product", "activity"]
WEEK_COUNT = 8


def _require_admin():
    if not current_user.is_admin:
        abort(403)


def _float(value):
    value = (value or "").strip().replace(",", ".")
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _own_upload_or_404(upload_id):
    up = db.get_or_404(CatsUpload, upload_id)
    if up.user_id != current_user.id and not current_user.is_admin:
        abort(403)
    return up


def _own_entry_or_404(entry_id):
    e = db.get_or_404(CatsEntry, entry_id)
    _own_upload_or_404(e.upload_id)
    return e


def _back_to_review(upload, **extra):
    return redirect(url_for("cats.review", upload=upload.id, filter=request.form.get("filter") or None, **extra))


def _save_rule(scope, user_id, values, order_id=None, category=None):
    """Create, update or (when every value is empty) delete one rule."""
    q = CatsRule.query.filter_by(scope=scope, user_id=user_id)
    q = q.filter_by(order_id=order_id) if scope == "order" else q.filter_by(category=category)
    rule = q.first()
    if all(v is None for v in values.values()):
        if rule:
            db.session.delete(rule)
        return
    if rule is None:
        rule = CatsRule(scope=scope, user_id=user_id, order_id=order_id, category=category)
        db.session.add(rule)
    for k, v in values.items():
        setattr(rule, k, v)


# ---------------------------------------------------------------------------
# Review
# ---------------------------------------------------------------------------
@bp.get("/")
def review():
    my_uploads = CatsUpload.query.filter_by(user_id=current_user.id).order_by(CatsUpload.uploaded_at.desc()).all()
    upload_id = request.args.get("upload", type=int)
    upload = _own_upload_or_404(upload_id) if upload_id else (my_uploads[0] if my_uploads else None)
    if request.args.get("new"):
        upload = None
    ctx = {"my_uploads": my_uploads, "upload": upload, "categories": CATS_CATEGORIES}
    if upload is None:
        return render_template("cats/review.html", **ctx)

    orders = CatsOrder.query.all()
    catalog = cats.catalog_map(orders)
    entries = list(upload.entries)
    summary = cats.summarize(entries, catalog)
    rules = cats.effective_rules(CatsRule.query.all(), upload.user_id)
    violations = cats.rule_violations(rules, summary, {o.id: o for o in orders}, CATEGORY_LABELS)
    new_orders = [o for o in orders if o.needs_review and o.key in summary["by_order"]]

    flt = request.args.get("filter", "all")
    flagged_ids = {e.id for e in summary["flagged"]}
    if flt == "flagged":
        shown = [e for e in entries if e.id in flagged_ids]
    elif flt == "reviewed":
        shown = [e for e in entries if e.corrected]
    else:
        flt, shown = "all", entries
    orders_by_project = {}
    for o in sorted(orders, key=lambda o: (o.subproject_text or o.subproject).lower()):
        if o.allowed:
            orders_by_project.setdefault(o.project, []).append(o)

    return render_template(
        "cats/review.html", **ctx, entries=shown, all_count=len(entries), summary=summary, catalog=catalog,
        flagged_ids=flagged_ids, violations=violations, new_orders=new_orders, filter=flt,
        orders_by_project=orders_by_project, cat_of=lambda e: cats.effective_category(e, catalog),
        billable_threshold=cats.BILLABLE_RATIO_THRESHOLD, internal_threshold=cats.INTERNAL_RATIO_THRESHOLD,
        own=upload.user_id == current_user.id,
    )


@bp.post("/upload")
def upload_file():
    f = request.files.get("file")
    if not f or not f.filename:
        flash("Choose the export file first.", "error")
        return redirect(url_for("cats.review", new=1))
    try:
        rows = cats.parse_export(f.filename, f.read())
    except cats.ParseError as exc:
        flash(str(exc), "error")
        return redirect(url_for("cats.review", new=1))
    if not rows:
        flash("No usable rows found in that file. Is it the PFM/CATS export with the original column headers?", "error")
        return redirect(url_for("cats.review", new=1))

    # Every order seen in an upload goes into the catalog (new ones are marked
    # "needs review"), so the team only classifies each order once.
    catalog = cats.catalog_map(CatsOrder.query.all())
    for r in rows:
        key = (r["project"], r["subproject"], r["contract_position"])
        if r["project"] and key not in catalog:
            o = CatsOrder(project=r["project"], project_text=r["project_text"], subproject=r["subproject"],
                          subproject_text=r["subproject_text"], contract_position=r["contract_position"],
                          contract_position_text=r["contract_position_text"], product=r["product"],
                          activity=r["activity"])
            db.session.add(o)
            catalog[key] = o

    first = min(r["date"] for r in rows)
    up = CatsUpload(user_id=current_user.id, period=cats.period_key(first), filename=f.filename[:255],
                    row_count=len(rows), total_hours=sum(r["hours"] for r in rows))
    db.session.add(up)
    for r in rows:
        e = CatsEntry(upload=up, **r)
        e.category = cats.classify_with_catalog(e, catalog)
        db.session.add(e)
    db.session.commit()
    flash(f"{len(rows)} entries loaded for {cats.period_label(up.period)}.", "success")
    return redirect(url_for("cats.review", upload=up.id))


@bp.post("/uploads/<int:upload_id>/delete")
def upload_delete(upload_id):
    up = _own_upload_or_404(upload_id)
    db.session.delete(up)
    db.session.commit()
    flash("Upload deleted.", "success")
    return redirect(url_for("cats.review"))


@bp.post("/entries/<int:entry_id>/reclassify")
def entry_reclassify(entry_id):
    e = _own_entry_or_404(entry_id)
    o = db.session.get(CatsOrder, request.form.get("order_id", type=int) or 0)
    if not o or o.project != e.project:
        flash("Choose an order of the same project.", "error")
        return _back_to_review(e.upload)
    e.corrected_subproject = o.subproject
    e.corrected_subproject_text = o.subproject_text
    e.corrected_contract_position = o.contract_position
    e.corrected_product = o.product
    e.corrected_activity = o.activity
    db.session.commit()
    return _back_to_review(e.upload, _anchor=f"e{e.id}")


@bp.post("/entries/<int:entry_id>/dismiss")
def entry_dismiss(entry_id):
    e = _own_entry_or_404(entry_id)
    e.dismissed = True
    db.session.commit()
    return _back_to_review(e.upload, _anchor=f"e{e.id}")


@bp.post("/entries/<int:entry_id>/reset")
def entry_reset(entry_id):
    """Undo a reclassification or a "keep as is"."""
    e = _own_entry_or_404(entry_id)
    e.dismissed = False
    for f in ("subproject", "subproject_text", "contract_position", "product", "activity"):
        setattr(e, f"corrected_{f}", None)
    db.session.commit()
    return _back_to_review(e.upload, _anchor=f"e{e.id}")


@bp.post("/uploads/<int:upload_id>/export")
def upload_export(upload_id):
    up = _own_upload_or_404(upload_id)
    catalog = cats.catalog_map(CatsOrder.query.all())
    entries = list(up.entries)
    s = cats.summarize(entries, catalog)
    if up.user_id == current_user.id:
        # Feeds the team trend: one line per person and period.
        row = CatsReviewSummary.query.filter_by(user_id=up.user_id, period=up.period).first()
        if row is None:
            row = CatsReviewSummary(user_id=up.user_id, period=up.period)
            db.session.add(row)
        row.total_hours = s["total"]
        row.billable_pct = round(s["billable_ratio"] * 100)
        row.flagged_count = sum(1 for e in entries if e.dismissed or e.corrected) + len(s["flagged"])
        row.reclass_count = sum(1 for e in entries if e.corrected)
        row.reviewed_at = utcnow()
        db.session.commit()
    name = (up.user.full_name or up.user.username).replace(" ", "_")
    return Response(cats.build_csv(entries), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="PFM_corrected_{name}_{up.period}.csv"'})


# ---------------------------------------------------------------------------
# Orders catalog
# ---------------------------------------------------------------------------
@bp.get("/catalog")
def catalog():
    q = (request.args.get("q") or "").strip().lower()
    only_new = bool(request.args.get("new"))
    orders = CatsOrder.query.order_by(CatsOrder.project, CatsOrder.subproject, CatsOrder.contract_position).all()
    groups = {}
    for o in orders:
        g = groups.setdefault(o.project, {"project": o.project, "project_text": o.project_text, "items": []})
        g["items"].append(o)
    team_rules = {r.order_id: r for r in CatsRule.query.filter_by(scope="order", user_id=None)}
    category_rules = {r.category: r for r in CatsRule.query.filter_by(scope="category", user_id=None)}
    customers = {c.cats_number.strip(): c for c in Customer.query.filter(Customer.cats_number.isnot(None))
                 if c.cats_number and c.cats_number.strip()}

    def matches(g):
        if only_new and not any(o.needs_review for o in g["items"]):
            return False
        if not q:
            return True
        cust = customers.get(g["project"])
        hay = [g["project"], g["project_text"], cust.name if cust else ""]
        hay += [x for o in g["items"] for x in (o.subproject, o.subproject_text, o.contract_position_text)]
        return any(q in (h or "").lower() for h in hay)

    visible = sorted((g for g in groups.values() if matches(g)),
                     key=lambda g: (g["project_text"] or g["project"]).lower())
    return render_template(
        "cats/catalog.html", groups=visible, group_count=len(groups), q=request.args.get("q", ""), only_new=only_new,
        needs_review=sum(1 for o in orders if o.needs_review), team_rules=team_rules,
        category_rules=category_rules, categories=CATS_CATEGORIES, customers=customers,
    )


def _catalog_back():
    nxt = request.form.get("next") or ""
    if not nxt.startswith("/cats/catalog"):  # only back to the catalog, never elsewhere
        nxt = url_for("cats.catalog")
    return redirect(nxt)


@bp.post("/catalog/new")
def catalog_new():
    data = {f: (request.form.get(f) or "").strip() for f in ["project", "project_text"] + ORDER_FIELDS}
    if not data["project"]:
        flash("Project is required.", "error")
        return _catalog_back()
    db.session.add(CatsOrder(**data, needs_review=False))
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("This project / subproject / contract position already exists.", "error")
        return _catalog_back()
    flash("Order added.", "success")
    return _catalog_back()


@bp.post("/catalog/<int:order_id>")
def catalog_update(order_id):
    o = db.get_or_404(CatsOrder, order_id)
    for f in ORDER_FIELDS:
        if f in request.form:
            setattr(o, f, request.form[f].strip())
    if "category_override" in request.form:
        value = request.form["category_override"]
        o.category_override = value if value in CATEGORY_LABELS else None
    if "allowed" in request.form:
        o.allowed = request.form["allowed"] == "1"
    o.needs_review = False
    if current_user.is_admin and ("min_hours" in request.form or "max_hours" in request.form):
        _save_rule("order", None, {"min_hours": _float(request.form.get("min_hours")),
                                   "max_hours": _float(request.form.get("max_hours"))}, order_id=o.id)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("Another order already has this project / subproject / contract position.", "error")
        return _catalog_back()
    flash(f"Saved {o.label}.", "success")
    return _catalog_back()


@bp.post("/catalog/<int:order_id>/delete")
def catalog_delete(order_id):
    o = db.get_or_404(CatsOrder, order_id)
    db.session.delete(o)
    db.session.commit()
    flash("Order deleted, with its hour rules.", "success")
    return _catalog_back()


@bp.post("/catalog/project-text")
def catalog_project_text():
    project = request.form.get("project") or ""
    text = (request.form.get("project_text") or "").strip()
    for o in CatsOrder.query.filter_by(project=project):
        o.project_text = text
    db.session.commit()
    return _catalog_back()


@bp.post("/catalog/category-rules")
def catalog_category_rules():
    _require_admin()
    _save_category_rules(None)
    db.session.commit()
    flash("Category rules saved.", "success")
    return _catalog_back()


def _save_category_rules(user_id):
    for key, _ in CATS_CATEGORIES:
        _save_rule("category", user_id, {
            f: _float(request.form.get(f"{key}:{f}")) for f in ("min_hours", "max_hours", "min_pct", "max_pct")
        }, category=key)


# ---------------------------------------------------------------------------
# Team trend
# ---------------------------------------------------------------------------
@bp.get("/trend")
def trend():
    rows = CatsReviewSummary.query.order_by(CatsReviewSummary.reviewed_at.desc()).all()
    periods = sorted({r.period for r in rows})[-12:]
    people = sorted({r.user for r in rows}, key=lambda u: u.display_name.lower())
    grid = {(r.user_id, r.period): r for r in rows}
    return render_template("cats/trend.html", rows=rows, periods=periods, people=people, grid=grid,
                           period_label=cats.period_label)


# ---------------------------------------------------------------------------
# Admin: activity and per-person hour rules
# ---------------------------------------------------------------------------
@bp.get("/admin")
def admin():
    _require_admin()
    users = User.query.filter_by(active=True).order_by(User.full_name, User.username).all()
    today = date.today()
    weeks = [cats.iso_week_key(today - timedelta(weeks=i)) for i in range(WEEK_COUNT - 1, -1, -1)]
    activity = []
    for u in users:
        ups = CatsUpload.query.filter_by(user_id=u.id).order_by(CatsUpload.uploaded_at.desc()).all()
        sums = CatsReviewSummary.query.filter_by(user_id=u.id).order_by(CatsReviewSummary.reviewed_at.desc()).all()
        activity.append({
            "user": u, "weeks": {cats.iso_week_key(x.uploaded_at.date()) for x in ups},
            "last_upload": ups[0] if ups else None, "last_summary": sums[0] if sums else None,
            "reclassified": sum(s.reclass_count for s in sums), "flagged": sum(s.flagged_count for s in sums),
        })

    selected = db.session.get(User, request.args.get("user", type=int) or 0)
    user_rules, order_rules, orders = {}, {}, []
    if selected:
        for r in CatsRule.query.filter_by(user_id=selected.id):
            if r.scope == "category":
                user_rules[r.category] = r
            else:
                order_rules[r.order_id] = r
        orders = CatsOrder.query.order_by(CatsOrder.project_text, CatsOrder.subproject_text).all()
    return render_template(
        "cats/admin.html", activity=activity, weeks=weeks, users=users, selected=selected,
        user_rules=user_rules, order_rules=order_rules, orders=orders, categories=CATS_CATEGORIES,
        uploaded_this_week=sum(1 for a in activity if weeks[-1] in a["weeks"]),
        ever_reviewed=sum(1 for a in activity if a["last_summary"]), period_label=cats.period_label,
    )


@bp.post("/admin/rules/<int:user_id>")
def admin_rules(user_id):
    _require_admin()
    u = db.get_or_404(User, user_id)
    _save_category_rules(u.id)
    for o in CatsOrder.query.all():
        lo, hi = request.form.get(f"order{o.id}:min_hours"), request.form.get(f"order{o.id}:max_hours")
        if lo is None and hi is None:
            continue
        _save_rule("order", u.id, {"min_hours": _float(lo), "max_hours": _float(hi)}, order_id=o.id)
    db.session.commit()
    flash(f"Hour rules for {u.display_name} saved.", "success")
    return redirect(url_for("cats.admin", user=u.id))
