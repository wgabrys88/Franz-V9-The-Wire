# Plumber

A visual circuit editor for wiring AI pipelines. Drag chips onto a canvas, connect typed ports with wires, press RUN, and watch data flow through the graph. A local VLM provides intelligence for model chips. Everything else is deterministic.

No frameworks. No dependencies. Python 3.13 stdlib + vanilla JS + one HTML file.

## System Architecture

```mermaid
graph TB
    subgraph Browser["Browser (Chrome)"]
        UI[panel.html / panel.js / panel.css]
    end

    subgraph Server["Python Server (panel.py)"]
        HTTP[HTTP + SSE Engine]
        EXE[Circuit Executor]
        VAL[Wire Validator]
    end

    subgraph Runtime["Graph Runtime (graph_runtime.py)"]
        REG[Chip & Port Registry]
        TOPO[Topo Sort]
        CIRC[Circuit Model]
    end

    subgraph Device["Device Adapter (win32.py)"]
        CAP[Screen Capture]
        KBM[Mouse & Keyboard]
    end

    VLM[Local VLM - LM Studio / Ollama]
    FS[(Filesystem: circuits / runs / templates)]

    UI <-->|SSE + REST| HTTP
    HTTP --> EXE
    EXE --> VAL
    EXE --> Runtime
    EXE -->|model chips| VLM
    EXE -->|device chips| Device
    EXE -->|snapshots + logs| FS
    UI -->|save / load| FS
    TOPO --> CIRC
    REG --> CIRC
```

## Execution Flow

```mermaid
graph LR
    A[Load Circuit] --> B[Snapshot to Disk]
    B --> C[Topo Sort Chips into Layers]
    C --> D[Execute Layer]
    D --> E{More Layers?}
    E -->|yes| D
    E -->|no| F{More Rounds?}
    F -->|yes| D
    F -->|no| G[Done]

    style D fill:#2d5a2d,stroke:#4a4,color:#fff
    style G fill:#2d2d5a,stroke:#44a,color:#fff
```

## Screen Control Agent Loop

The most advanced template. A VLM agent sees the screen, decides actions, executes them, then a narrator evaluates the result and updates memory so the agent progresses through multi-step tasks.

```mermaid
graph LR
    MR[mem_read] --> AG[Agent VLM]
    C1[cap1 Screenshot] --> AG
    AG -->|action text| DEV[dev1 Execute]
    DEV -->|trigger| C2[cap2 Post-Screenshot]
    C2 --> NAR[Narrator VLM]
    MR --> NAR
    AG --> NAR
    NAR --> MW[mem_write]
    AG --> LOG[log1]
    DEV --> LOG

    style AG fill:#5a2d2d,stroke:#a44,color:#fff
    style NAR fill:#5a2d2d,stroke:#a44,color:#fff
    style DEV fill:#2d5a2d,stroke:#4a4,color:#fff
    style C1 fill:#2d2d5a,stroke:#44a,color:#fff
    style C2 fill:#2d2d5a,stroke:#44a,color:#fff
```

Each round:
1. Read memory + capture screen (parallel)
2. Agent sees screenshot + memory, outputs one action: `click X Y`, `type TEXT`, or `noop`
3. Device executes the action
4. Second screenshot captures the result
5. Narrator sees post-action screenshot + old memory + action taken, rewrites memory
6. Updated memory is saved for the next round

The narrator sees what changed AFTER the action, so memory actually advances. Without this, the agent loops on step 1 forever.

## What It Can Be Used For

**AI Pipeline Prototyping** -- Wire together model calls, parsers, and aggregators to test prompt chains visually without writing code.

**Screen Automation** -- Point a VLM at your screen and let it click, type, and navigate through applications. The memory loop tracks progress across steps.

**Multi-Agent Voting** -- Run the same prompt through multiple model chips in parallel, then aggregate results with a voting chip.

**Visual QA and Annotation** -- Capture screenshots, send them through a VLM for analysis, overlay annotations back onto the image.

**Agentic Workflows** -- Chain model chips with device chips to build agents that observe, decide, act, and remember.

## Self-Wiring and Adaptive Circuits

The system is architecturally capable of self-modification. A VLM model chip receives visual input. The circuit editor is visual. A model chip that can see the Plumber UI can, in principle, wire new chips and connections by clicking on the canvas -- using the same screen-control loop that automates any other application.

This means:
- A circuit can contain an agent that modifies the circuit itself
- A narrator can evaluate whether the current wiring is effective and suggest rewiring
- Memory chips persist learned strategies across runs
- Nested circuits allow encapsulating reusable sub-strategies

The gap between "tool that builds AI pipelines" and "AI pipeline that builds itself" is a single template away. The runtime already supports it: topo sort handles dynamic topology, memory persists across rounds, and the device adapter can interact with any application including Plumber's own UI.

