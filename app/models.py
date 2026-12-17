from datetime import date, datetime, timezone
from decimal import Decimal

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# Choice lists (value, label). Values are stored in the database.
# ---------------------------------------------------------------------------
PROJECT_STATUSES = [
    ("pre_project", "Pre-project"),
    ("active", "Active"),
    ("on_hold", "On hold"),
    ("live", "Live / hypercare"),
    ("closed", "Closed"),
    ("cancelled", "Cancelled"),
]
OPEN_PROJECT_STATUSES = ("pre_project", "active", "on_hold", "live")
TASK_STATUSES = [
    ("todo", "To do"),
    ("in_progress", "In progress"),
    ("blocked", "Blocked"),
    ("done", "Done"),
    ("na", "Not applicable"),
]
FINISHED_TASK_STATUSES = ("done", "na")
TASK_PHASES = [("pre", "Pre-project"), ("project", "Project")]
INVOICE_KINDS = [("invoice", "Invoice"), ("credit_note", "Credit note")]
INVOICE_STATUSES = [
    ("planned", "Planned"),
    ("to_issue", "To issue"),
    ("issued", "Issued"),
    ("sent", "Sent to customer"),
    ("paid", "Paid"),
    ("cancelled", "Cancelled"),
]
ONBOARDING_STATUSES = [
    ("not_started", "Not started"),
    ("in_progress", "In progress"),
    ("done", "Done"),
    ("na", "N/A"),
]
ENVIRONMENTS = [("INT", "INT"), ("PROD", "PROD"), ("OTHER", "Other")]
CURRENCIES = [("EUR", "EUR"), ("CHF", "CHF"), ("USD", "USD"), ("GBP", "GBP")]
ATTACHMENT_CATEGORIES = [
    ("contract", "Contract"),
    ("invoice", "Invoice / credit note"),
    ("documentation", "Project documentation"),
    ("other", "Other"),
]

HANDOVER_STATUSES = [
    ("draft", "Draft"),
    ("submitted", "Waiting for approval"),
    ("changes_requested", "Changes requested"),
    ("approved", "Approved"),
    ("sent", "Sent to customer"),
    ("signed", "Signed by customer"),
    ("handed_over", "Handed over"),
    ("lost", "Lost / cancelled"),
]
OPEN_HANDOVER_STATUSES = ("draft", "submitted", "changes_requested", "approved", "sent", "signed")
EDITABLE_HANDOVER_STATUSES = ("draft", "changes_requested")
HANDOVER_FILE_KINDS = [
    ("contract_draft", "Contract to approve"),
    ("signed_contract", "Signed contract"),
    ("offer", "Offer / quote"),
    ("other", "Other"),
]


def label(choices, value):
    return dict(choices).get(value, value or "")


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    full_name = db.Column(db.String(120))
    email = db.Column(db.String(200))
    password_hash = db.Column(db.String(255), nullable=False)
    is_admin = db.Column(db.Boolean, default=False, nullable=False)
    can_approve_contracts = db.Column(db.Boolean, default=False, nullable=False)
    active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)

    @property
    def is_active(self):
        return self.active

    @property
    def display_name(self):
        return self.full_name or self.username

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def __str__(self):
        return self.display_name


# ---------------------------------------------------------------------------
# Customers and contacts
# ---------------------------------------------------------------------------
class Customer(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), unique=True, nullable=False)
    vat_number = db.Column(db.String(60))
    cats_number = db.Column(db.String(60))  # SAP CATS number for time booking
    address = db.Column(db.Text)
    country = db.Column(db.String(80))
    website = db.Column(db.String(300))
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=utcnow)

    contacts = db.relationship(
        "Contact", backref="customer", cascade="all, delete-orphan", order_by="Contact.name"
    )
    projects = db.relationship("Project", backref="customer", order_by="Project.created_at.desc()")
    budgets = db.relationship(
        "CustomerBudget", backref="customer", cascade="all, delete-orphan", order_by="CustomerBudget.year.desc()"
    )

    @property
    def invoice_contacts(self):
        return [c for c in self.contacts if c.is_invoice_contact]

    def __str__(self):
        return self.name


