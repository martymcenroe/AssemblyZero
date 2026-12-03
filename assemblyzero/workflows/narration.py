"""Graph-position narration: NODE and NEXT lines at every transition (#2158).

The graph itself reports where the run is -- each node is wrapped at
graph-build time, so the position is authoritative rather than inferred
from log grepping. Lines land on the workflow's stdout, which the roll
redirects to the per-roll log and the follower streams to the operator's
console (standard 0026).

Every failure here is loud (ADR 0236, #3585). A node with no atlas entry
fails the graph build. A narration line that cannot be built or printed, and a
call-recording context that cannot be set, alert the operator and raise before
the node runs. A convergence record that cannot be written raises out of the
store, which alerts itself. These used to degrade to silence, so a node's model
calls could be filed under the node before it and a run could lose its record
with nothing said.
"""

from __future__ import annotations

from assemblyzero.core import alert

#: Nodes that are a human checkpoint only while their gate is configured on,
#: mapped to the state key that says so. Closes #2188.
#:
#: The campaign runs every roll with these off, and a watching operator read
#: `NEXT human gate: verdict (the verdict gate is on, or a question needs a
#: human)` as "this roll might stop and wait for me". It never will: with the
#: gate off, `human_gate_verdict` auto-routes on the verdict and returns
#: without asking anything. Operator ruling, 2026-08-10: no human gates, ever.
#:
#: The edge is NOT hidden, because it is genuinely reachable -- a reviewer
#: marking a question HUMAN_REQUIRED routes here whatever the config says. What
#: was wrong is calling a pass-through a gate. Hiding a live edge would trade
#: this misreading for a worse one.
GATE_NODES: dict[str, str] = {
    "N2_human_gate_draft": "config_gates_draft",
    "N4_human_gate_verdict": "config_gates_verdict",
    "N4_human_gate": "human_gate_enabled",  # implementation_spec's own gate
}

#: What a config-dead gate actually does, said plainly.
GATE_OFF_NOTE = "GATE OFF -- passes straight through, never waits"


def _gate_is_off(node_id: str, state) -> bool:
    """True only when the state SAYS the gate is off.

    An absent key means unknown, and an unknown gate is left described as the
    atlas describes it -- announcing OFF on a run that might actually stop
    would be the same defect pointed the other way.
    """
    key = GATE_NODES.get(node_id)
    if key is None:
        return False
    try:
        if key not in state:
            return False
        return not state[key]
    except TypeError:  # a state that does not support `in`
        return False


def _line_for(node_id: str, atlas: dict, total: int, state=None) -> list[str]:
    # `narrated` refuses a node with no atlas entry at graph build, so a
    # missing one here is a KeyError, which `_announce` alerts on.
    entry = atlas[node_id]

    ordinal = entry.get("ordinal")
    position = f"[{ordinal}/{total}] " if ordinal else ""
    node_line = f"NODE {position}{entry['title']} -- {entry['goal']}"
    if state is not None and _gate_is_off(node_id, state):
        node_line += f" [{GATE_OFF_NOTE}]"
    lines = [node_line]

    successors = entry.get("successors") or {}
    parts = []
    for successor, condition in successors.items():
        name = atlas.get(successor, {}).get("title", successor)
        if state is not None and _gate_is_off(successor, state):
            # The atlas condition here reads "the verdict gate is on, or a
            # question needs a human" -- half of which cannot happen. Replace
            # it rather than append to it.
            parts.append(f"{name} ({GATE_OFF_NOTE})")
        else:
            parts.append(f"{name} ({condition})")
    if parts:
        lines.append(f"NEXT {' | '.join(parts)}")
    return lines


