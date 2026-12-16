import io

from app.extensions import db
from app.models import Attachment, Customer, Handover, Project, ProjectTemplate, User
from tests.conftest import new_id


def _login(app, username, approver=False):
    with app.app_context():
        u = User(username=username, full_name=username.title(), can_approve_contracts=approver)
        u.set_password("secret123")
        db.session.add(u)
        db.session.commit()
    c = app.test_client()
    assert c.post("/login", data={"username": username, "password": "secret123"}).status_code == 302
    return c


def _status(app, hid):
    with app.app_context():
        return db.session.get(Handover, hid).status


def _upload(client, hid, kind, name="contract.pdf"):
    return client.post(f"/handovers/{hid}/files", data={"kind": kind, "file": (io.BytesIO(b"%PDF data"), name)},
                       content_type="multipart/form-data")


def test_handover_flow(client, app):
    sales = client  # fernando, admin but not an approver
    approver = _login(app, "jose", approver=True)
    with app.app_context():
        tid = ProjectTemplate.query.filter_by(name="CSDB Multiclient & Kubernetes").one().id
        pm_id = User.query.filter_by(username="jose").one().id

    assert sales.get("/handovers/").status_code == 200
    assert sales.get("/handovers/new").status_code == 200

    # customer is required (existing or new)
    r = sales.post("/handovers/new", data={"template_id": tid, "project_name": "X"})
    assert r.status_code == 200 and b"Choose a customer" in r.data

    r = sales.post("/handovers/new", data={
        "new_customer": "Beta Labs", "template_id": tid, "project_name": "Beta CSDB", "currency": "EUR",
        "effort_man_days": "30", "man_day_rate": "1200", "payment_terms": "50/50",
        "customer_contacts": "Ana, IT lead", "commitments": "Go-live before summer", "proposed_pm_id": pm_id,
        "expected_start": "2027-01-15",
    })
    assert r.status_code == 302, r.data
    hid = new_id(r)
    with app.app_context():
        h = db.session.get(Handover, hid)
        assert h.customer.name == "Beta Labs" and h.total_value == 36000 and h.status == "draft"
    assert b"Beta CSDB" in sales.get(f"/handovers/{hid}").data

    # cannot submit without the contract file
    sales.post(f"/handovers/{hid}/action/submit")
    assert _status(app, hid) == "draft"
    assert _upload(sales, hid, "contract_draft").status_code == 302
    sales.post(f"/handovers/{hid}/action/submit", data={"comment": "Please check the rate"})
    assert _status(app, hid) == "submitted"

    # locked while waiting; the contract under approval cannot change
    assert sales.get(f"/handovers/{hid}/edit").status_code == 302
    _upload(sales, hid, "contract_draft", "v2.pdf")
    with app.app_context():
        assert len(db.session.get(Handover, hid).files) == 1

    # only approvers can decide, and changes need a comment
    assert sales.post(f"/handovers/{hid}/action/approve").status_code == 403
    assert b"waiting for your approval" in approver.get("/").data
    approver.post(f"/handovers/{hid}/action/request_changes")
    assert _status(app, hid) == "submitted"
    approver.post(f"/handovers/{hid}/action/request_changes", data={"comment": "Rate too low"})
    assert _status(app, hid) == "changes_requested"
    assert b"Rate too low" in sales.get(f"/handovers/{hid}").data

    assert sales.post(f"/handovers/{hid}/edit", data={
        "customer_id": "", "new_customer": "", "template_id": tid, "project_name": "Beta CSDB",
        "currency": "EUR", "effort_man_days": "30", "man_day_rate": "1300",
    }).status_code == 200  # customer missing
    with app.app_context():
        cid = Customer.query.filter_by(name="Beta Labs").one().id
    assert sales.post(f"/handovers/{hid}/edit", data={
        "customer_id": cid, "template_id": tid, "project_name": "Beta CSDB", "currency": "EUR",
        "effort_man_days": "30", "man_day_rate": "1300", "proposed_pm_id": pm_id, "expected_start": "2027-01-15",
        "customer_contacts": "Ana, IT lead", "commitments": "Go-live before summer",
    }).status_code == 302
    sales.post(f"/handovers/{hid}/action/submit")
    approver.post(f"/handovers/{hid}/action/approve", data={"comment": "OK"})
    assert _status(app, hid) == "approved"

    # sent -> signed -> handed over
    assert sales.post(f"/handovers/{hid}/action/signed", data={"signed_date": "2026-12-20"}).status_code == 400
    sales.post(f"/handovers/{hid}/action/sent")
    sales.post(f"/handovers/{hid}/action/signed", data={"signed_date": "2026-12-20"})
    assert _status(app, hid) == "signed"
    assert _upload(sales, hid, "signed_contract", "signed.pdf").status_code == 302
    r = sales.post(f"/handovers/{hid}/handover", data={"project_manager_id": pm_id, "start_date": "2027-01-10"})
    assert r.status_code == 302
    pid = new_id(r)
    with app.app_context():
        h = db.session.get(Handover, hid)
        p = db.session.get(Project, pid)
        assert h.status == "handed_over" and h.project_id == pid
        assert p.project_manager_id == pm_id and str(p.start_date) == "2027-01-10"
        assert p.contract_value == 39000 and str(p.contracts[0].signed_date) == "2026-12-20"
        assert len(Attachment.query.filter_by(project_id=pid).all()) == 2
        assert "Go-live before summer" in p.notes[0].body
        first = next(t for t in p.tasks if t.name == "Contract signed and details uploaded")
        assert first.status == "done"
        assert h.approved_by.username == "jose"
    for url in [f"/projects/{pid}", f"/customers/{cid}", f"/handovers/{hid}", "/handovers/?status=all"]:
        assert sales.get(url).status_code == 200, url


def test_submitter_cannot_approve_own_contract(app):
    solo = _login(app, "antonio", approver=True)
    with app.app_context():
        cid = Customer(name="Solo")
        db.session.add(cid)
        db.session.commit()
        cid = cid.id
        tid = ProjectTemplate.query.first().id
    r = solo.post("/handovers/new", data={"customer_id": cid, "template_id": tid, "project_name": "P",
                                         "currency": "EUR", "fixed_price": "1000"})
    hid = new_id(r)
    _upload(solo, hid, "contract_draft")
    # nobody else can approve yet
    solo.post(f"/handovers/{hid}/action/submit")
    assert _status(app, hid) == "draft"
    _login(app, "jose", approver=True)
    solo.post(f"/handovers/{hid}/action/submit")
    assert _status(app, hid) == "submitted"
    solo.post(f"/handovers/{hid}/action/approve")
    assert _status(app, hid) == "submitted"


def test_user_form_sets_approver(client, app):
    r = client.post("/settings/users/new", data={"username": "maria", "full_name": "Maria", "active": "on",
                                                 "can_approve_contracts": "on", "password": "secret123"})
    assert r.status_code == 302
    with app.app_context():
        assert User.query.filter_by(username="maria").one().can_approve_contracts
    assert b"Contract approver" in client.get("/settings/users").data
