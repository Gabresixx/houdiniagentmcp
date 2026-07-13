# Agent-native mode

The agent-native layer turns a command-oriented Houdini bridge into an
observe/act/verify loop.

## Awareness

`observe_houdini` returns one bounded packet containing session identity,
selection, current network, scene digest, changes since the previous
observation, errors, events, viewport state, project memory, and optionally a
screenshot. `poll_houdini_events` retrieves only incremental events, while
`wait_for_houdini_event` waits in the external MCP process so Houdini's UI
thread remains responsive.

## Project memory

`remember_project_context` writes structured JSON beside the current HIP as
`<scene>.fxmcp-memory.json`. Unsaved scenes use a private per-process file under
`~/.fxhoudinimcp/memory`. Writes are atomic. Entries support stable keys and
tags so conventions and decisions survive assistant restarts. When an
untitled scene is saved for the first time, its session memory migrates to the
new HIP sidecar instead of silently disappearing.

## Verified transactions

`execute_verified_transaction` accepts a JSON batch of existing MCP commands.
It saves a checkpoint, records baseline errors and scene state, executes the
batch, measures the delta, and optionally captures before/after viewport
evidence. Receipts include created, removed, and event-confirmed changed nodes,
so parameter-only edits remain observable. Preview always restores the
checkpoint. Commit automatically rolls back when a command fails or introduces
new node errors. Successful commits retain a checkpoint until explicitly
released.

Commands with external side effects are rejected by default because HIP
rollback cannot restore deleted caches, overwritten HDAs, or rendered files.

## Visual grounding

`inspect_viewport_pixel` casts a ray through a screenshot/viewport coordinate
and returns the nearest displayed SOP, primitive, point, world-space hit, and
semantic attributes. `capture_houdini_diagnostics` captures complementary
shaded, wireframe, hidden-line, matcap, and network-editor evidence while
restoring the user's display mode.

## Dynamic capability discovery

`discover_houdini_capabilities` searches node types and definitions from the
running Houdini. Newly installed plugins, SideFX Labs versions, and project
HDAs become discoverable without adding a fixed MCP wrapper first.

## Startup recovery

On first launch, Windows may pause hwebserver behind a firewall dialog. The
plugin keeps the command endpoint disabled, polls from Houdini's UI event loop,
and enables it only after the local authenticated health check succeeds. This
avoids a half-started server without exposing command execution to the network.
