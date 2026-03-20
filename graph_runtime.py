import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Registry -- single source of truth for chip types, port types, config schemas
# ---------------------------------------------------------------------------

_chip_registry: dict[str, dict[str, Any]] = {}
_port_types: list[str] = []


def register_chip_type(
    name: str,
    *,
    default_ports: list[dict[str, str]] | None = None,
    config_schema: list[dict[str, Any]] | None = None,
) -> None:
    _chip_registry[name] = {
        "default_ports": default_ports or [],
        "config_schema": config_schema or [],
    }


def register_port_type(name: str) -> None:
    if name not in _port_types:
        _port_types.append(name)


def chip_types() -> list[str]:
    return list(_chip_registry.keys())


def port_types() -> list[str]:
    return list(_port_types)


def chip_config_schema(chip_type: str) -> list[dict[str, Any]]:
    entry = _chip_registry.get(chip_type)
    return list(entry["config_schema"]) if entry else []


def chip_default_ports(chip_type: str) -> list[dict[str, str]]:
    entry = _chip_registry.get(chip_type)
    return list(entry["default_ports"]) if entry else []


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class Port:
    id: str
    chip_id: str
    direction: str          # "in" | "out"
    port_type: str = "text"
    label: str = ""


@dataclass(slots=True)
class Wire:
    id: str
    source_chip: str
    source_port: str
    target_chip: str
    target_port: str
    wire_type: str = "text"


@dataclass(slots=True)
class Chip:
    id: str
    chip_type: str = "model"
    label: str = ""
    x: float = 0.0
    y: float = 0.0
    config: dict[str, Any] = field(default_factory=dict)
    ports: dict[str, Port] = field(default_factory=dict)
    state: dict[str, Any] = field(default_factory=dict)
    # Nested circuit support
    children: dict[str, "Chip"] = field(default_factory=dict)
    child_wires: dict[str, Wire] = field(default_factory=dict)
    exported_ports: dict[str, dict[str, str]] = field(default_factory=dict)
    # exported_ports maps parent port id -> {"child_chip": ..., "child_port": ...}


@dataclass(slots=True)
class Circuit:
    id: str = ""
    name: str = ""
    chips: dict[str, Chip] = field(default_factory=dict)
    wires: dict[str, Wire] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def validate_wire(
    chips: dict[str, Chip],
    source_chip: str,
    source_port: str,
    target_chip: str,
    target_port: str,
    wire_type: str,
) -> str | None:
    """Return an error string, or None if valid."""
    sc = chips.get(source_chip)
    if not sc:
        return f"source chip '{source_chip}' not found"
    tc = chips.get(target_chip)
    if not tc:
        return f"target chip '{target_chip}' not found"
    sp = sc.ports.get(source_port)
    if not sp:
        return f"source port '{source_port}' not found on chip '{source_chip}'"
    tp = tc.ports.get(target_port)
    if not tp:
        return f"target port '{target_port}' not found on chip '{target_chip}'"
    if sp.direction != "out":
        return f"source port '{source_port}' is not an output"
    if tp.direction != "in":
        return f"target port '{target_port}' is not an input"
    if wire_type != sp.port_type:
        return f"wire_type '{wire_type}' does not match source port type '{sp.port_type}'"
    if wire_type != tp.port_type:
        return f"wire_type '{wire_type}' does not match target port type '{tp.port_type}'"
    return None


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------

def _chip_to_dict(chip: Chip) -> dict[str, Any]:
    ports = {}
    for pid, p in chip.ports.items():
        ports[pid] = {
            "id": p.id, "chip_id": p.chip_id,
            "direction": p.direction, "port_type": p.port_type,
            "label": p.label,
        }
    d: dict[str, Any] = {
        "id": chip.id, "chip_type": chip.chip_type,
        "label": chip.label, "x": chip.x, "y": chip.y,
        "config": chip.config, "ports": ports, "state": chip.state,
    }
    if chip.children:
        d["children"] = {cid: _chip_to_dict(c) for cid, c in chip.children.items()}
    if chip.child_wires:
        d["child_wires"] = {
            wid: {
                "id": w.id, "source_chip": w.source_chip,
                "source_port": w.source_port, "target_chip": w.target_chip,
                "target_port": w.target_port, "wire_type": w.wire_type,
            }
            for wid, w in chip.child_wires.items()
        }
    if chip.exported_ports:
        d["exported_ports"] = chip.exported_ports
    return d


def circuit_to_dict(c: Circuit) -> dict[str, Any]:
    chips = {cid: _chip_to_dict(chip) for cid, chip in c.chips.items()}
    wires = {}
    for wid, w in c.wires.items():
        wires[wid] = {
            "id": w.id, "source_chip": w.source_chip,
            "source_port": w.source_port, "target_chip": w.target_chip,
            "target_port": w.target_port, "wire_type": w.wire_type,
        }
    return {
        "id": c.id, "name": c.name,
        "chips": chips, "wires": wires, "metadata": c.metadata,
    }


