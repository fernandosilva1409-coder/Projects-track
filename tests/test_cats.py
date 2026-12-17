import io
from datetime import date, datetime

from openpyxl import Workbook

from app import cats
from app.extensions import db
from app.models import CatsEntry, CatsOrder, CatsReviewSummary, CatsRule, CatsUpload, Customer, User

HEADERS = ["Date", "Contract Position", "Contract Position Text", "Project", "Project Text", "Subproject",
           "Subproject Text", "Product", "Product Text", "Activity", "Activity Text", "Ticket", "Ticket Text",
           "Ticket System", "Comment", "Hours", "Last change"]

ROWS = [
    # billable customer work
    [datetime(2026, 7, 1), "10", "CP ten", "P100", "Cardinal Health", "S1", "Implementation billable",
     "PR", "Product", "AC", "Activity", "", "", "", "Workshop", 6, "x"],
    # customer work, non-billable -> flagged
    [datetime(2026, 7, 2), "10", "CP ten", "P100", "Cardinal Health", "S2", "Effort not billable",
     "PR", "Product", "AC", "Activity", "", "", "", "Fixing our bug", 2.5, "x"],
    # internal
    [datetime(2026, 7, 3), "", "", "P900", "Internal work", "", "", "", "", "", "", "", "", "", "Team meeting", 1, "x"],
    # customer work, other -> flagged
    [46207, "20", "CP twenty", "P200", "Basilea", "S9", "Support", "", "", "", "", "T-1", "", "JIRA", "Call", 1.5, "x"],
]


def _xlsx(rows=ROWS):
    wb = Workbook()
    ws = wb.active
    ws.append(HEADERS)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def _upload(client, data=None, name="PFM_Table-Export.xlsx"):
    return client.post("/cats/upload", data={"file": (data or _xlsx(), name)}, content_type="multipart/form-data")


def _login(app, username, admin=False):
    with app.app_context():
        u = User(username=username, full_name=username.title(), is_admin=admin)
        u.set_password("secret123")
        db.session.add(u)
        db.session.commit()
    c = app.test_client()
    assert c.post("/login", data={"username": username, "password": "secret123"}).status_code == 302
    return c


def test_classify_rules():
    assert cats.classify("Cardinal", "Effort not billable") == "non-billable"  # before the billable check
    assert cats.classify("Cardinal", "Implementation billable") == "billable"
    assert cats.classify("Internal work", "Meetings") == "internal"
    assert cats.classify("Cardinal", "") == "internal"
    assert cats.classify("Cardinal", "Support") == "other"
    assert cats.classify("Cardinal", "Support", "billable") == "billable"


def test_parse_csv_template_trailer():
    text = ("Date;Contract Position;Project;Subproject;Product;Activity;Ticket;Ticket System;Comment;Hours\n"
            "2026/07/01;10;P100;S1;PR;AC;;;Workshop;6,5\n"
            "----- delete from here -----\nNotes:\n- something\n")
    rows = cats.parse_export("Import.csv", text.encode())
    assert len(rows) == 1
    assert rows[0]["date"] == date(2026, 7, 1) and rows[0]["hours"] == 6.5 and rows[0]["project"] == "P100"


def test_parse_rejects_other_files():
    try:
        cats.parse_export("notes.pdf", b"x")
    except cats.ParseError:
        return
    raise AssertionError("expected ParseError")


