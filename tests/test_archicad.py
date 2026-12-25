"""HTTP client and instance discovery against a fake Archicad."""

from __future__ import annotations

import pytest

from archicad_mcp_hub.archicad import Archicad, ArchicadError, discover


def test_is_alive(archicad):
    assert Archicad(archicad.port).is_alive()


def test_product_info(archicad):
    info = Archicad(archicad.port).product_info()
    assert info["version"] == 30
    assert info["buildNumber"] == 3001
    assert info["languageCode"] == "INT"


def test_tapir_call_wraps_the_command_in_execute_add_on(archicad, calls):
    client = Archicad(archicad.port)
    result = client.run("GetProjectInfo", tapir=True)
    assert result["projectName"] == "Test House"
    sent = calls[-1]
    assert sent["command"] == "API.ExecuteAddOnCommand"
    addon = sent["parameters"]["addOnCommandId"]
    assert addon == {"commandNamespace": "TapirCommand", "commandName": "GetProjectInfo"}


def test_json_api_call_sends_the_plain_command(archicad, calls):
    result = Archicad(archicad.port).run("API.GetProductInfo")
    assert result["version"] == 30
    assert calls[-1] == {"command": "API.GetProductInfo"}


def test_failed_command_raises_with_message(archicad):
    client = Archicad(archicad.port)
    with pytest.raises(ArchicadError) as excinfo:
        client.run("NoSuchCommand", tapir=True)
    assert "Add-On command not found" in excinfo.value.message
    assert excinfo.value.command == "NoSuchCommand"


def test_tapir_availability(archicad):
    assert Archicad(archicad.port).tapir_available() is True


def test_describe_reports_project_and_tapir(archicad):
    instance = Archicad(archicad.port).describe()
    assert instance.project_name == "Test House"
    assert instance.tapir is True
    assert instance.version == 30
    assert instance.to_dict()["url"] == f"http://127.0.0.1:{archicad.port}"


def test_discover_finds_the_instance_on_its_port(archicad):
    found = discover(ports=[archicad.port])
    assert len(found) == 1
    assert found[0].port == archicad.port


def test_discover_ignores_closed_ports(archicad):
    found = discover(ports=[archicad.port, archicad.port + 1])
    assert [instance.port for instance in found] == [archicad.port]


def test_unreachable_host_raises_a_clear_error():
    with pytest.raises(ArchicadError) as excinfo:
        Archicad(1, timeout=0.2).run("API.IsAlive")
    assert "Cannot reach Archicad" in excinfo.value.message