def _chip_from_dict(cd: dict[str, Any]) -> Chip:
    chip = Chip(
        id=cd["id"], chip_type=cd.get("chip_type", "model"),
        label=cd.get("label", ""), x=cd.get("x", 0), y=cd.get("y", 0),
        config=cd.get("config", {}), state=cd.get("state", {}),
    )
    for pid, pd in cd.get("ports", {}).items():
        chip.ports[pid] = Port(
            id=pd["id"], chip_id=pd["chip_id"],
            direction=pd["direction"],
            port_type=pd.get("port_type", "text"),
            label=pd.get("label", ""),
        )
    for cid, ccd in cd.get("children", {}).items():
        chip.children[cid] = _chip_from_dict(ccd)
    for wid, wd in cd.get("child_wires", {}).items():
        chip.child_wires[wid] = Wire(
            id=wd["id"], source_chip=wd["source_chip"],
            source_port=wd["source_port"], target_chip=wd["target_chip"],
            target_port=wd["target_port"], wire_type=wd.get("wire_type", "text"),
        )
    chip.exported_ports = cd.get("exported_ports", {})
    return chip


def circuit_from_dict(d: dict[str, Any]) -> Circuit:
    c = Circuit(id=d.get("id", ""), name=d.get("name", ""))
    c.metadata = d.get("metadata", {})
    for cid, cd in d.get("chips", {}).items():
        c.chips[cid] = _chip_from_dict(cd)
    for wid, wd in d.get("wires", {}).items():
        c.wires[wid] = Wire(
            id=wd["id"], source_chip=wd["source_chip"],
            source_port=wd["source_port"], target_chip=wd["target_chip"],
            target_port=wd["target_port"], wire_type=wd.get("wire_type", "text"),
        )
    return c


def save_circuit(c: Circuit, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = circuit_to_dict(c)
    path.write_text(
        json.dumps(data, indent=2, separators=(",", ": ")) + "\n",
        encoding="utf-8",
    )


def load_circuit(path: Path) -> Circuit:
    data = json.loads(path.read_text(encoding="utf-8"))
    return circuit_from_dict(data)


# ---------------------------------------------------------------------------
# Graph helpers
# ---------------------------------------------------------------------------

def topo_order(c: Circuit) -> list[str]:
    """Return chip ids in topological order (sources first)."""
    deps: dict[str, set[str]] = {cid: set() for cid in c.chips}
    for w in c.wires.values():
        if w.target_chip in deps and w.source_chip in c.chips:
            deps[w.target_chip].add(w.source_chip)
    order: list[str] = []
    visited: set[str] = set()

    def visit(cid: str) -> None:
        if cid in visited:
            return
        visited.add(cid)
        for dep in deps.get(cid, ()):
            visit(dep)
        order.append(cid)

    for cid in c.chips:
        visit(cid)
    return order


def incoming_wires(c: Circuit, chip_id: str) -> list[Wire]:
    return [w for w in c.wires.values() if w.target_chip == chip_id]


def outgoing_wires(c: Circuit, chip_id: str) -> list[Wire]:
    return [w for w in c.wires.values() if w.source_chip == chip_id]


def list_templates(templates_dir: Path) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    if not templates_dir.is_dir():
        return result
    for p in sorted(templates_dir.glob("*.circuit.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            result.append({"file": p.name, "name": data.get("name", p.stem)})
        except Exception:
            pass
    return result


# ---------------------------------------------------------------------------
# Default registrations
# ---------------------------------------------------------------------------

for _pt in ["text", "image", "overlay", "coordinates", "action", "boolean", "config", "json"]:
    register_port_type(_pt)

register_chip_type("model", config_schema=[
    {"key": "system_prompt", "label": "SYS", "type": "textarea", "default": ""},
    {"key": "user_message", "label": "USR", "type": "textarea", "default": ""},
    {"key": "model", "label": "Model", "type": "text", "default": ""},
    {"key": "temperature", "label": "Temp", "type": "number", "default": 0.7,
     "min": 0, "max": 2, "step": 0.1},
    {"key": "max_tokens", "label": "Max Tok", "type": "number", "default": 4096,
     "min": 1, "max": 32768, "step": 1},
])
register_chip_type("capture", config_schema=[
    {"key": "region", "label": "Region", "type": "text", "default": ""},
    {"key": "capture_scale", "label": "Scale", "type": "number", "default": 1,
     "min": 0.1, "max": 4, "step": 0.1},
])
register_chip_type("device_action", config_schema=[
    {"key": "actions", "label": "Actions (JSON)", "type": "textarea", "default": "[]"},
])
register_chip_type("parser", config_schema=[
    {"key": "template", "label": "Template", "type": "textarea", "default": "{input}"},
    {"key": "regex", "label": "Regex", "type": "text", "default": ""},
])
register_chip_type("transform", config_schema=[
    {"key": "template", "label": "Template", "type": "textarea", "default": "{input}"},
    {"key": "regex", "label": "Regex", "type": "text", "default": ""},
])
register_chip_type("annotate", config_schema=[
    {"key": "overlays", "label": "Overlays (JSON)", "type": "textarea", "default": "[]"},
])
register_chip_type("logger", config_schema=[])
register_chip_type("aggregator", config_schema=[
    {"key": "strategy", "label": "Strategy", "type": "text", "default": "first"},
])
register_chip_type("memory", config_schema=[
    {"key": "file", "label": "File", "type": "text", "default": "memory.txt"},
    {"key": "mode", "label": "Mode", "type": "text", "default": "read"},
])