class Contact(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customer.id"), nullable=False)
    name = db.Column(db.String(200), nullable=False)
    role = db.Column(db.String(120))
    email = db.Column(db.String(200))
    phone = db.Column(db.String(60))
    is_invoice_contact = db.Column(db.Boolean, default=False, nullable=False)
    notes = db.Column(db.Text)

    def __str__(self):
        return self.name


class CustomerBudget(db.Model):
    """Budget agreed with / expected from a customer for one calendar year."""

    __table_args__ = (db.UniqueConstraint("customer_id", "year", "currency", name="uq_budget_customer_year"),)

    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customer.id"), nullable=False)
    year = db.Column(db.Integer, nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    currency = db.Column(db.String(3), default="EUR", nullable=False)
    man_days = db.Column(db.Numeric(10, 2))
    notes = db.Column(db.Text)

    def __str__(self):
        return f"Budget {self.year}"


# ---------------------------------------------------------------------------
# Project templates (configured in Settings)
# ---------------------------------------------------------------------------
template_task_deps = db.Table(
    "template_task_deps",
    db.Column("task_id", db.Integer, db.ForeignKey("template_task.id", ondelete="CASCADE"), primary_key=True),
    db.Column("depends_on_id", db.Integer, db.ForeignKey("template_task.id", ondelete="CASCADE"), primary_key=True),
)


class ProjectTemplate(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), unique=True, nullable=False)
    description = db.Column(db.Text)
    active = db.Column(db.Boolean, default=True, nullable=False)

    tasks = db.relationship(
        "TemplateTask",
        backref="template",
        cascade="all, delete-orphan",
        order_by="(TemplateTask.phase.desc(), TemplateTask.position)",
    )

    def __str__(self):
        return self.name


class TemplateTask(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    template_id = db.Column(db.Integer, db.ForeignKey("project_template.id"), nullable=False)
    name = db.Column(db.String(200), nullable=False)
    phase = db.Column(db.String(20), default="project", nullable=False)
    position = db.Column(db.Integer, default=0, nullable=False)
    duration_days = db.Column(db.Integer)
    description = db.Column(db.Text)

    depends_on = db.relationship(
        "TemplateTask",
        secondary=template_task_deps,
        primaryjoin=id == template_task_deps.c.task_id,
        secondaryjoin=id == template_task_deps.c.depends_on_id,
        order_by="TemplateTask.position",
    )

    def __str__(self):
        return self.name


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------
project_task_deps = db.Table(
    "project_task_deps",
    db.Column("task_id", db.Integer, db.ForeignKey("project_task.id", ondelete="CASCADE"), primary_key=True),
    db.Column("depends_on_id", db.Integer, db.ForeignKey("project_task.id", ondelete="CASCADE"), primary_key=True),
)


class Project(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customer.id"), nullable=False)
    template_id = db.Column(db.Integer, db.ForeignKey("project_template.id"))
    name = db.Column(db.String(200), nullable=False)
    status = db.Column(db.String(20), default="pre_project", nullable=False)
    project_manager_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    start_date = db.Column(db.Date)
    target_go_live = db.Column(db.Date)
    go_live_date = db.Column(db.Date)
    controlling_project_ref = db.Column(db.String(120))
    sharepoint_url = db.Column(db.String(500))
    jira_url = db.Column(db.String(500))
    description = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=utcnow)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))

    template = db.relationship("ProjectTemplate")
    project_manager = db.relationship("User", foreign_keys=[project_manager_id])
    created_by = db.relationship("User", foreign_keys=[created_by_id])

    tasks = db.relationship(
        "ProjectTask",
        backref="project",
        cascade="all, delete-orphan",
        order_by="(ProjectTask.phase.desc(), ProjectTask.position)",
    )
    contracts = db.relationship("Contract", backref="project", cascade="all, delete-orphan", order_by="Contract.signed_date")
    cmos = db.relationship("CMO", backref="project", cascade="all, delete-orphan", order_by="CMO.name")
    serials = db.relationship("SerialNumber", backref="project", cascade="all, delete-orphan", order_by="SerialNumber.serial")
    invoices = db.relationship(
        "Invoice", backref="project", cascade="all, delete-orphan", order_by="Invoice.issue_date",
        foreign_keys="Invoice.project_id",
    )
    notes = db.relationship("Note", backref="project", cascade="all, delete-orphan", order_by="Note.created_at.desc()")
    attachments = db.relationship(
        "Attachment", backref="project", cascade="all, delete-orphan", order_by="Attachment.uploaded_at.desc()"
    )

    @property
    def status_label(self):
        return label(PROJECT_STATUSES, self.status)

    def tasks_in(self, phase):
        return [t for t in self.tasks if t.phase == phase]

    @property
    def progress(self):
        relevant = [t for t in self.tasks if t.status != "na"]
        if not relevant:
            return 0
        return round(100 * sum(1 for t in relevant if t.status == "done") / len(relevant))

    @property
    def is_open(self):
        return self.status in OPEN_PROJECT_STATUSES

    # -- money ----------------------------------------------------------
    @property
    def contract_value(self):
        return sum((c.total_value or Decimal(0)) for c in self.contracts)

    @property
    def contracted_days(self):
        return sum((c.effort_man_days or Decimal(0)) for c in self.contracts)

    def _sum_invoices(self, kind):
        return sum(
            (i.amount or Decimal(0)) for i in self.invoices
            if i.kind == kind and i.status in ("issued", "sent", "paid")
        )

    @property
    def invoiced_amount(self):
        return self._sum_invoices("invoice")

    @property
    def credited_amount(self):
        return self._sum_invoices("credit_note")

    @property
    def net_invoiced(self):
        return self.invoiced_amount - self.credited_amount

    @property
    def planned_amount(self):
        """Planned / to-issue invoices minus planned credit notes."""
        return sum(
            (i.signed_amount or Decimal(0)) for i in self.invoices if i.status in ("planned", "to_issue")
        )

    @property
    def paid_amount(self):
        return sum(
            (i.signed_amount or Decimal(0)) for i in self.invoices if i.status == "paid"
        )

    @property
    def remaining_to_invoice(self):
        return self.contract_value - self.net_invoiced

    @property
    def currency(self):
        for c in self.contracts:
            if c.currency:
                return c.currency
        return "EUR"

    def __str__(self):
        return self.name


