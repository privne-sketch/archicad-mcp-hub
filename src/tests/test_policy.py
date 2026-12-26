"""Safety policy."""


from archicad_mcp_hub.policy import Policy


def test_reads_are_always_allowed():
    for mode in ("read-only", "confirm-writes", "full"):
        decision = Policy(mode).decide("GetAllElements", "read")
        assert decision.allowed


def test_read_only_blocks_writes_even_with_confirmation():
    policy = Policy("read-only")
    decision = policy.decide("CreateWalls", "write", confirm=True)
    assert not decision.allowed
    assert "read-only" in decision.reason


def test_confirm_writes_requires_the_flag():
    policy = Policy("confirm-writes")
    blocked = policy.decide("CreateWalls", "write")
    assert not blocked.allowed
    assert blocked.needs_confirm
    allowed = policy.decide("CreateWalls", "write", confirm=True)
    assert allowed.allowed


def test_destructive_needs_confirmation():
    policy = Policy("confirm-writes")
    assert not policy.decide("DeleteElements", "destructive", confirm=False).allowed
    assert policy.decide("DeleteElements", "destructive", confirm=True).allowed


def test_full_mode_allows_everything():
    policy = Policy("full")
    assert policy.decide("CreateWalls", "write").allowed
    assert policy.decide("DeleteElements", "destructive").allowed


def test_unknown_risk_is_treated_as_a_write():
    assert not Policy("confirm-writes").decide("Mystery", "unknown").allowed
    assert Policy("confirm-writes").decide("Mystery", "unknown", confirm=True).allowed


def test_bad_mode_falls_back_to_the_safe_default():
    assert Policy("yolo").mode == "confirm-writes"


def test_environment_selects_the_mode(monkeypatch):
    monkeypatch.setenv("ARCHICAD_MCP_MODE", "read-only")
    assert Policy().mode == "read-only"
