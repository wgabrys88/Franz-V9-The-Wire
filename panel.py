import base64
import http.server
import json
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import graph_runtime as gr

# ---------------------------------------------------------------------------
# Config and globals
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class PanelConfig:
    host: str = "127.0.0.1"
    port: int = 1236
    vlm_url: str = "http://127.0.0.1:1235/v1/chat/completions"
    vlm_timeout: float = 360.0
    runs_dir: str = "runs"
    circuits_dir: str = "circuits"
    sse_keepalive: float = 70.0
    norm: int = 1000

CFG = PanelConfig()
HERE = Path(__file__).resolve().parent
WIN32_PATH = HERE / "win32.py"
HTML_PATH = HERE / "panel.html"
CSS_PATH = HERE / "panel.css"
JS_PATH = HERE / "panel.js"
TEMPLATES_DIR = HERE / "templates"
CIRCUITS_DIR = HERE / CFG.circuits_dir

STATIC_FILES: dict[str, tuple[Path, str]] = {
    "/panel.css": (CSS_PATH, "text/css; charset=utf-8"),
    "/panel.js": (JS_PATH, "application/javascript; charset=utf-8"),
}

_circuit = gr.Circuit()
_circuit_lock = threading.Lock()

_run_dir: Path = HERE
_log_path: Path = HERE / "log.jsonl"
_images_dir: Path = HERE / "images"
_log_lock = threading.Lock()
_run_id: str = ""

_sse_lock = threading.Lock()
_sse_events: list[threading.Event] = []

_startup_region: str = "NONE"
_startup_scale: float = 1.0

_run_active: bool = False
_run_lock = threading.Lock()

_annotate_results: dict[str, threading.Event] = {}
_annotate_data: dict[str, str] = {}


# ---------------------------------------------------------------------------
# Run directory and persistence
# ---------------------------------------------------------------------------

def _init_run_dir() -> None:
    global _run_dir, _log_path, _images_dir, _run_id
    ts = time.strftime("%Y%m%d_%H%M%S")
    _run_id = ts + "_" + uuid.uuid4().hex[:6]
    _run_dir = HERE / CFG.runs_dir / ts
    _run_dir.mkdir(parents=True, exist_ok=True)
    _images_dir = _run_dir / "images"
    _images_dir.mkdir(exist_ok=True)
    _log_path = _run_dir / "log.jsonl"


def _save_run_snapshot() -> str:
    """Persist authored circuit snapshot into the run directory. Returns filename."""
    with _circuit_lock:
        data = gr.circuit_to_dict(_circuit)
    fname = "circuit_snapshot.json"
    path = _run_dir / fname
    path.write_text(
        json.dumps(data, indent=2, separators=(",", ": ")) + "\n",
        encoding="utf-8",
    )
    return fname


def _save_png(name: str, png_bytes: bytes) -> str:
    path = _images_dir / f"{name}.png"
    path.write_bytes(png_bytes)
    return path.name


def _save_b64_as_png(name: str, b64_data: str) -> str:
    if not b64_data:
        return ""
    return _save_png(name, base64.b64decode(b64_data))


# ---------------------------------------------------------------------------
# Logging -- structured events per contract
# ---------------------------------------------------------------------------

def _log(event: str, *, chip_id: str = "", run_id: str = "",
         correlation_id: str = "", error: bool = False,
         image: str = "", **fields: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"ts": time.time(), "event": event}
    if run_id or _run_id:
        entry["run_id"] = run_id or _run_id
    if chip_id:
        entry["chip_id"] = chip_id
    if correlation_id:
        entry["correlation_id"] = correlation_id
    if error:
        entry["error"] = True
    if image:
        entry["image"] = image
    if fields:
        entry["fields"] = fields
    line = json.dumps(entry, separators=(",", ":"), default=str) + "\n"
    with _log_lock:
        with _log_path.open("a", encoding="utf-8") as f:
            f.write(line)
    _notify_sse()
    return entry


def _notify_sse() -> None:
    with _sse_lock:
        for ev in _sse_events:
            ev.set()


# ---------------------------------------------------------------------------
# Region selection (win32)
# ---------------------------------------------------------------------------

def _select_region() -> str:
    proc = subprocess.run(
        [sys.executable, str(WIN32_PATH), "select_region"], capture_output=True,
    )
    if proc.returncode != 0:
        return "NONE"
    return proc.stdout.decode().strip()


def _tandem_select() -> tuple[str, float]:
    print("Select capture region...")
    _log("select_region", label="select region prompt")
    region = _select_region()
    if region == "NONE":
        _log("select_region", label="no region selected")
        return "NONE", 1.0
    print(f"Region: {region}")
    _log("select_region", label=f"region {region}", region=region)
    print("Select horizontal scale reference...")
    _log("select_scale", label="select scale prompt")
    scale_region = _select_region()
    if scale_region == "NONE":
        _log("select_scale", label="no scale selected")
        return region, 1.0
    parts = scale_region.split(",")
    if len(parts) != 4:
        _log("select_scale", label="invalid scale region", error=True, raw=scale_region)
        return region, 1.0
    scale = abs(int(parts[2]) - int(parts[0])) / float(CFG.norm)
    print(f"Scale: {scale:.4f}")
    _log("select_scale", label=f"scale {scale:.4f}", scale=scale)
    return region, scale