def narrated(node_id: str, fn, atlas: dict, total: int, stage: str = ""):
    """Wrap a graph node so entering it narrates and records its position.

    Two outputs from one wrap, deliberately. The printed lines are for a human
    watching the roll; the record is for the report (#2721), which must not have
    to parse those lines back out of a log afterwards. Wrapping here means a
    graph cannot grow a node that forgets to record, because this is already the
    one place every node announces itself.

    ``stage`` names the sub-workflow for the record. A caller that omits it
    still narrates, and the record is skipped rather than filed under a blank
    stage that would make two graphs' nodes indistinguishable.

    #2731 adds a third output from the same wrap: the call context every model
    call made inside this node is recorded against. Here for the same reason
    the position record is -- this is the one place every node announces
    itself, so a graph cannot grow a node whose calls are recorded with no
    stage, no node name and no round.

    Raises ``ValueError`` at wrap time, which is graph-build time, when
    ``node_id`` has no atlas entry (#3585): the graph has grown a node the
    atlas does not describe, and nothing should run until it does.
    """
    if node_id not in atlas:
        raise ValueError(
            f"graph node {node_id!r} has no atlas entry (stage {stage or '-'}); "
            f"add it to the graph's atlas (#2157) before the graph can be built"
        )

    def _wrapped(state, *args, **kwargs):
        _announce(node_id, atlas, total, state)
        if stage:
            _record_entry(node_id, atlas, total, stage, state)
            _set_call_context(node_id, stage, state)
        return fn(state, *args, **kwargs)

    _wrapped.__name__ = getattr(fn, "__name__", node_id)
    # #2813: carry enough identity for a node to name the module it came from.
    # Without these two lines every node callable in every compiled graph
    # reports `__module__ == "assemblyzero.workflows.narration"`, so nothing
    # can ask which FILE supplies a node -- and that is the only question that
    # catches a module which is imported but wired to nothing.
    # `validate_commit_message` lived in exactly that gap: re-exported by
    # `testing/nodes/__init__.py` and therefore "reachable", declared as a
    # node by no graph, dead for six months (#2787).
    #
    # Assigned narrowly rather than with `functools.wraps`, which would also
    # copy `__dict__` and `__qualname__`. This wrapper stands in front of
    # every node in the fleet; the smaller edit is the safer one.
    _wrapped.__module__ = getattr(fn, "__module__", _wrapped.__module__)
    _wrapped.__wrapped__ = fn
    return _wrapped


def _announce(node_id: str, atlas: dict, total: int, state) -> None:
    """Print the NODE and NEXT lines; alert and raise if they cannot be made.

    The lines are the operator's view of where the run is. A line that cannot
    be built (a broken atlas entry, a state that raises) or printed (a closed
    stdout) used to be dropped with a bare ``pass``; now the node does not run
    past it (#3585).
    """
    try:
        for line in _line_for(node_id, atlas, total, state):
            print(line, flush=True)
    except Exception as exc:
        alert.alert_operator(
            what=f"narrate graph node {node_id} on entry",
            where="assemblyzero/workflows/narration.py narrated",
            cause=f"{type(exc).__name__}: {exc}",
            consequence=f"node {node_id} does not run, and the run stops",
        )
        raise


def _record_entry(node_id: str, atlas: dict, total: int, stage: str, state) -> None:
    """Append this node's entry to the convergence record (#2721).

    A record that cannot be written raises out of the store, which alerts the
    operator with the path and the cause (#3585); this wrap lets it propagate,
    so the node does not run without its record.

    #4268: reads ``repo_root`` (or ``target_repo``, which the requirements
    graph carries from entry, or ``worktree_path`` for testing-graph states
    that carry only the worktree). A state that names none alerts and raises
    ``ValueError`` rather than writing nothing.
    """
    from assemblyzero.speedrun.convergence import record_node_enter

    repo_root = (
        (
            state.get("repo_root")
            or state.get("target_repo")
            or state.get("worktree_path")
            or ""
        )
        if hasattr(state, "get")
        else ""
    )
    if not repo_root:
        exc = ValueError(
            f"cannot record node.enter for {node_id} (stage {stage}): "
            f"state names none of 'repo_root', 'target_repo', or 'worktree_path'"
        )
        alert.alert_operator(
            what=f"record node.enter for {node_id} (stage {stage})",
            where="assemblyzero/workflows/narration.py _record_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence=(
                f"node {node_id} does not run: its entry cannot be written "
                f"to a convergence record without a repository root"
            ),
        )
        raise exc
    record_node_enter(
        repo_root,
        stage,
        node_id,
        int((atlas.get(node_id) or {}).get("ordinal", 0) or 0),
        total,
    )


def _set_call_context(node_id: str, stage: str, state) -> None:
    """Tell the call recorder which node the next model calls belong to (#2731).

    The audit directory comes from the state key all three workflows already
    carry, so the recording lands beside the lineage the run writes rather than
    in a new store. A node with no audit directory in state records nothing,
    which is the honest outcome: there is no run-scoped place to put it.

    A context that cannot be set alerts the operator and raises (#3585). It
    used to be swallowed, so every model call the node made was recorded
    against whichever node ran before it.
    """
    try:
        from assemblyzero.core.call_recording import set_context

        audit_dir = state.get("audit_dir", "") if hasattr(state, "get") else ""
        set_context(stage, node_id, str(audit_dir or ""))
    except Exception as exc:
        alert.alert_operator(
            what=f"set the call-recording context for graph node {node_id}",
            where="assemblyzero/workflows/narration.py _set_call_context",
            cause=f"{type(exc).__name__}: {exc} (stage {stage})",
            consequence=(
                f"node {node_id} does not run: its model calls would be "
                f"recorded against the node before it"
            ),
        )
        raise