class ProjectTask(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), nullable=False)
    template_task_id = db.Column(db.Integer, db.ForeignKey("template_task.id", ondelete="SET NULL"))
    name = db.Column(db.String(200), nullable=False)
    phase = db.Column(db.String(20), default="project", nullable=False)
    position = db.Column(db.Integer, default=0, nullable=False)
    status = db.Column(db.String(20), default="todo", nullable=False)
    assignee_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    due_date = db.Column(db.Date)
    completed_date = db.Column(db.Date)
    notes = db.Column(db.Text)

    assignee = db.relationship("User")
    depends_on = db.relationship(
        "ProjectTask",
        secondary=project_task_deps,
        primaryjoin=id == project_task_deps.c.task_id,
        secondaryjoin=id == project_task_deps.c.depends_on_id,
        order_by="ProjectTask.position",
    )

    @property
    def status_label(self):
        return label(TASK_STATUSES, self.status)

    @property
    def is_finished(self):
        return self.status in FINISHED_TASK_STATUSES

    @property
    def waiting_on(self):
        return [d for d in self.depends_on if not d.is_finished]

    @property
    def is_ready(self):
        return not self.is_finished and not self.waiting_on

    @property
    def is_overdue(self):
        return bool(self.due_date and not self.is_finished and self.due_date < date.today())

    def __str__(self):
        return self.name


