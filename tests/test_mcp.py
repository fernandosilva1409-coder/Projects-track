import json
from datetime import date
from decimal import Decimal

from app.extensions import db
from app.services import create_project_from_template
from app.models import ApiToken, AuditLog, Contract, Customer, CustomerBudget, Invoice, Project, ProjectTemplate, User


def _key(app, name="Claude"):
    with app.app_context():
        tok, raw = ApiToken.generate(name, User.query.first())
        db.session.add(tok)
        db.session.commit()
        return raw


def _data(app):
    with app.app_context():
        tpl = ProjectTemplate.query.filter_by(name="CSDB Multiclient & Kubernetes").one()
        c = Customer(name="Acme Pharma", country="ES")
        db.session.add(c)
        p = Project(customer=c, name="Acme CSDB", template=tpl, status="active", start_date=date(2026, 3, 1))
        db.session.add(p)
        create_project_from_template(p)
        db.session.add(Contract(project=p, reference="K-1", signed_date=date(2026, 2, 1), fixed_price=Decimal("10000"),
                                currency="EUR"))
        db.session.add(Invoice(project=p, number="INV-1", amount=Decimal("4000"), status="paid",
                               issue_date=date(2026, 4, 1), paid_date=date(2026, 5, 1)))
        db.session.add(Invoice(project=p, kind="credit_note", number="CN-1", amount=Decimal("500"), status="issued",
                               issue_date=date(2026, 6, 1)))
        db.session.add(CustomerBudget(customer=c, year=2026, amount=Decimal("20000"), currency="EUR"))
        db.session.commit()
        return c.id, p.id


def rpc(c, key, method, params=None, msg_id=1):
    body = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        body["params"] = params
    return c.post("/mcp", json=body, headers={"Authorization": f"Bearer {key}"} if key else {})


def call(c, key, tool, **args):
    r = rpc(c, key, "tools/call", {"name": tool, "arguments": args})
    assert r.status_code == 200, r.data
    res = r.get_json()["result"]
    return res, json.loads(res["content"][0]["text"])


def test_requires_valid_key(app):
    c = app.test_client()
    assert rpc(c, None, "tools/list").status_code == 401
    r = rpc(c, "pt_wrong", "tools/list")
    assert r.status_code == 401 and "Bearer" in r.headers["WWW-Authenticate"]
    # OAuth discovery probes get a 404, not the login page
    assert c.get("/.well-known/oauth-protected-resource/mcp").status_code == 404


def test_handshake_and_tools(app):
    key = _key(app)
    c = app.test_client()
    r = rpc(c, key, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                   "clientInfo": {"name": "t", "version": "1"}})
    res = r.get_json()["result"]
    assert res["protocolVersion"] == "2025-06-18" and "tools" in res["capabilities"]
    r = c.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
               headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 202
    tools = rpc(c, key, "tools/list").get_json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"get_overview", "list_projects", "get_project", "list_invoices", "budget_overview"} <= names
    assert all(t["annotations"]["readOnlyHint"] for t in tools)
    assert rpc(c, key, "nope").get_json()["error"]["code"] == -32601
    assert c.get("/mcp", headers={"Authorization": f"Bearer {key}"}).status_code == 405
    # unknown version: server answers with its latest
    r = rpc(c, key, "initialize", {"protocolVersion": "1999-01-01"})
    assert r.get_json()["result"]["protocolVersion"] == "2025-11-25"


def test_tools_return_data(app):
    key = _key(app)
    cid, pid = _data(app)
    c = app.test_client()

    _, d = call(c, key, "get_overview", year=2026)
    assert d["customers"] == 1 and d["invoices_in_year_by_currency"]["EUR"]["net_invoiced"] == 3500

    _, d = call(c, key, "list_projects", status="open")
    assert d["count"] == 1
    p = d["projects"][0]
    assert p["customer"] == "Acme Pharma" and p["contract_value"] == 10000 and p["remaining_to_invoice"] == 6500

    res, d = call(c, key, "get_project", project_id=pid)
    assert not res["isError"] and d["tasks"] and d["contracts"][0]["reference"] == "K-1"
    assert len(d["invoices"]) == 2

    _, d = call(c, key, "get_customer", name="acme")
    assert d["id"] == cid and d["budgets"][0]["amount"] == 20000

    _, d = call(c, key, "list_invoices", year=2026, kind="credit_note")
    assert d["count"] == 1 and d["invoices"][0]["signed_amount"] == -500

    _, d = call(c, key, "budget_overview", year=2026)
    row = d["rows"][0]
    assert row["budget"] == 20000 and row["invoiced"] == 3500 and row["contracted"] == 10000

    _, d = call(c, key, "list_tasks", project_id=pid)
    assert d["count"] > 0
    for tool in ("list_customers", "list_handovers", "get_history", "list_users"):
        res, _ = call(c, key, tool)
        assert not res["isError"]
    _, d = call(c, key, "list_users")
    assert "password_hash" not in json.dumps(d)

    # bad input is a tool error, not a crash
    res, d = call(c, key, "get_project", project_id=99999)
    assert res["isError"] and "not found" in d["error"]
    res, _ = call(c, key, "list_projects", status="weird")
    assert res["isError"]


def test_read_only_and_usage_not_in_history(app):
    key = _key(app)
    _data(app)
    c = app.test_client()
    with app.app_context():
        before = AuditLog.query.count()
    call(c, key, "list_projects")
    call(c, key, "get_overview")
    with app.app_context():
        assert AuditLog.query.count() == before
        assert ApiToken.query.one().last_used_at is not None


def test_admin_manages_keys(client, app):
    assert client.get("/settings/api-tokens").status_code == 200
    r = client.post("/settings/api-tokens", data={"name": "Claude - Fernando"})
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    raw = html.split('value="pt_')[1].split('"')[0]
    raw = "pt_" + raw
    with app.app_context():
        tok = ApiToken.query.one()
        assert tok.token_hash != raw and tok.token_hash == ApiToken.hash(raw)
        log = AuditLog.query.filter_by(entity="ApiToken").one()
        assert raw not in log.changes and tok.token_hash not in log.changes
    c = app.test_client()
    assert rpc(c, raw, "tools/list").status_code == 200
    client.post(f"/settings/api-tokens/{tok.id}/revoke")
    assert rpc(c, raw, "tools/list").status_code == 401


def test_non_admin_cannot_manage_keys(app):
    with app.app_context():
        u = User(username="jose", full_name="Jose")
        u.set_password("secret123")
        db.session.add(u)
        db.session.commit()
    c = app.test_client()
    c.post("/login", data={"username": "jose", "password": "secret123"})
    assert c.get("/settings/api-tokens").status_code == 403
    assert c.post("/settings/api-tokens", data={"name": "x"}).status_code == 403
