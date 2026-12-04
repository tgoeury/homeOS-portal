import json

from app.registry import HealthResult, Registry, sanitize_info

R = "homeos-registry"


def info(sid="svc", **kw):
    d = {"id": sid, "name": "Service", "port": 8050, "health_url": "http://h:8050/health"}
    d.update(kw)
    return json.dumps(d).encode()


def make(tmp_path=None):
    return Registry(R, tmp_path / "registry.json" if tmp_path else None)


def test_lifecycle_online_offline_online():
    reg = make()
    assert reg.handle_message(f"{R}/svc/info", info(), now=100)
    assert reg.services["svc"].status == "unknown"
    assert reg.handle_message(f"{R}/svc/state", b"online", now=101)
    assert reg.services["svc"].status == "online"
    assert reg.services["svc"].last_online == 101

    assert reg.handle_message(f"{R}/svc/state", b"offline", now=200)
    e = reg.services["svc"]
    assert e.status == "offline" and e.state_since == 200 and e.last_online == 101

    assert reg.handle_message(f"{R}/svc/state", b"online", now=300)
    assert reg.services["svc"].status == "online"


def test_stopped_is_distinct_from_offline():
    reg = make()
    reg.handle_message(f"{R}/svc/info", info())
    reg.handle_message(f"{R}/svc/state", b"stopped")
    assert reg.services["svc"].status == "stopped"


def test_repeated_identical_message_is_not_a_change():
    reg = make()
    reg.handle_message(f"{R}/svc/info", info())
    reg.handle_message(f"{R}/svc/state", b"online")
    assert not reg.handle_message(f"{R}/svc/state", b"online")
    assert not reg.handle_message(f"{R}/svc/info", info())


def test_empty_payloads_forget_service():
    reg = make()
    reg.handle_message(f"{R}/svc/info", info())
    reg.handle_message(f"{R}/svc/state", b"offline")
    reg.handle_message(f"{R}/svc/info", b"")
    assert "svc" in reg.services
    assert reg.handle_message(f"{R}/svc/state", b"")
    assert "svc" not in reg.services


def test_invalid_messages_ignored():
    reg = make()
    assert not reg.handle_message("homeos/svc/state", b"online")
    assert not reg.handle_message(f"{R}/svc/other", b"x")
    assert not reg.handle_message(f"{R}/Bad ID/state", b"online")
    assert not reg.handle_message(f"{R}/a/b/state", b"online")
    assert not reg.handle_message(f"{R}/svc/info", b"{not json")
    assert reg.services.get("svc") is None
    reg.handle_message(f"{R}/svc/state", b"online")
    assert not reg.handle_message(f"{R}/svc/state", b"rebooting")
    assert reg.services["svc"].state == "online"


def test_health_merge_gives_degraded():
    reg = make()
    reg.handle_message(f"{R}/svc/info", info())
    reg.handle_message(f"{R}/svc/state", b"online")
    assert reg.probe_targets() == [("svc", "http://h:8050/health")]

    assert reg.set_health("svc", HealthResult(ok=False, detail="timeout"))
    assert reg.services["svc"].status == "degraded"
    assert reg.set_health("svc", HealthResult(ok=True))
    assert reg.services["svc"].status == "online"
    assert reg.set_health("svc", HealthResult(ok=True, degraded=True, detail="mqtt down"))
    assert reg.services["svc"].status == "degraded"
    # Même résultat : rien à pousser.
    assert not reg.set_health("svc", HealthResult(ok=True, degraded=True, detail="mqtt down"))


def test_health_reset_on_state_change_and_ignored_when_not_online():
    reg = make()
    reg.handle_message(f"{R}/svc/info", info())
    reg.handle_message(f"{R}/svc/state", b"online")
    reg.set_health("svc", HealthResult(ok=False))
    reg.handle_message(f"{R}/svc/state", b"offline")
    assert reg.services["svc"].health is None
    assert reg.probe_targets() == []
    assert not reg.set_health("svc", HealthResult(ok=True))


def test_service_without_health_url_is_online_and_not_probed():
    reg = make()
    reg.handle_message(f"{R}/ft/info", json.dumps({"name": "File transfer"}).encode())
    reg.handle_message(f"{R}/ft/state", b"online")
    assert reg.services["ft"].status == "online"
    assert reg.probe_targets() == []


def test_sanitize_info_filters_fields_and_links():
    out = sanitize_info("svc", {
        "name": "X", "port": "8050", "order": True, "url": "javascript:alert(1)",
        "health_url": "http://ok/health", "evil": "<script>", "icon": 3,
    })
    assert out == {"id": "svc", "name": "X", "port": 8050, "health_url": "http://ok/health"}
    assert sanitize_info("svc", ["not", "a", "dict"]) is None
    assert sanitize_info("svc", {})["name"] == "svc"


def test_sort_by_category_order_name():
    reg = make()
    reg.handle_message(f"{R}/b/info", json.dumps({"name": "B", "category": "dashboard", "order": 20}).encode())
    reg.handle_message(f"{R}/a/info", json.dumps({"name": "A", "category": "dashboard", "order": 10}).encode())
    reg.handle_message(f"{R}/c/info", json.dumps({"name": "C", "category": "data"}).encode())
    assert [s["id"] for s in reg.to_public()] == ["a", "b", "c"]


def test_snapshot_roundtrip(tmp_path):
    reg = make(tmp_path)
    reg.handle_message(f"{R}/svc/info", info(), now=10)
    reg.handle_message(f"{R}/svc/state", b"online", now=11)
    reg.set_health("svc", HealthResult(ok=False))

    reg2 = make(tmp_path)
    assert reg2.load() == 1
    e = reg2.services["svc"]
    assert e.state == "online" and e.info["port"] == 8050 and e.last_online == 11
    assert e.health is None  # la sonde n'est pas persistée


def test_corrupt_snapshot_is_ignored(tmp_path):
    (tmp_path / "registry.json").write_text("{oops")
    assert make(tmp_path).load() == 0


def test_purge_unconfirmed_after_reconnect(tmp_path):
    reg = make(tmp_path)
    reg.handle_message(f"{R}/kept/state", b"online")
    reg.handle_message(f"{R}/gone/state", b"offline")

    session = reg.begin_session()
    # Le broker ne re-livre que "kept" : "gone" a été oublié entre-temps.
    reg.handle_message(f"{R}/kept/state", b"online")
    assert reg.purge_unconfirmed(session) == ["gone"]
    assert set(reg.services) == {"kept"}


def test_purge_is_noop_for_stale_session():
    reg = make()
    old = reg.begin_session()
    reg.handle_message(f"{R}/svc/state", b"online")
    reg.begin_session()
    assert reg.purge_unconfirmed(old) == []
    assert "svc" in reg.services