class Contract(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), nullable=False)
    reference = db.Column(db.String(120))
    signed_date = db.Column(db.Date)
    start_date = db.Column(db.Date)
    end_date = db.Column(db.Date)
    scope = db.Column(db.Text)
    effort_man_days = db.Column(db.Numeric(10, 2))
    man_day_rate = db.Column(db.Numeric(12, 2))
    currency = db.Column(db.String(3), default="EUR")
    fixed_price = db.Column(db.Numeric(12, 2))
    payment_terms = db.Column(db.String(200))
    sharepoint_url = db.Column(db.String(500))
    notes = db.Column(db.Text)

    @property
    def total_value(self):
        if self.fixed_price is not None:
            return self.fixed_price
        if self.effort_man_days is not None and self.man_day_rate is not None:
            return Decimal(self.effort_man_days) * Decimal(self.man_day_rate)
        return None

    def __str__(self):
        return self.reference or f"Contract #{self.id}"


class CMO(db.Model):
    """Contract manufacturing organisation / partner to onboard."""

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), nullable=False)
    name = db.Column(db.String(200), nullable=False)
    location = db.Column(db.String(200))
    identifier = db.Column(db.String(120))
    contact_name = db.Column(db.String(200))
    contact_email = db.Column(db.String(200))
    contact_phone = db.Column(db.String(60))
    int_status = db.Column(db.String(20), default="not_started")
    prod_status = db.Column(db.String(20), default="not_started")
    notes = db.Column(db.Text)

    def __str__(self):
        return self.name


class SerialNumber(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), nullable=False)
    serial = db.Column(db.String(200), nullable=False)
    description = db.Column(db.String(300))
    environment = db.Column(db.String(10))
    issued_date = db.Column(db.Date)
    notes = db.Column(db.Text)

    def __str__(self):
        return self.serial


class Invoice(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), nullable=False)
    kind = db.Column(db.String(20), default="invoice", nullable=False)
    number = db.Column(db.String(80))
    description = db.Column(db.String(300))
    issue_date = db.Column(db.Date)
    due_date = db.Column(db.Date)
    paid_date = db.Column(db.Date)
    man_days = db.Column(db.Numeric(10, 2))
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    currency = db.Column(db.String(3), default="EUR")
    status = db.Column(db.String(20), default="planned", nullable=False)
    related_invoice_id = db.Column(db.Integer, db.ForeignKey("invoice.id", ondelete="SET NULL"))
    notes = db.Column(db.Text)

    related_invoice = db.relationship("Invoice", remote_side=[id], foreign_keys=[related_invoice_id])

    @property
    def kind_label(self):
        return label(INVOICE_KINDS, self.kind)

    @property
    def status_label(self):
        return label(INVOICE_STATUSES, self.status)

    @property
    def signed_amount(self):
        if self.amount is None:
            return None
        return -self.amount if self.kind == "credit_note" else self.amount

    def report_year(self, default_year=None):
        """Year the invoice counts in for yearly reports: issue date, else
        due date, else paid date. Invoices without any date count in
        ``default_year`` (the current year) so they are not silently left out."""
        d = self.issue_date or self.due_date or self.paid_date
        return d.year if d else default_year

    @property
    def is_overdue(self):
        return bool(self.due_date and self.status in ("issued", "sent") and self.due_date < date.today())

    def __str__(self):
        prefix = "CN" if self.kind == "credit_note" else "INV"
        if self.number and self.number.upper().startswith(prefix):
            return self.number
        return f"{prefix} {self.number or '#' + str(self.id)}"


class Note(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(db.DateTime, default=utcnow)
    body = db.Column(db.Text, nullable=False)

    user = db.relationship("User")

    def __str__(self):
        return (self.body or "")[:60]


class Attachment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), nullable=False)
    category = db.Column(db.String(20), default="other")
    description = db.Column(db.String(300))
    original_name = db.Column(db.String(300), nullable=False)
    stored_name = db.Column(db.String(100), nullable=False, unique=True)
    size = db.Column(db.Integer)
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    uploaded_at = db.Column(db.DateTime, default=utcnow)

    uploaded_by = db.relationship("User")

    def __str__(self):
        return self.original_name


class AuditLog(db.Model):
    """Append-only history of every change made in the app."""

    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime, default=utcnow, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"))
    action = db.Column(db.String(10), nullable=False)  # create / update / delete
    entity = db.Column(db.String(50), nullable=False, index=True)
    entity_id = db.Column(db.Integer)
    project_id = db.Column(db.Integer, index=True)  # no FK: keep history after deletes
    customer_id = db.Column(db.Integer, index=True)
    summary = db.Column(db.String(300))
    changes = db.Column(db.Text)  # JSON {field: [old, new]}

    user = db.relationship("User")