# ---------------------------------------------------------------------------
# Endpoint handlers: capture, model, device, annotate
# ---------------------------------------------------------------------------

def _handle_capture(body: dict[str, Any], rid: str, chip_id: str) -> dict[str, Any]:
    region = body.get("region", "NONE")
    scale = body.get("capture_scale", 0.0)
    if scale <= 0:
        return {"error": "capture requires capture_scale"}
    cmd = [sys.executable, str(WIN32_PATH), "capture",
           "--region", region, "--scale", str(scale)]
    t0 = time.time()
    proc = subprocess.run(cmd, capture_output=True)
    dur = time.time() - t0
    if proc.returncode != 0:
        _log("device_result", chip_id=chip_id, correlation_id=rid,
             error=True, duration=round(dur, 2),
             returncode=proc.returncode,
             stderr=proc.stderr.decode(errors="replace"))
        return {"error": f"capture failed rc={proc.returncode}"}
    if not proc.stdout:
        _log("device_result", chip_id=chip_id, correlation_id=rid,
             error=True, label="capture empty")
        return {"error": "capture returned empty"}
    png_filename = _save_png(f"{rid}_capture", proc.stdout)
    image_b64 = base64.b64encode(proc.stdout).decode("ascii")
    _log("device_result", chip_id=chip_id, correlation_id=rid,
         image=png_filename, duration=round(dur, 2))
    return {"image_b64": image_b64}


def _handle_vlm(body: dict[str, Any], rid: str, chip_id: str) -> dict[str, Any]:
    vlm_request = body.get("vlm_request", {})
    _log("model_forward", chip_id=chip_id, correlation_id=rid,
         max_tokens=vlm_request.get("max_tokens", 0),
         temperature=vlm_request.get("temperature", 0.0))
    t0 = time.time()
    fwd_body = json.dumps(vlm_request, separators=(",", ":")).encode()
    fwd_req = urllib.request.Request(
        CFG.vlm_url, data=fwd_body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(fwd_req, timeout=CFG.vlm_timeout) as resp:
            resp_bytes = resp.read()
        dur = time.time() - t0
        resp_obj = json.loads(resp_bytes)
        choices = resp_obj.get("choices", [])
        finish_reason = choices[0].get("finish_reason", "unknown") if choices else "none"
        vlm_reply = choices[0].get("message", {}).get("content", "") if choices else ""
        tokens = resp_obj.get("usage", {}).get("completion_tokens", 0)
        _log("model_response", chip_id=chip_id, correlation_id=rid,
             finish_reason=finish_reason, duration=round(dur, 2),
             tokens=tokens, vlm_reply=vlm_reply)
        return resp_obj
    except urllib.error.HTTPError as exc:
        dur = time.time() - t0
        error_body = ""
        try:
            error_body = exc.read().decode(errors="replace")
        except Exception:
            pass
        _log("model_error", chip_id=chip_id, correlation_id=rid,
             error=True, duration=round(dur, 2),
             status=exc.code, error_body=error_body)
        return {"error": f"HTTP {exc.code}: {error_body}"}
    except Exception as exc:
        dur = time.time() - t0
        _log("model_error", chip_id=chip_id, correlation_id=rid,
             error=True, duration=round(dur, 2), error_text=str(exc))
        return {"error": str(exc)}


def _handle_device(body: dict[str, Any], rid: str, chip_id: str) -> dict[str, Any]:
    actions = body.get("actions", [])
    region = body.get("region", "NONE")
    results: list[dict[str, Any]] = []
    t0 = time.time()
    action_arg_map: dict[str, list[str]] = {
        "drag": ["drag", "--from_pos", "{x1},{y1}", "--to_pos", "{x2},{y2}", "--region", "{region}"],
        "click": ["click", "--pos", "{x},{y}", "--region", "{region}"],
        "double_click": ["double_click", "--pos", "{x},{y}", "--region", "{region}"],
        "right_click": ["right_click", "--pos", "{x},{y}", "--region", "{region}"],
        "type_text": ["type_text", "--text", "{text}"],
        "press_key": ["press_key", "--key", "{key}"],
        "hotkey": ["hotkey", "--keys", "{keys}"],
        "scroll_up": ["scroll_up", "--pos", "{x},{y}", "--region", "{region}", "--clicks", "{clicks}"],
        "scroll_down": ["scroll_down", "--pos", "{x},{y}", "--region", "{region}", "--clicks", "{clicks}"],
    }
    for act in actions:
        action_type = act.get("type", "")
        _log("device_dispatch", chip_id=chip_id, correlation_id=rid,
             action_type=action_type, action=act)
        if action_type == "noop":
            _log("device_result", chip_id=chip_id, correlation_id=rid,
                 action_type="noop", label="noop - no action taken")
            results.append({"type": "noop", "ok": True})
            continue
        if action_type == "cursor_pos":
            cmd = [sys.executable, str(WIN32_PATH), "cursor_pos", "--region", region]
            p = subprocess.run(cmd, capture_output=True)
            stdout_text = p.stdout.decode(errors="replace").strip() if p.stdout else ""
            results.append({"type": action_type, "ok": p.returncode == 0, "pos": stdout_text})
            continue
        template = action_arg_map.get(action_type)
        if not template:
            results.append({"type": action_type, "ok": False, "error": f"unknown: {action_type}"})
            continue
        cmd_args: list[str] = []
        merged = dict(act)
        merged["region"] = region
        for part in template:
            if "{" in part:
                try:
                    cmd_args.append(part.format(**merged))
                except KeyError as ke:
                    results.append({"type": action_type, "ok": False, "error": f"missing field: {ke}"})
                    cmd_args = []
                    break
            else:
                cmd_args.append(part)
        if not cmd_args:
            continue
        cmd = [sys.executable, str(WIN32_PATH)] + cmd_args
        p = subprocess.run(cmd, capture_output=True)
        if p.returncode != 0:
            _log("device_result", chip_id=chip_id, correlation_id=rid,
                 error=True, returncode=p.returncode,
                 stderr=p.stderr.decode(errors="replace"))
        results.append({"type": action_type, "ok": p.returncode == 0})
    dur = time.time() - t0
    ok_all = all(r.get("ok", False) for r in results)
    _log("device_result", chip_id=chip_id, correlation_id=rid,
         error=not ok_all, duration=round(dur, 2), action_count=len(results))
    return {"ok": ok_all, "results": results}


def _handle_annotate(body: dict[str, Any], rid: str, chip_id: str) -> dict[str, Any]:
    image_b64 = body.get("image_b64", "")
    overlays = body.get("overlays", [])
    if not image_b64:
        return {"error": "image_b64 required"}
    ev = threading.Event()
    _annotate_results[rid] = ev
    png_filename = _save_b64_as_png(f"{rid}_annotate_src", image_b64)
    _log("overlay_forward", chip_id=chip_id, correlation_id=rid,
         image=png_filename,
         annotate_id=rid, annotate_overlays=json.dumps(overlays))
    if not ev.wait(timeout=30.0):
        _annotate_results.pop(rid, None)
        _annotate_data.pop(rid, None)
        _log("overlay_result", chip_id=chip_id, correlation_id=rid,
             error=True, label="annotate timeout")
        return {"error": "annotate timeout"}
    result_b64 = _annotate_data.pop(rid, "")
    _annotate_results.pop(rid, None)
    if result_b64:
        out_filename = _save_b64_as_png(f"{rid}_annotated", result_b64)
        _log("overlay_result", chip_id=chip_id, correlation_id=rid,
             image=out_filename)
        return {"image_b64": result_b64}
    return {"error": "annotate returned empty"}


# ---------------------------------------------------------------------------
# Circuit execution engine
# ---------------------------------------------------------------------------

def _build_vlm_request(chip: gr.Chip, port_data: dict[str, Any]) -> dict[str, Any]:
    sys_prompt = chip.config.get("system_prompt", "")
    user_text = chip.config.get("user_message", "")
    for pid, val in port_data.items():
        p = chip.ports.get(pid)
        if not p or p.direction != "in":
            continue
        if p.port_type == "text" and isinstance(val, str):
            labeled = f"[{p.label}]\n{val}" if p.label else val
            user_text = labeled if not user_text else user_text + "\n" + labeled
    messages: list[dict[str, Any]] = []
    if sys_prompt:
        messages.append({"role": "system", "content": sys_prompt})
    image_b64 = ""
    for pid, val in port_data.items():
        p = chip.ports.get(pid)
        if p and p.direction == "in" and p.port_type == "image" and isinstance(val, str):
            image_b64 = val
            break
    if image_b64:
        content: list[dict[str, Any]] = []
        if user_text:
            content.append({"type": "text", "text": user_text})
        content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}})
        messages.append({"role": "user", "content": content})
    elif user_text:
        messages.append({"role": "user", "content": user_text})
    return {
        "model": chip.config.get("model", ""),
        "messages": messages,
        "max_tokens": chip.config.get("max_tokens", 4096),
        "temperature": chip.config.get("temperature", 0.7),
    }