def test_review_flow(client, app):
    assert client.get("/cats/").status_code == 200  # upload form
    r = _upload(client)
    assert r.status_code == 302
    with app.app_context():
        up = CatsUpload.query.one()
        assert up.period == "2026-07" and up.row_count == 4 and up.total_hours == 11
        assert CatsOrder.query.count() == 4  # every order seen goes into the catalog
        assert CatsOrder.query.filter_by(needs_review=True).count() == 4
        e_nb = CatsEntry.query.filter_by(subproject="S2").one()
        e_other = CatsEntry.query.filter_by(subproject="S9").one()
        assert e_other.date == date(2026, 7, 4)  # Excel serial date
        assert e_other.ticket_system == "JIRA" and e_nb.contract_position == "10"
        s1 = CatsOrder.query.filter_by(subproject="S1").one().id
        upload_id = up.id
        e_nb_id, e_other_id = e_nb.id, e_other.id

    page = client.get(f"/cats/?upload={upload_id}").get_data(as_text=True)
    assert "4 new orders in this upload" in page
    assert "Reclassify to" in page and page.count('class="badge on_hold">review') == 2

    # move the non-billable entry to the billable order of the same project
    assert client.post(f"/cats/entries/{e_nb_id}/reclassify", data={"order_id": s1}).status_code == 302
    assert client.post(f"/cats/entries/{e_other_id}/dismiss").status_code == 302
    page = client.get(f"/cats/?upload={upload_id}&filter=flagged").get_data(as_text=True)
    assert "No entries for this filter" in page

    r = client.post(f"/cats/uploads/{upload_id}/export")
    assert r.status_code == 200 and "attachment" in r.headers["Content-Disposition"]
    lines = r.get_data(as_text=True).split("\n")
    assert lines[0] == cats.CSV_HEADER
    assert "2026/07/02;10;P100;S1;PR;AC;;;Fixing our bug;2.50" in lines
    with app.app_context():
        s = CatsReviewSummary.query.one()
        assert s.billable_pct == round(8.5 / 11 * 100) and s.reclass_count == 1 and s.flagged_count == 2

    assert "Fernando" in client.get("/cats/trend").get_data(as_text=True)

    # undo the reclassification
    client.post(f"/cats/entries/{e_nb_id}/reset")
    with app.app_context():
        assert not db.session.get(CatsEntry, e_nb_id).corrected


def test_catalog_override_and_disable(client, app):
    _upload(client)
    with app.app_context():
        o = CatsOrder.query.filter_by(subproject="S9").one()
        oid, uid = o.id, CatsUpload.query.one().id
        db.session.add(Customer(name="Basilea Pharma", cats_number="P200"))
        db.session.commit()
    page = client.get("/cats/catalog").get_data(as_text=True)
    assert "Basilea Pharma" in page  # linked to the tracker customer by CATS number
    client.post(f"/cats/catalog/{oid}", data={"category_override": "billable", "allowed": "1", "subproject_text": "Support",
                                              "min_hours": "", "max_hours": "1"})
    with app.app_context():
        o = db.session.get(CatsOrder, oid)
        assert o.category_override == "billable" and not o.needs_review
        assert CatsRule.query.filter_by(order_id=oid, user_id=None).one().max_hours == 1
    page = client.get(f"/cats/?upload={uid}").get_data(as_text=True)
    assert "Over maximum." in page  # 1.5 h booked against max 1 h
    client.post(f"/cats/catalog/{oid}", data={"allowed": "0", "max_hours": ""})
    with app.app_context():
        assert CatsRule.query.count() == 0  # empty rule removed
        catalog = cats.catalog_map(CatsOrder.query.all())
        e = CatsEntry.query.filter_by(subproject="S9").one()
        assert cats.is_flagged(e, catalog)  # disabled order -> flagged even if billable


def test_category_and_personal_rules(client, app):
    _upload(client)
    client.post("/cats/catalog/category-rules", data={"billable:min_pct": "90"})
    with app.app_context():
        uid = CatsUpload.query.one().id
        me = User.query.filter_by(username="fernando").one().id
    assert "Below minimum." in client.get(f"/cats/?upload={uid}").get_data(as_text=True)
    # a personal rule replaces the team-wide one
    client.post(f"/cats/admin/rules/{me}", data={"billable:min_pct": "10"})
    assert "Below minimum." not in client.get(f"/cats/?upload={uid}").get_data(as_text=True)
    assert client.get(f"/cats/admin?user={me}").status_code == 200


def test_access_control(client, app):
    _upload(client)
    with app.app_context():
        up = CatsUpload.query.one()
        uid, eid = up.id, up.entries[0].id
    other = _login(app, "antonio")
    assert other.get(f"/cats/?upload={uid}").status_code == 403
    assert other.post(f"/cats/entries/{eid}/dismiss").status_code == 403
    assert other.post(f"/cats/uploads/{uid}/export").status_code == 403
    assert other.get("/cats/admin").status_code == 403
    assert other.post("/cats/catalog/category-rules", data={"billable:min_pct": "1"}).status_code == 403
    assert other.get("/cats/catalog").status_code == 200  # the catalog is shared
    assert other.get("/cats/").status_code == 200  # no uploads of their own yet
    # timesheet entries stay out of the shared history
    assert "Workshop" not in client.get("/history").get_data(as_text=True)


def test_bad_upload(client):
    r = _upload(client, io.BytesIO(b"not an excel"), "x.xlsx")
    assert r.status_code == 302 and "new=1" in r.headers["Location"]
    assert _upload(client, io.BytesIO(b"x"), "x.pdf").status_code == 302