# ---------------------------------------------------------------------------
# Sales -> implementation handover
# ---------------------------------------------------------------------------
class Handover(db.Model):
    """What Sales gives the implementation team for a new deal: customer,
    product, contract terms and key information. The contract is approved
    internally before it is sent to the customer; once signed, the handover
    creates the project."""

    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customer.id"), nullable=False)
    template_id = db.Column(db.Integer, db.ForeignKey("project_template.id"))
    project_name = db.Column(db.String(200), nullable=False)
    status = db.Column(db.String(20), default="draft", nullable=False)
    sales_owner_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    proposed_pm_id = db.Column(db.Integer, db.ForeignKey("user.id"))

    # contract
    contract_reference = db.Column(db.String(120))
    effort_man_days = db.Column(db.Numeric(10, 2))
    man_day_rate = db.Column(db.Numeric(12, 2))
    fixed_price = db.Column(db.Numeric(12, 2))
    currency = db.Column(db.String(3), default="EUR")
    payment_terms = db.Column(db.String(200))
    contract_start = db.Column(db.Date)
    contract_end = db.Column(db.Date)
    sharepoint_url = db.Column(db.String(500))

    # project information
    expected_start = db.Column(db.Date)
    target_go_live = db.Column(db.Date)
    scope = db.Column(db.Text)
    customer_contacts = db.Column(db.Text)
    sites_cmos = db.Column(db.Text)
    commitments = db.Column(db.Text)
    risks = db.Column(db.Text)
    notes = db.Column(db.Text)

    # workflow
    submitted_at = db.Column(db.DateTime)
    submitted_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    approved_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    approved_at = db.Column(db.DateTime)
    sent_at = db.Column(db.DateTime)
    signed_date = db.Column(db.Date)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id", ondelete="SET NULL"))
    handed_over_at = db.Column(db.DateTime)

    created_at = db.Column(db.DateTime, default=utcnow)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))

    customer = db.relationship("Customer", backref="handovers")
    template = db.relationship("ProjectTemplate")
    sales_owner = db.relationship("User", foreign_keys=[sales_owner_id])
    proposed_pm = db.relationship("User", foreign_keys=[proposed_pm_id])
    submitted_by = db.relationship("User", foreign_keys=[submitted_by_id])
    approved_by = db.relationship("User", foreign_keys=[approved_by_id])
    created_by = db.relationship("User", foreign_keys=[created_by_id])
    project = db.relationship("Project", backref="handovers")
    files = db.relationship(
        "HandoverFile", backref="handover", cascade="all, delete-orphan", order_by="HandoverFile.uploaded_at.desc()"
    )
    events = db.relationship(
        "HandoverEvent", backref="handover", cascade="all, delete-orphan", order_by="HandoverEvent.created_at.desc()"
    )

    @property
    def status_label(self):
        return label(HANDOVER_STATUSES, self.status)

    @property
    def is_editable(self):
        return self.status in EDITABLE_HANDOVER_STATUSES

    @property
    def is_open(self):
        return self.status in OPEN_HANDOVER_STATUSES

    @property
    def total_value(self):
        if self.fixed_price is not None:
            return self.fixed_price
        if self.effort_man_days is not None and self.man_day_rate is not None:
            return Decimal(self.effort_man_days) * Decimal(self.man_day_rate)
        return None

    def files_of(self, kind):
        return [f for f in self.files if f.kind == kind]

    def __str__(self):
        return f"Handover {self.project_name}"


