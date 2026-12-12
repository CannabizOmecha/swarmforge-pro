from pathlib import Path

from tests.conftest import API_KEY, make_client

ROOT = Path(__file__).resolve().parents[1]


def test_root_reports_version(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.json()["service"] == "swarmforge-pro"


def test_health_and_ready(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    body = client.get("/readyz").json()
    assert body["status"] == "ready" and body["writes_enabled"] is False


def test_version(client):
    body = client.get("/version").json()
    assert body["environment"] == "test" and body["uptime_seconds"] >= 0


def test_agents_report_honest_status(client):
    agents = client.get("/agents").json()["agents"]
    assert {a["name"] for a in agents} == {"developer", "marketer", "analyst", "compliance"}
    assert all(a["status"] == "not_implemented" for a in agents)


def test_revenue_has_no_invented_number(client):
    body = client.get("/revenue").json()
    assert body["projection"] is None and body["source"] is None


def test_no_fabricated_values_anywhere_in_shipped_code():
    banned = ["3790", "Quantum OK", "NeuroSymbolic OK", "Causal OK", "Formal OK", "SVY"]
    for path in list((ROOT / "swarmforge").rglob("*")) + [ROOT / "main.py"]:
        if path.is_file() and path.suffix in {".py", ".html", ".js", ".css"}:
            text = path.read_text()
            for word in banned:
                assert word not in text, f"{word!r} found in {path.name}"


def test_dashboard_served_same_origin(client):
    r = client.get("/dashboard")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "127.0.0.1" not in r.text and "http://" not in r.text
    js = client.get("/static/dashboard.js")
    assert js.status_code == 200 and "127.0.0.1" not in js.text


# ---- auth on write actions -------------------------------------------------

def test_deploy_disabled_without_configured_key(client):
    r = client.post("/deploy", json={})
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "writes_disabled"


def test_deploy_rejects_missing_key(keyed_client):
    r = keyed_client.post("/deploy", json={})
    assert r.status_code == 401 and r.headers["www-authenticate"] == "ApiKey"


def test_deploy_rejects_wrong_key(keyed_client):
    r = keyed_client.post("/deploy", json={}, headers={"X-API-Key": "w" * 40})
    assert r.status_code == 401


def test_deploy_with_key_is_honest_not_implemented(keyed_client):
    r = keyed_client.post("/deploy", json={"agents": ["analyst"]}, headers={"X-API-Key": API_KEY})
    assert r.status_code == 501
    err = r.json()["error"]
    assert err["code"] == "not_implemented" and "Nothing was run" in err["message"]


def test_deploy_without_body_uses_defaults(keyed_client):
    r = keyed_client.post("/deploy", headers={"X-API-Key": API_KEY})
    assert r.status_code == 501


def test_deploy_validates_input(keyed_client):
    h = {"X-API-Key": API_KEY}
    assert keyed_client.post("/deploy", json={"agents": ["hacker"]}, headers=h).status_code == 422
    assert keyed_client.post("/deploy", json={"agents": []}, headers=h).status_code == 422
    assert keyed_client.post("/deploy", json={"surprise": 1}, headers=h).status_code == 422
    r = keyed_client.post("/deploy", content=b"{not json", headers={**h, "Content-Type": "application/json"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "invalid_request"


def test_auth_checked_before_body(keyed_client):
    # A bad body from an unauthenticated caller gets 401, not a validation hint.
    r = keyed_client.post("/deploy", json={"agents": ["hacker"]})
    assert r.status_code == 401


# ---- uniform errors ----------------------------------------------------------

def test_unknown_route_is_json_404(client):
    r = client.get("/nope")
    assert r.status_code == 404
    err = r.json()["error"]
    assert err["code"] == "not_found" and err["request_id"]


def test_wrong_method_is_json_405(client):
    r = client.get("/deploy")
    assert r.status_code == 405 and r.json()["error"]["code"] == "method_not_allowed"


def test_docs_can_be_turned_off():
    c = make_client(enable_docs="false")
    assert c.get("/docs").status_code == 404
    assert c.get("/openapi.json").status_code == 404


# ---- fixes from the independent review (Dec 12) -----------------------------

def test_bad_json_without_key_gets_401_not_parser_feedback(keyed_client):
    r = keyed_client.post("/deploy", content=b"{not json",
                          headers={"Content-Type": "application/json"})
    assert r.status_code == 401


def test_bad_json_with_writes_off_gets_503(client):
    r = client.post("/deploy", content=b"{not json",
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 503


def test_validation_errors_do_not_echo_input(keyed_client):
    r = keyed_client.post("/deploy", json={"agents": ["<script>evil</script>"]},
                          headers={"X-API-Key": API_KEY})
    assert r.status_code == 422 and "evil" not in r.text


def test_docs_off_by_default_in_production():
    from swarmforge.app import create_app
    from swarmforge.config import load_settings
    from tests.conftest import SyncASGIClient

    prod = SyncASGIClient(create_app(load_settings({})))
    assert prod.get("/docs").status_code == 404
    assert make_client().get("/docs").status_code == 200  # test environment
    forced = SyncASGIClient(create_app(load_settings({"SWARMFORGE_ENABLE_DOCS": "true"})))
    assert forced.get("/docs").status_code == 200



def test_http_500_detail_is_not_exposed(client):
    from fastapi import APIRouter, HTTPException

    router = APIRouter()

    @router.get("/secret-error")
    def secret_error():
        raise HTTPException(status_code=500, detail="private credential detail")

    client.app.include_router(router)
    response = client.get("/secret-error")
    assert response.status_code == 500
    assert "private credential detail" not in response.text
    assert response.json()["error"]["message"] == "The request could not be completed."