This is not speculative. The screen-control-loop template already demonstrates a VLM reading a screen, deciding actions, executing them, evaluating results, and updating its strategy through memory. Pointing that same loop at the Plumber canvas instead of MS Teams is a configuration change, not an architecture change.

## Chip Types

Registered in `graph_runtime.py`. New types added via `register_chip_type()`.

| Type | What It Does |
|------|-------------|
| model | Sends image + text to a local VLM, returns the reply |
| capture | Takes a screenshot of a screen region, outputs base64 PNG |
| device_action | Executes mouse/keyboard actions via win32.py |
| memory | Reads or writes persistent text files across rounds |
| annotate | Sends image + overlay instructions to the browser Canvas 2D |
| parser | Applies a text template with `{input}` substitution |
| transform | Alias for parser |
| aggregator | Collects multiple text inputs, picks one by strategy |
| logger | Logs every input value to the event stream |

## Port Types and Wire Colors

| Port Type | Wire Color | Used For |
|-----------|-----------|----------|
| text | cyan | Prompts, replies, actions, memory |
| image | violet | Screenshots, annotated images |
| overlay | orange | Annotation instructions |
| json | green | Structured data |
| action | -- | Device action payloads |
| coordinates | -- | Pixel positions |
| boolean | -- | Flags |
| config | -- | Configuration passthrough |

## Wire Validation

The server rejects any wire where:
- Source or target chip does not exist
- Source or target port does not exist
- Source port is not an output or target port is not an input
- wire_type does not match both connected port types

Validation failures surface as toast messages in the UI.

## Nested Circuits

A chip can contain child chips and child wires, forming a subcircuit. Parent ports map to child ports through exported-port metadata. The UI supports entering a chip to edit its internal circuit. Nested topology saves, loads, and replays like top-level topology.

## Replay

Each run persists:
- `circuit_snapshot.json` -- the circuit at run start
- `log.jsonl` -- structured events with correlation IDs
- `images/` -- captured and annotated images

Offline replay loads the snapshot to restore topology, then replays events. No live server required.

## Event Contract

| Event | When |
|-------|------|
| chip_started | Chip execution begins |
| chip_input | Input data delivered |
| chip_output | Chip produces output |
| chip_stopped | Chip execution ends |
| model_forward | VLM request sent |
| model_response | VLM reply received |
| model_error | VLM call failed |
| device_dispatch | Device action sent |
| device_result | Device action completed |
| overlay_forward | Annotate request sent |
| overlay_result | Annotate result received |
| route_dispatch | Round begins |
| route_result | Round ends |
| run_snapshot_written | Snapshot persisted |

## Templates

| Template | Pattern | Chips |
|----------|---------|-------|
| linear-pipeline | A -> B -> C | 3 |
| loop-pipeline | Looping chain | 4 |
| parallel-vote | Fan-out + aggregate | 5 |
| cat-sketch-paint | Multi-stage image | 6 |
| chess-parallel-experts | Parallel analysis | 8 |
| screen-control-loop | Agent + narrator + memory | 8 |
| screen-control-agent | Full agent with annotations | 10 |

## Running

```bash
python3 panel.py --no-region                    # skip region selection
python3 panel.py                                # interactive region + scale
python3 panel.py templates/screen-control-loop.circuit.json  # load a template
```

Open http://127.0.0.1:1236 in Chrome.

Requirements: Python 3.13+, Windows 11 (for win32.py device actions), a local VLM serving an OpenAI-compatible API (e.g. LM Studio with Qwen 3.5 4B).

## Circuit JSON Format

```json
{
  "id": "my-circuit",
  "name": "My Circuit",
  "chips": {
    "agent": {
      "id": "agent", "chip_type": "model", "label": "Agent",
      "x": 100, "y": 50,
      "config": {"system_prompt": "You are helpful.", "temperature": 0.3},
      "ports": {
        "out": {"id": "out", "chip_id": "agent", "direction": "out", "port_type": "text"}
      },
      "state": {}
    }
  },
  "wires": {
    "w1": {
      "id": "w1", "source_chip": "agent", "source_port": "out",
      "target_chip": "log", "target_port": "in", "wire_type": "text"
    }
  },
  "metadata": {
    "max_rounds": 1,
    "post_action_delay": 0
  }
}
```

## Design Principles

- Model calls provide intelligence. Everything else is deterministic.
- If replay needs it, it must be logged or persisted as a snapshot.
- New chip types come from the registry, not by cloning files.
- Typed ports and wires are enforced by the server, not only by color.
- No data truncation anywhere in the pipeline.
- ASCII only in all repository files.

## License

MIT