def _cfg_json(chip: gr.Chip, key: str, default: Any) -> Any:
    val = chip.config.get(key, default)
    if isinstance(val, str):
        try:
            return json.loads(val)
        except (json.JSONDecodeError, ValueError):
            return default
    return val


def _execute_chip(chip: gr.Chip, port_data: dict[str, Any]) -> dict[str, Any]:
    cid = chip.id
    ctype = chip.chip_type
    rid = str(uuid.uuid4())
    outputs: dict[str, Any] = {}

    _log("chip_started", chip_id=cid, correlation_id=rid,
         chip_type=ctype)

    try:
        if ctype == "model":
            vlm_req = _build_vlm_request(chip, port_data)
            _log("chip_input", chip_id=cid, correlation_id=rid,
                 port_count=len(port_data))
            resp = _handle_vlm({"vlm_request": vlm_req}, rid, cid)
            reply = ""
            if "choices" in resp:
                choices = resp.get("choices", [])
                reply = choices[0].get("message", {}).get("content", "") if choices else ""
            elif "error" in resp:
                reply = "ERROR: " + resp["error"]
            for pid, p in chip.ports.items():
                if p.direction == "out" and p.port_type == "text":
                    outputs[pid] = reply

        elif ctype == "capture":
            _log("chip_input", chip_id=cid, correlation_id=rid)
            resp = _handle_capture({
                "region": chip.config.get("region") or _startup_region,
                "capture_scale": chip.config.get("capture_scale") or _startup_scale,
            }, rid, cid)
            image_b64 = resp.get("image_b64", "")
            for pid, p in chip.ports.items():
                if p.direction == "out" and p.port_type == "image":
                    outputs[pid] = image_b64

        elif ctype == "device_action":
            actions = _cfg_json(chip, "actions", [])
            if not actions:
                for pid, val in port_data.items():
                    pp = chip.ports.get(pid)
                    if pp and pp.direction == "in" and isinstance(val, str):
                        raw = val.strip()
                        if not raw or raw == "noop":
                            actions = []
                            break
                        m_click = re.search(r"click\s+(\d+)\s+(\d+)", raw, re.IGNORECASE)
                        m_type = re.search(r"type\s+(.+)", raw, re.IGNORECASE)
                        if m_click:
                            actions = [{"type": "click", "x": int(m_click.group(1)), "y": int(m_click.group(2))}]
                        elif m_type:
                            actions = [{"type": "type_text", "text": m_type.group(1).strip()}]
                        else:
                            if raw.startswith("```"):
                                raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
                            parsed = json.loads(raw)
                            actions = parsed if isinstance(parsed, list) else [parsed]
                        break
            _log("chip_input", chip_id=cid, correlation_id=rid,
                 action_count=len(actions))
            region = chip.config.get("region") or _startup_region
            resp = _handle_device({"actions": actions, "region": region}, rid, cid)
            for pid, p in chip.ports.items():
                if p.direction == "out":
                    outputs[pid] = json.dumps(resp)

        elif ctype == "annotate":
            image_b64 = ""
            overlays = _cfg_json(chip, "overlays", [])
            for pid, val in port_data.items():
                pp = chip.ports.get(pid)
                if not pp or pp.direction != "in":
                    continue
                if pp.port_type == "image" and isinstance(val, str):
                    image_b64 = val
                elif pp.port_type == "overlay" and isinstance(val, str):
                    try:
                        overlays = json.loads(val)
                    except (json.JSONDecodeError, TypeError):
                        pass
            if image_b64:
                _log("chip_input", chip_id=cid, correlation_id=rid)
                resp = _handle_annotate({"image_b64": image_b64, "overlays": overlays}, rid, cid)
                out_b64 = resp.get("image_b64", "")
                for pid, p in chip.ports.items():
                    if p.direction == "out" and p.port_type == "image":
                        outputs[pid] = out_b64

        elif ctype in ("parser", "transform"):
            texts = []
            for pid, val in port_data.items():
                pp = chip.ports.get(pid)
                if pp and pp.direction == "in" and pp.port_type == "text" and isinstance(val, str):
                    texts.append(val)
            text_in = "\n".join(texts)
            template = chip.config.get("template", "{input}")
            text_out = template.replace("{input}", text_in)
            regex = chip.config.get("regex", "")
            if regex:
                m = re.search(regex, text_out)
                text_out = m.group(1) if m and m.lastindex else (m.group(0) if m else "")
            _log("chip_input", chip_id=cid, correlation_id=rid,
                 input_len=len(text_in))
            for pid, p in chip.ports.items():
                if p.direction == "out":
                    outputs[pid] = text_out

        elif ctype == "aggregator":
            texts = {}
            for pid, val in port_data.items():
                pp = chip.ports.get(pid)
                if pp and pp.direction == "in" and isinstance(val, str):
                    texts[pid] = val
            strategy = chip.config.get("strategy", "first")
            if strategy == "priority":
                result = next(iter(texts.values()), "")
            elif strategy == "consensus":
                result = "\n---\n".join(texts.values())
            else:
                result = next(iter(texts.values()), "")
            _log("chip_input", chip_id=cid, correlation_id=rid,
                 input_count=len(texts), strategy=strategy)
            for pid, p in chip.ports.items():
                if p.direction == "out":
                    outputs[pid] = result

        elif ctype == "memory":
            fpath = _run_dir / chip.config.get("file", "memory.txt")
            mode = chip.config.get("mode", "read")
            if mode == "read":
                if not fpath.exists():
                    seed = HERE / chip.config.get("file", "memory.txt")
                    if seed.exists():
                        fpath.write_text(seed.read_text(encoding="utf-8"), encoding="utf-8")
                text = fpath.read_text(encoding="utf-8") if fpath.exists() else ""
                _log("chip_input", chip_id=cid, correlation_id=rid,
                     mode="read", length=len(text))
                for pid, p in chip.ports.items():
                    if p.direction == "out" and p.port_type == "text":
                        outputs[pid] = text
            else:
                texts = []
                for pid, val in port_data.items():
                    pp = chip.ports.get(pid)
                    if pp and pp.direction == "in" and isinstance(val, str):
                        texts.append(val)
                content = "\n".join(texts)
                fpath.write_text(content, encoding="utf-8")
                _log("chip_input", chip_id=cid, correlation_id=rid,
                     mode="write", length=len(content))

        elif ctype == "logger":
            for pid, val in port_data.items():
                _log("chip_input", chip_id=cid, correlation_id=rid,
                     port_id=pid, log_text=str(val))

    except Exception as exc:
        _log("chip_output", chip_id=cid, correlation_id=rid,
             error=True, error_text=str(exc))
        _log("chip_stopped", chip_id=cid, correlation_id=rid, error=True)
        return outputs

    preview = ""
    image_ref = ""
    for pid, val in outputs.items():
        pp = chip.ports.get(pid)
        if not pp or pp.direction != "out":
            continue
        if pp.port_type == "image" and isinstance(val, str) and val:
            image_ref = f"[image:{len(val)}bytes]"
        elif pp.port_type != "image" and isinstance(val, str) and not preview:
            preview = val
    _log("chip_output", chip_id=cid, correlation_id=rid,
         port_count=len(outputs), reply=preview or image_ref)
    _log("chip_stopped", chip_id=cid, correlation_id=rid)
    return outputs