class HandoverFile(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    handover_id = db.Column(db.Integer, db.ForeignKey("handover.id"), nullable=False)
    kind = db.Column(db.String(20), default="other", nullable=False)
    description = db.Column(db.String(300))
    original_name = db.Column(db.String(300), nullable=False)
    stored_name = db.Column(db.String(100), nullable=False, unique=True)
    size = db.Column(db.Integer)
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    uploaded_at = db.Column(db.DateTime, default=utcnow)

    uploaded_by = db.relationship("User")

    @property
    def kind_label(self):
        return label(HANDOVER_FILE_KINDS, self.kind)

    def __str__(self):
        return self.original_name


class HandoverEvent(db.Model):
    """Workflow step with an optional comment (submit, approve, request changes...)."""

    id = db.Column(db.Integer, primary_key=True)
    handover_id = db.Column(db.Integer, db.ForeignKey("handover.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(db.DateTime, default=utcnow)
    action = db.Column(db.String(30), nullable=False)
    comment = db.Column(db.Text)

    user = db.relationship("User")

    def __str__(self):
        return self.action


# ---------------------------------------------------------------------------
# API tokens for the MCP endpoint (read-only data export)
# ---------------------------------------------------------------------------
class ApiToken(db.Model):
    """Key that lets an MCP client (e.g. a Claude custom connector) read the
    data. Only a SHA-256 hash is stored; the key is shown once on creation."""

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    token_hash = db.Column(db.String(64), unique=True, nullable=False)
    prefix = db.Column(db.String(16), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"))
    last_used_at = db.Column(db.DateTime)
    revoked_at = db.Column(db.DateTime)

    created_by = db.relationship("User")

    @property
    def is_active(self):
        return self.revoked_at is None

    @staticmethod
    def hash(raw):
        import hashlib

        return hashlib.sha256(raw.encode()).hexdigest()

    @classmethod
    def generate(cls, name, user=None):
        """Create a token; returns (token, raw_key). The raw key is not stored."""
        import secrets

        raw = "pt_" + secrets.token_urlsafe(32)
        tok = cls(name=name, token_hash=cls.hash(raw), prefix=raw[:10], created_by=user)
        return tok, raw

    @classmethod
    def find_active(cls, raw):
        if not raw:
            return None
        return cls.query.filter_by(token_hash=cls.hash(raw), revoked_at=None).first()

    def __str__(self):
        return f"API key {self.name}"


# ---------------------------------------------------------------------------
# CATS review: check hours booked in CATS/PFM before they go back to SAP.
# Ported from the standalone cats_review app (Next.js). See app/cats.py.
# ---------------------------------------------------------------------------
CATS_CATEGORIES = [
    ("billable", "Billable"),
    ("non-billable", "Non-billable"),
    ("internal", "Internal"),
    ("vacation", "Vacation"),
    ("other", "Other"),
]


class CatsOrder(db.Model):
    """An order you can book time on: project / subproject / contract position.
    Filled automatically from every uploaded export, and editable by hand."""

    __tablename__ = "cats_order"
    __table_args__ = (db.UniqueConstraint("project", "subproject", "contract_position", name="uq_cats_order"),)

    id = db.Column(db.Integer, primary_key=True)
    project = db.Column(db.String(60), nullable=False)
    project_text = db.Column(db.String(255), nullable=False, default="")
    subproject = db.Column(db.String(60), nullable=False, default="")
    subproject_text = db.Column(db.String(255), nullable=False, default="")
    contract_position = db.Column(db.String(60), nullable=False, default="")
    contract_position_text = db.Column(db.String(255), nullable=False, default="")
    product = db.Column(db.String(60), nullable=False, default="")
    activity = db.Column(db.String(60), nullable=False, default="")
    allowed = db.Column(db.Boolean, nullable=False, default=True)
    category_override = db.Column(db.String(20))
    needs_review = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=utcnow)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    rules = db.relationship("CatsRule", back_populates="order", cascade="all, delete-orphan")

    @property
    def key(self):
        return (self.project, self.subproject, self.contract_position)

    @property
    def label(self):
        client = self.project_text or self.project
        sub = self.subproject_text or self.subproject or self.contract_position_text or self.contract_position
        return f"{client} — {sub}" if sub else client

    def __str__(self):
        return f"CATS order {self.label}"


class CatsRule(db.Model):
    """Min/max hours (and % for categories) per review period, for one order or
    one category. user_id empty = team-wide; set = replaces it for that person."""

    __tablename__ = "cats_rule"

    id = db.Column(db.Integer, primary_key=True)
    scope = db.Column(db.String(10), nullable=False)  # order | category
    order_id = db.Column(db.Integer, db.ForeignKey("cats_order.id", ondelete="CASCADE"))
    category = db.Column(db.String(20))
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"))
    min_hours = db.Column(db.Float)
    max_hours = db.Column(db.Float)
    min_pct = db.Column(db.Float)
    max_pct = db.Column(db.Float)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)

    order = db.relationship("CatsOrder", back_populates="rules")
    user = db.relationship("User")

    @property
    def is_empty(self):
        return all(v is None for v in (self.min_hours, self.max_hours, self.min_pct, self.max_pct))

    def __str__(self):
        target = self.order.label if self.order else label(CATS_CATEGORIES, self.category)
        who = f" for {self.user.display_name}" if self.user else ""
        return f"CATS hour rule {target}{who}"


class CatsUpload(db.Model):
    __tablename__ = "cats_upload"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    period = db.Column(db.String(7), nullable=False)  # yyyy-mm
    filename = db.Column(db.String(255))
    row_count = db.Column(db.Integer, nullable=False, default=0)
    total_hours = db.Column(db.Float, nullable=False, default=0)
    uploaded_at = db.Column(db.DateTime, default=utcnow)

    user = db.relationship("User")
    entries = db.relationship("CatsEntry", back_populates="upload", cascade="all, delete-orphan",
                              order_by="CatsEntry.date")


class CatsEntry(db.Model):
    """One timesheet line of an uploaded export."""

    __tablename__ = "cats_entry"

    id = db.Column(db.Integer, primary_key=True)
    upload_id = db.Column(db.Integer, db.ForeignKey("cats_upload.id", ondelete="CASCADE"), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False)
    contract_position = db.Column(db.String(60), nullable=False, default="")
    contract_position_text = db.Column(db.String(255), nullable=False, default="")
    project = db.Column(db.String(60), nullable=False, default="")
    project_text = db.Column(db.String(255), nullable=False, default="")
    subproject = db.Column(db.String(60), nullable=False, default="")
    subproject_text = db.Column(db.String(255), nullable=False, default="")
    product = db.Column(db.String(60), nullable=False, default="")
    product_text = db.Column(db.String(255), nullable=False, default="")
    activity = db.Column(db.String(60), nullable=False, default="")
    activity_text = db.Column(db.String(255), nullable=False, default="")
    ticket = db.Column(db.String(120), nullable=False, default="")
    ticket_system = db.Column(db.String(60), nullable=False, default="")
    comment = db.Column(db.Text, nullable=False, default="")
    hours = db.Column(db.Float, nullable=False, default=0)
    category = db.Column(db.String(20), nullable=False)  # as classified at upload; see cats.effective_category
    corrected_subproject = db.Column(db.String(60))
    corrected_subproject_text = db.Column(db.String(255))
    corrected_contract_position = db.Column(db.String(60))
    corrected_product = db.Column(db.String(60))
    corrected_activity = db.Column(db.String(60))
    dismissed = db.Column(db.Boolean, nullable=False, default=False)

    upload = db.relationship("CatsUpload", back_populates="entries")

    @property
    def corrected(self):
        return self.corrected_subproject is not None or self.corrected_contract_position is not None


class CatsReviewSummary(db.Model):
    """Saved each time someone exports a corrected CSV; feeds the team trend."""

    __tablename__ = "cats_review_summary"
    __table_args__ = (db.UniqueConstraint("user_id", "period", name="uq_cats_review_summary"),)

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    period = db.Column(db.String(7), nullable=False)
    total_hours = db.Column(db.Float, nullable=False, default=0)
    billable_pct = db.Column(db.Integer, nullable=False, default=0)
    flagged_count = db.Column(db.Integer, nullable=False, default=0)
    reclass_count = db.Column(db.Integer, nullable=False, default=0)
    reviewed_at = db.Column(db.DateTime, default=utcnow)

    user = db.relationship("User")
