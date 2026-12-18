import pytest

from backend import model_config, pairing


def test_pairing_code_is_single_use():
    code, ttl = pairing.start_pairing("alice")
    assert ttl > 0 and len(code) == 9 and code[4] == "-"
    assert pairing.redeem(code) == "alice"
    assert pairing.redeem(code) is None


def test_pairing_code_is_forgiving_about_format():
    code, _ = pairing.start_pairing("alice")
    assert pairing.redeem(code.replace("-", "").lower()) == "alice"


def test_wrong_or_expired_codes_are_rejected(monkeypatch):
    assert pairing.redeem("AAAA-AAAA") is None
    assert pairing.redeem("") is None
    monkeypatch.setattr(pairing, "PAIR_TTL_SECONDS", -1)
    code, _ = pairing.start_pairing("alice")
    assert pairing.redeem(code) is None


def test_public_url_prefers_configured_address(monkeypatch):
    monkeypatch.setenv("SOVEREIGN_PUBLIC_URL", "https://laptop.tailnet.ts.net/")
    assert pairing.public_base_url("http://localhost:8000/") == "https://laptop.tailnet.ts.net"


def test_public_url_replaces_localhost_with_lan_ip(monkeypatch):
    monkeypatch.delenv("SOVEREIGN_PUBLIC_URL", raising=False)
    monkeypatch.setattr(pairing, "lan_ip", lambda: "192.168.1.20")
    assert pairing.public_base_url("http://localhost:8000/") == "http://192.168.1.20:8000"


def test_qr_code_is_svg():
    svg = pairing.qr_svg("http://192.168.1.20:8000/#pair=ABCD-EFGH")
    assert svg and svg.lstrip().startswith("<svg")


@pytest.mark.parametrize(
    "vram, tier",
    [(None, "small"), (4, "small"), (6, "small"), (8, "medium"), (12, "medium"), (16, "large"), (24, "large")],
)
def test_tier_is_picked_from_gpu_memory(vram, tier, monkeypatch):
    monkeypatch.delenv("SOVEREIGN_TIER", raising=False)
    assert model_config.select_tier(vram_gb=vram).name == tier


def test_tier_and_role_overrides(monkeypatch):
    assert model_config.select_tier(vram_gb=4, override="large").name == "large"
    with pytest.raises(ValueError):
        model_config.select_tier(override="huge")
    monkeypatch.setenv("SOVEREIGN_MODEL_CODER", "my-coder:latest")
    assert model_config.model_for("coder") == "my-coder:latest"
    with pytest.raises(ValueError):
        model_config.model_for("audio")


def test_router_picks_roles():
    from backend.router import TaskRouter

    router = TaskRouter()
    assert router.route_role("Write a Python script to sort a list") == "coder"
    assert router.route_role("Explain inflation simply") == "general"
    assert router.route_role("what is in this photo") == "vision"
    assert router.route_role("summarise", file_path="scan.jpg") == "vision"
    assert router.route_role("summarise", file_path="notes.txt") == "general"
    assert router.route("Explain inflation simply") == model_config.model_for("general")