def _run_circuit() -> dict[str, Any]:
    global _run_active
    with _circuit_lock:
        c = gr.Circuit(
            id=_circuit.id, name=_circuit.name,
            chips=dict(_circuit.chips), wires=dict(_circuit.wires),
            metadata=dict(_circuit.metadata),
        )
    # Persist snapshot
    snap_file = _save_run_snapshot()
    _log("run_snapshot_written", snapshot_file=snap_file)

    max_rounds = int(c.metadata.get("max_rounds", 1))
    post_action_delay = float(c.metadata.get("post_action_delay", 0))
    order = gr.topo_order(c)
    deps: dict[str, set[str]] = {cid: set() for cid in c.chips}
    for w in c.wires.values():
        if w.target_chip in deps and w.source_chip in c.chips:
            deps[w.target_chip].add(w.source_chip)
    depth: dict[str, int] = {}
    def _depth(cid: str) -> int:
        if cid in depth:
            return depth[cid]
        d = max((_depth(dep) for dep in deps.get(cid, ())), default=-1) + 1
        depth[cid] = d
        return d
    for cid in c.chips:
        _depth(cid)
    layers: dict[int, list[str]] = {}
    for cid in order:
        layers.setdefault(depth.get(cid, 0), []).append(cid)

    results: dict[str, dict[str, Any]] = {}
    for rnd in range(max_rounds):
        with _run_lock:
            if not _run_active:
                break
        port_data: dict[str, dict[str, Any]] = {cid: {} for cid in order}
        _log("route_dispatch",
             round=rnd + 1, max_rounds=max_rounds,
             chip_count=len(order), layer_count=len(layers))
        for d in sorted(layers):
            with _run_lock:
                if not _run_active:
                    break
            layer = layers[d]
            if len(layer) == 1:
                cid = layer[0]
                outputs = _execute_chip(c.chips[cid], port_data.get(cid, {}))
                results[cid] = outputs
                for w in gr.outgoing_wires(c, cid):
                    src_val = outputs.get(w.source_port)
                    if src_val is not None:
                        port_data.setdefault(w.target_chip, {})[w.target_port] = src_val
            else:
                layer_results: dict[str, dict[str, Any]] = {}
                lock = threading.Lock()
                def _run_one(cid: str) -> None:
                    out = _execute_chip(c.chips[cid], port_data.get(cid, {}))
                    with lock:
                        layer_results[cid] = out
                threads = [threading.Thread(target=_run_one, args=(cid,)) for cid in layer]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
                for cid, outputs in layer_results.items():
                    results[cid] = outputs
                    for w in gr.outgoing_wires(c, cid):
                        src_val = outputs.get(w.source_port)
                        if src_val is not None:
                            port_data.setdefault(w.target_chip, {})[w.target_port] = src_val
        _log("route_result",
             round=rnd + 1, max_rounds=max_rounds,
             completed=list(results.keys()))
        if rnd < max_rounds - 1 and post_action_delay > 0:
            time.sleep(post_action_delay)
    stopped_early = False
    with _run_lock:
        if _run_active:
            _run_active = False
        else:
            stopped_early = True
    if stopped_early:
        _log("run_stopped", round=rnd + 1, max_rounds=max_rounds,
             reason="user_stop")
    return {"ok": True, "executed": list(results.keys())}


