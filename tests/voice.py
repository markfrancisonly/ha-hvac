"""Offline Alexa and climate smoke test. Run python3 tests/voice.py /path/to/custom_components."""

import asyncio
from types import SimpleNamespace

from control import World
from homeassistant.components.alexa.handlers import HANDLERS
from homeassistant.components.alexa.state_report import AlexaDirective
from homeassistant.components.climate import HVACMode
from homeassistant.components.climate.services import SET_TEMPERATURE_SCHEMA, _async_service_temperature_set
from homeassistant.core import Context, ServiceCall, State
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

THERMOSTAT = "Alexa.ThermostatController"


async def main():
    # Both switched off, with neither room at a comfort limit: at one, Auto would switch its thermostat on by itself.
    world = World(up="off", down="off", up_room=69, down_room=74, outdoor=80)
    hass = world.hass
    hass.config = SimpleNamespace(units=US_CUSTOMARY_SYSTEM)
    virtual = {v.entity_id: v for v in world.v.values()}
    config = SimpleNamespace(should_expose=virtual.__contains__, entity_config={})

    async def route(domain, service, data, blocking, context):
        # Await Alexa's normally nonblocking call so a failed service fails the test.
        if (entity := virtual.get(data["entity_id"])) is None:
            return await world.call(domain, service, data, blocking, context)
        assert domain == "climate"
        entity.async_set_context(context)
        if service == "set_hvac_mode":
            assert set(data) == {"entity_id", "hvac_mode"}
            return await entity.async_handle_set_hvac_mode_service(HVACMode(data["hvac_mode"]))
        assert service == "set_temperature" and set(data) == {"entity_id", "temperature"}
        call = ServiceCall(hass, domain, service, SET_TEMPERATURE_SCHEMA(data), context)
        await _async_service_temperature_set(entity, call)

    hass.services.async_call = route
    for zone in world.v:
        world.show(zone, temperature=None)  # Off has no current target.
    await world.look()

    async def request(zone, name, payload=None, context=None):
        entity = world.v[zone]
        attrs = {**entity.capability_attributes, **entity.state_attributes, "supported_features": entity.supported_features}
        assert not {"target_temp_low", "target_temp_high"} & attrs.keys()
        world.states[entity.entity_id] = State(entity.entity_id, entity.state, attrs)
        directive = AlexaDirective({"directive": {
            "header": {"namespace": "Alexa" if name == "ReportState" else THERMOSTAT, "name": name},
            "endpoint": {"endpointId": entity.entity_id.replace(".", "#")},
            "payload": payload or {},
        }})
        directive.load_entity(hass, config)
        interface = next(i for i in directive.endpoint.interfaces() if i.name() == THERMOSTAT)
        assert {p["name"] for p in interface.properties_supported()} == {"thermostatMode", "targetSetpoint"}
        assert "AUTO" in interface.configuration()["supportedModes"]
        response = await HANDLERS[directive.namespace, name](hass, config, directive, context or Context())
        response.merge_context_properties(directive.endpoint)
        if name == "ReportState":
            assert response.name == "StateReport"
        properties = response.serialize()["context"]["properties"]
        return {p["name"]: p["value"] for p in properties if p["namespace"] == THERMOSTAT}

    def target(value):
        return {"targetSetpoint": {"value": value, "scale": "FAHRENHEIT"}}

    async def check_report(zone, mode, value):
        assert await request(zone, "ReportState") == {"thermostatMode": mode, **target(value)}
        real = world.states[f"climate.{zone}"]
        assert real.state == mode.lower() and real.attributes["temperature"] == value
        assert world.v[zone].extra_state_attributes["automatic"]

    expected = {}
    for zone, value in (("up", 68), ("down", 72)):
        assert await request(zone, "ReportState") == {"thermostatMode": "OFF"}
        context = Context()
        start = len(world.sent)
        await request(zone, "SetTargetTemperature", target(value), context)
        await world.look()
        assert world.sent[start:] == [
            (zone, "set_hvac_mode", {"hvac_mode": "cool"}),
            (zone, "set_temperature", {"temperature": value}),
        ]
        assert world.callers[start:] == [(zone, context), (zone, context)]
        if zone == "up":
            assert world.states["climate.down"].state == "off"
        expected[zone] = value
        for name, temperature in expected.items():
            await check_report(name, "COOL", temperature)
        print(f"PASS Alexa set {world.house.zones[zone].name} to {value} °F from Off and reports Cool with one target")

    # The local weather station drops out. The room has cooled, but the user wants it warmer.
    del world.states["sensor.outdoor"]
    world.room("down", 72)
    await world.look(600)
    await request("down", "SetTargetTemperature", target(73))
    await world.look()
    assert world.control.current_outdoor is None and not world.control.forecast_available
    assert world.control.mode == "heat"
    await check_report("down", "HEAT", 73)
    await check_report("up", "HEAT", 68)
    print("PASS Alexa asks for one degree warmer in a falling room with no weather. Upstairs keeps 68 °F")

    await request("down", "SetThermostatMode", {"thermostatMode": {"value": "HEAT"}})
    await world.look()
    assert world.control.held("down") == "heat"
    reply = await request("down", "SetThermostatMode", {"thermostatMode": {"value": "AUTO"}})
    assert reply["thermostatMode"] == "AUTO"  # Alexa acknowledges the command before a fresh state report.
    await world.look()
    assert world.control.held("down") is None
    assert all(mode in ("heat", "cool", "off") for _, mode in world.modes())
    await check_report("down", "HEAT", 73)
    await check_report("up", "HEAT", 68)
    print("PASS Alexa Auto releases the Heat hold. Both reports still show Heat and the individual targets")

    # The warm bedroom needs cooling. A Heat hold keeps the house in heat until the same
    # speaker requests Auto, and the mode is then chosen again at the next decision.
    await request("down", "SetThermostatMode", {"thermostatMode": {"value": "HEAT"}})
    await world.look(31 * 60)
    assert world.control.held("down") == "heat" and world.control.mode == "heat"
    await request("down", "SetThermostatMode", {"thermostatMode": {"value": "AUTO"}})
    await world.look()
    assert world.control.held("down") is None and world.control.mode == "heat"
    world.room("down", 73)  # downstairs has reached the 73 it asked for
    world.room("up", 76)  # and upstairs is at its comfort limit
    await world.decision()
    assert world.control.mode == "cool"
    await check_report("up", "COOL", 68)
    await check_report("down", "COOL", 73)  # the 73 asked for downstairs stands in the new mode as well
    print("PASS Alexa Auto releases Heat. At the next decision the house goes to Cool for the bedroom, and each floor keeps its target")


if __name__ == "__main__":
    asyncio.run(main())
