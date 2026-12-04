CHART = "/api/v1/quality/spc/control-chart"


def test_envelope_and_trace_id(env):
    r = env.client.get(CHART, params={"machine": "B-LAM-02", "item": "impedance_ohm"},
                       headers={"Authorization": "Bearer tok-bob"})
    body = r.json()
    assert r.status_code == 200 and body["success"] is True and body["error"] is None
    assert set(body) >= {"success", "data", "error", "traceId"}
    assert r.headers["x-trace-id"] == body["traceId"] and len(body["traceId"]) == 32


def test_traceparent_is_reused(env):
    tid = "4bf92f3577b34da6a3ce929d0e0e4736"
    r = env.client.get(CHART, params={"machine": "B-LAM-02", "item": "impedance_ohm"},
                       headers={"Authorization": "Bearer tok-bob", "traceparent": f"00-{tid}-00f067aa0ba902b7-01"})
    assert r.json()["traceId"] == tid


def test_401_403_404_422(env):
    p = {"machine": "B-LAM-02", "item": "impedance_ohm"}
    assert env.client.get(CHART, params=p).json()["error"]["code"] == "UNAUTHORIZED"
    r = env.client.get(CHART, params=p, headers={"Authorization": "Bearer tok-alice"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN" and r.json()["data"] is None
    r = env.client.get(CHART, params={"machine": "X-1", "item": "impedance_ohm"}, headers={"Authorization": "Bearer tok-bob"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "MACHINE_NOT_FOUND"
    r = env.client.get(CHART, params={**p, "item": "copper_thickness_um"}, headers={"Authorization": "Bearer tok-bob"})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["field"] == "item"


def test_page_size_is_capped_with_warning(env):
    r = env.client.get("/api/v1/quality/meta/machines", params={"pageSize": 500},
                       headers={"Authorization": "Bearer tok-carol"}).json()
    assert r["pagination"]["pageSize"] == 100 and r["warnings"][0]["code"] == "PAGE_SIZE_LIMITED"


def test_machine_list_is_filtered_by_plant(env):
    r = env.client.get("/api/v1/quality/meta/machines", headers={"Authorization": "Bearer tok-alice"}).json()
    assert {m["plant"] for m in r["data"]} == {"A"}