# ---------------------------------------------------------------------------
# Circuit mutation ops -- authoritative validation
# ---------------------------------------------------------------------------

def _apply_circuit_op(body: dict[str, Any]) -> dict[str, Any]:
    op = body.get("op", "")
    with _circuit_lock:
        match op:
            case "chip_create":
                chip_id = body.get("chip_id", str(uuid.uuid4()))
                chip = gr.Chip(
                    id=chip_id,
                    chip_type=body.get("chip_type", "model"),
                    label=body.get("label", chip_id),
                    x=body.get("x", 0), y=body.get("y", 0),
                    config=body.get("config", {}),
                    state=body.get("state", {}),
                )
                for pd in body.get("ports", []):
                    pid = pd.get("id", str(uuid.uuid4()))
                    chip.ports[pid] = gr.Port(
                        id=pid, chip_id=chip_id,
                        direction=pd.get("direction", "in"),
                        port_type=pd.get("port_type", "text"),
                        label=pd.get("label", ""),
                    )
                _circuit.chips[chip_id] = chip
                _log("chip_created", chip_id=chip_id,
                     chip_type=chip.chip_type, label=chip.label)
                return {"ok": True, "chip_id": chip_id}

            case "chip_update":
                chip_id = body.get("chip_id", "")
                chip = _circuit.chips.get(chip_id)
                if not chip:
                    return {"error": f"chip {chip_id} not found"}
                if "label" in body:
                    chip.label = body["label"]
                if "chip_type" in body:
                    chip.chip_type = body["chip_type"]
                if "config" in body:
                    chip.config.update(body["config"])
                if "state" in body:
                    chip.state.update(body["state"])
                _log("chip_updated", chip_id=chip_id)
                return {"ok": True}

            case "chip_move":
                chip_id = body.get("chip_id", "")
                chip = _circuit.chips.get(chip_id)
                if not chip:
                    return {"error": f"chip {chip_id} not found"}
                chip.x = body.get("x", chip.x)
                chip.y = body.get("y", chip.y)
                _log("chip_moved", chip_id=chip_id, x=chip.x, y=chip.y)
                return {"ok": True}

            case "chip_delete":
                chip_id = body.get("chip_id", "")
                if chip_id not in _circuit.chips:
                    return {"error": f"chip {chip_id} not found"}
                del _circuit.chips[chip_id]
                dead = [wid for wid, w in _circuit.wires.items()
                        if w.source_chip == chip_id or w.target_chip == chip_id]
                for wid in dead:
                    del _circuit.wires[wid]
                _log("chip_deleted", chip_id=chip_id)
                return {"ok": True}

            case "port_add":
                chip_id = body.get("chip_id", "")
                chip = _circuit.chips.get(chip_id)
                if not chip:
                    return {"error": f"chip {chip_id} not found"}
                pid = body.get("port_id", str(uuid.uuid4()))
                chip.ports[pid] = gr.Port(
                    id=pid, chip_id=chip_id,
                    direction=body.get("direction", "in"),
                    port_type=body.get("port_type", "text"),
                    label=body.get("label", ""),
                )
                _log("port_added", chip_id=chip_id, port_id=pid,
                     direction=body.get("direction", "in"),
                     port_type=body.get("port_type", "text"))
                return {"ok": True, "port_id": pid}

            case "port_update":
                chip_id = body.get("chip_id", "")
                port_id = body.get("port_id", "")
                chip = _circuit.chips.get(chip_id)
                if not chip or port_id not in chip.ports:
                    return {"error": "port not found"}
                p = chip.ports[port_id]
                if "port_type" in body:
                    old_type = p.port_type
                    p.port_type = body["port_type"]
                    # Remove wires that no longer match
                    dead = [wid for wid, w in _circuit.wires.items()
                            if (w.source_port == port_id or w.target_port == port_id)
                            and w.wire_type != p.port_type]
                    for wid in dead:
                        del _circuit.wires[wid]
                if "label" in body:
                    p.label = body["label"]
                if "direction" in body:
                    p.direction = body["direction"]
                _log("port_updated", chip_id=chip_id, port_id=port_id,
                     port_type=p.port_type, direction=p.direction)
                return {"ok": True}

            case "port_remove":
                chip_id = body.get("chip_id", "")
                port_id = body.get("port_id", "")
                chip = _circuit.chips.get(chip_id)
                if not chip or port_id not in chip.ports:
                    return {"error": "port not found"}
                del chip.ports[port_id]
                dead = [wid for wid, w in _circuit.wires.items()
                        if w.source_port == port_id or w.target_port == port_id]
                for wid in dead:
                    del _circuit.wires[wid]
                _log("port_removed", chip_id=chip_id, port_id=port_id)
                return {"ok": True}

            case "wire_create":
                src_chip = body.get("source_chip", "")
                src_port = body.get("source_port", "")
                tgt_chip = body.get("target_chip", "")
                tgt_port = body.get("target_port", "")
                wtype = body.get("wire_type", "text")
                err = gr.validate_wire(
                    _circuit.chips, src_chip, src_port, tgt_chip, tgt_port, wtype)
                if err:
                    return {"error": err}
                wire_id = body.get("wire_id", str(uuid.uuid4()))
                w = gr.Wire(
                    id=wire_id, source_chip=src_chip, source_port=src_port,
                    target_chip=tgt_chip, target_port=tgt_port, wire_type=wtype,
                )
                _circuit.wires[wire_id] = w
                _log("wire_created", wire_id=wire_id,
                     source_chip=src_chip, source_port=src_port,
                     target_chip=tgt_chip, target_port=tgt_port,
                     wire_type=wtype)
                return {"ok": True, "wire_id": wire_id}

            case "wire_delete":
                wire_id = body.get("wire_id", "")
                if wire_id not in _circuit.wires:
                    return {"error": f"wire {wire_id} not found"}
                del _circuit.wires[wire_id]
                _log("wire_deleted", wire_id=wire_id)
                return {"ok": True}

            # --- Nested circuit ops ---
            case "child_chip_create":
                parent_id = body.get("parent_chip_id", "")
                parent = _circuit.chips.get(parent_id)
                if not parent:
                    return {"error": f"parent chip {parent_id} not found"}
                child_id = body.get("chip_id", str(uuid.uuid4()))
                child = gr.Chip(
                    id=child_id,
                    chip_type=body.get("chip_type", "model"),
                    label=body.get("label", child_id),
                    x=body.get("x", 0), y=body.get("y", 0),
                    config=body.get("config", {}),
                )
                for pd in body.get("ports", []):
                    pid = pd.get("id", str(uuid.uuid4()))
                    child.ports[pid] = gr.Port(
                        id=pid, chip_id=child_id,
                        direction=pd.get("direction", "in"),
                        port_type=pd.get("port_type", "text"),
                        label=pd.get("label", ""),
                    )
                parent.children[child_id] = child
                _log("chip_created", chip_id=child_id,
                     parent_chip_id=parent_id,
                     chip_type=child.chip_type, label=child.label)
                return {"ok": True, "chip_id": child_id}

            case "child_wire_create":
                parent_id = body.get("parent_chip_id", "")
                parent = _circuit.chips.get(parent_id)
                if not parent:
                    return {"error": f"parent chip {parent_id} not found"}
                src_chip = body.get("source_chip", "")
                src_port = body.get("source_port", "")
                tgt_chip = body.get("target_chip", "")
                tgt_port = body.get("target_port", "")
                wtype = body.get("wire_type", "text")
                err = gr.validate_wire(
                    parent.children, src_chip, src_port, tgt_chip, tgt_port, wtype)
                if err:
                    return {"error": err}
                wire_id = body.get("wire_id", str(uuid.uuid4()))
                w = gr.Wire(
                    id=wire_id, source_chip=src_chip, source_port=src_port,
                    target_chip=tgt_chip, target_port=tgt_port, wire_type=wtype,
                )
                parent.child_wires[wire_id] = w
                _log("wire_created", wire_id=wire_id,
                     parent_chip_id=parent_id,
                     source_chip=src_chip, source_port=src_port,
                     target_chip=tgt_chip, target_port=tgt_port,
                     wire_type=wtype)
                return {"ok": True, "wire_id": wire_id}

            case "export_port":
                parent_id = body.get("parent_chip_id", "")
                parent = _circuit.chips.get(parent_id)
                if not parent:
                    return {"error": f"parent chip {parent_id} not found"}
                parent_port = body.get("parent_port_id", "")
                child_chip = body.get("child_chip_id", "")
                child_port = body.get("child_port_id", "")
                if parent_port not in parent.ports:
                    return {"error": f"parent port {parent_port} not found"}
                if child_chip not in parent.children:
                    return {"error": f"child chip {child_chip} not found"}
                if child_port not in parent.children[child_chip].ports:
                    return {"error": f"child port {child_port} not found"}
                parent.exported_ports[parent_port] = {
                    "child_chip": child_chip, "child_port": child_port,
                }
                _log("port_updated", chip_id=parent_id,
                     port_id=parent_port,
                     exported_to_chip=child_chip,
                     exported_to_port=child_port)
                return {"ok": True}

            case _:
                return {"error": f"unknown op: {op}"}


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------

class PanelHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_: Any) -> None:
        pass

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")

    def _json(self, code: int, data: dict[str, Any]) -> None:
        raw = json.dumps(data, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self._cors()
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self) -> dict[str, Any] | None:
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        try:
            return json.loads(raw) if raw else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._json(400, {"error": "bad json"})
            return None

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        match path:
            case "/":
                raw = HTML_PATH.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self._cors()
                self.end_headers()
                self.wfile.write(raw)

            case _ if path in STATIC_FILES:
                sf_path, sf_mime = STATIC_FILES[path]
                if not sf_path.exists():
                    self._json(404, {"error": "not found"})
                    return
                raw = sf_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", sf_mime)
                self.send_header("Content-Length", str(len(raw)))
                self._cors()
                self.end_headers()
                self.wfile.write(raw)

            case "/ready":
                self._json(200, {
                    "ok": True,
                    "region": _startup_region,
                    "scale": _startup_scale,
                    "run_dir": str(_run_dir.relative_to(HERE)),
                    "run_id": _run_id,
                })

            case "/events":
                ev = threading.Event()
                with _sse_lock:
                    _sse_events.append(ev)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self._cors()
                self.end_headers()
                self.wfile.write(b"event: connected\ndata: {}\n\n")
                self.wfile.flush()
                _log("sse_connect")
                try:
                    while True:
                        if ev.wait(timeout=CFG.sse_keepalive):
                            ev.clear()
                            self.wfile.write(b"event: update\ndata: {}\n\n")
                            self.wfile.flush()
                        else:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                finally:
                    with _sse_lock:
                        try:
                            _sse_events.remove(ev)
                        except ValueError:
                            pass
                    _log("sse_disconnect")

            case "/logs":
                params = parse_qs(parsed.query)
                after_str = params.get("after", ["0"])[0]
                after_line = int(after_str)
                if not _log_path.exists():
                    self._json(200, {"after": after_line, "lines": [],
                                     "run_dir": str(_run_dir.relative_to(HERE))})
                    return
                lines: list[dict[str, Any]] = []
                with _log_path.open("r", encoding="utf-8") as f:
                    for i, raw_line in enumerate(f):
                        if i < after_line:
                            continue
                        raw_line = raw_line.strip()
                        if raw_line:
                            try:
                                lines.append(json.loads(raw_line))
                            except (json.JSONDecodeError, UnicodeDecodeError):
                                pass
                self._json(200, {"after": after_line, "lines": lines,
                                 "total": after_line + len(lines)})

            case _ if path.startswith("/images/"):
                filename = path[len("/images/"):]
                img_path = _images_dir / filename
                if not img_path.exists() or not img_path.name.endswith(".png"):
                    self._json(404, {"error": "image not found"})
                    return
                raw = img_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(raw)))
                self._cors()
                self.end_headers()
                self.wfile.write(raw)

            case "/circuit":
                with _circuit_lock:
                    data = gr.circuit_to_dict(_circuit)
                self._json(200, data)

            case "/circuits":
                CIRCUITS_DIR.mkdir(parents=True, exist_ok=True)
                files = []
                for p in sorted(CIRCUITS_DIR.glob("*.circuit.json")):
                    try:
                        d = json.loads(p.read_text(encoding="utf-8"))
                        files.append({"file": p.name, "name": d.get("name", p.stem)})
                    except Exception:
                        pass
                self._json(200, {"circuits": files})

            case "/templates":
                self._json(200, {"templates": gr.list_templates(TEMPLATES_DIR)})

            case "/chip_types":
                types_info: dict[str, Any] = {}
                for ct in gr.chip_types():
                    types_info[ct] = {
                        "config_schema": gr.chip_config_schema(ct),
                        "default_ports": gr.chip_default_ports(ct),
                    }
                self._json(200, {
                    "chip_types": gr.chip_types(),
                    "port_types": gr.port_types(),
                    "chip_registry": types_info,
                })

            case _:
                self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        global _circuit, _run_active
        path = self.path.split("?")[0]

        match path:
            case "/circuit/op":
                req = self._read_body()
                if req is None:
                    return
                result = _apply_circuit_op(req)
                code = 200 if "error" not in result else 400
                self._json(code, result)

            case "/circuit/save":
                req = self._read_body()
                if req is None:
                    return
                name = req.get("name", "")
                if not name:
                    self._json(400, {"error": "name required"})
                    return
                safe = "".join(c for c in name if c.isalnum() or c in "-_ ")[:64]
                CIRCUITS_DIR.mkdir(parents=True, exist_ok=True)
                path_out = CIRCUITS_DIR / f"{safe}.circuit.json"
                with _circuit_lock:
                    _circuit.name = name
                    _circuit.id = _circuit.id or str(uuid.uuid4())
                    gr.save_circuit(_circuit, path_out)
                _log("circuit_saved", circuit_id=_circuit.id,
                     name=name, file=str(path_out.relative_to(HERE)))
                self._json(200, {"ok": True, "file": path_out.name})

            case "/circuit/load":
                req = self._read_body()
                if req is None:
                    return
                filename = req.get("file", "")
                source = req.get("source", "circuits")
                base = TEMPLATES_DIR if source == "templates" else CIRCUITS_DIR
                fpath = base / filename
                if not fpath.exists():
                    self._json(404, {"error": f"{filename} not found"})
                    return
                try:
                    loaded = gr.load_circuit(fpath)
                except Exception as exc:
                    self._json(400, {"error": str(exc)})
                    return
                with _circuit_lock:
                    _circuit = loaded
                _log("circuit_loaded", circuit_id=loaded.id,
                     name=loaded.name, file=filename)
                self._json(200, gr.circuit_to_dict(loaded))

            case "/circuit/import":
                req = self._read_body()
                if req is None:
                    return
                try:
                    loaded = gr.circuit_from_dict(req)
                except Exception as exc:
                    self._json(400, {"error": str(exc)})
                    return
                with _circuit_lock:
                    _circuit = loaded
                _log("circuit_loaded", circuit_id=loaded.id,
                     name=loaded.name)
                self._json(200, {"ok": True})

            case "/circuit/run":
                with _run_lock:
                    if _run_active:
                        self._json(409, {"error": "already running"})
                        return
                    _run_active = True
                def _bg_run() -> None:
                    _run_circuit()
                threading.Thread(target=_bg_run, daemon=True).start()
                self._json(200, {"ok": True, "status": "started"})

            case "/circuit/stop":
                with _run_lock:
                    _run_active = False
                self._json(200, {"ok": True, "status": "stopped"})

            case "/circuit/annotate_result":
                req = self._read_body()
                if req is None:
                    return
                aid = req.get("annotate_id", "")
                result_b64 = req.get("image_b64", "")
                ev = _annotate_results.get(aid)
                if ev:
                    _annotate_data[aid] = result_b64
                    ev.set()
                    self._json(200, {"ok": True})
                else:
                    self._json(404, {"error": "no pending annotate request"})

            case _:
                self._json(404, {"error": "not found"})


# ---------------------------------------------------------------------------
# Server startup
# ---------------------------------------------------------------------------

def start_server(host: str = CFG.host, port: int = CFG.port) -> http.server.ThreadingHTTPServer:
    server = http.server.ThreadingHTTPServer((host, port), PanelHandler)
    _log("server_start", label=f"{host}:{port}")
    return server


if __name__ == "__main__":
    _init_run_dir()

    skip_region = "--no-region" in sys.argv
    if skip_region:
        _startup_region = "NONE"
        _startup_scale = 1.0
    else:
        _startup_region, _startup_scale = _tandem_select()
        if _startup_region == "NONE":
            print("No region selected, exiting.")
            raise SystemExit(1)

    circuit_arg = ""
    for arg in sys.argv[1:]:
        if arg.startswith("--"):
            continue
        if arg.endswith(".circuit.json"):
            circuit_arg = arg
            break

    if circuit_arg:
        cpath = HERE / circuit_arg
        if not cpath.exists():
            print(f"ERROR: {circuit_arg} not found")
            raise SystemExit(1)
        _circuit = gr.load_circuit(cpath)
        print(f"Loaded circuit: {_circuit.name} ({len(_circuit.chips)} chips, {len(_circuit.wires)} wires)")

    _log("startup", region=_startup_region, scale=_startup_scale)
    print(f"Region: {_startup_region}  Scale: {_startup_scale:.4f}")
    print(f"Run dir: {_run_dir}")

    srv = start_server()
    print(f"Panel on http://{CFG.host}:{CFG.port}")
    print("Press Ctrl+C to stop.")
    webbrowser.open(f"http://{CFG.host}:{CFG.port}")

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
