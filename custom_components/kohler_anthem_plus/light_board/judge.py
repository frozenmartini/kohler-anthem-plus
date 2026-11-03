"""The judge: what one automation run's trace says about a Button press.

Pure: no Home Assistant import, no board, no entity. ``shortcut`` reads a run's trace
with Core's trace helpers and hands the extended dict (``as_extended_dict()``) here.
The dict has ``state`` (``running`` / ``stopped``), ``script_execution``, ``error``,
``last_step``, ``trace`` (``{path: [element dicts]}``, each element with ``result`` and
``error``) and ``context`` (a ``Context`` for a live trace, a plain ``dict`` for one
restored from storage, whose timestamps are strings too).

Four words:

- ``RUNNING`` — the run has not stopped: wait for it.
- ``DONE`` — it ran to its end, or stopped where its own author said it may stop.
- ``IGNORED`` — it never took the press (its own conditions said no, a ``single`` run
  already going, the run limit, recursion), or a newer run superseded it.
- ``NOT_DONE`` — it went wrong: the tile stays lit.

**A step's ``error`` alone never decides**: ``continue_on_error`` marks the step and the
run still ends ``finished``. The verdict comes from ``script_execution`` and, for an
``aborted`` run, from the last step's result.

Nothing here changes the dict it is given: a stopped trace's dict is the store's own
cached object.
"""

from __future__ import annotations

from typing import Any

RUNNING = "RUNNING"
DONE = "DONE"
NOT_DONE = "NOT_DONE"
IGNORED = "IGNORED"

# Runs that never took the press, or that a newer run superseded (``restart``).
_IGNORED_EXECUTIONS = frozenset(
    {
        "failed_conditions",
        "failed_single",
        "failed_max_runs",
        "disallowed_recursion_detected",
        "cancelled",
    }
)


def context_field(ext: Any, name: str) -> str | None:
    """One string field of the trace's ``context`` (``id``, ``parent_id``): from a live
    ``Context``, a restored ``dict``, or ``None`` when there is neither. Never raises."""
    try:
        if not isinstance(ext, dict):
            return None
        context = ext.get("context")
        if isinstance(context, dict):
            value = context.get(name)
        else:
            value = getattr(context, name, None)
        return value if isinstance(value, str) else None
    except Exception:  # noqa: BLE001 - a trace that cannot be read has no context
        return None


def parent_of(ext: Any) -> str | None:
    """The trace's ``context.parent_id``, or ``None``. Never raises."""
    return context_field(ext, "parent_id")


def _last_step(ext: dict[str, Any], steps: dict[str, Any]) -> str | None:
    """The path of the last step: ``last_step``, else the trace's last key."""
    last = ext.get("last_step")
    if isinstance(last, str) and last:
        return last
    if steps:
        key = list(steps)[-1]
        return key if isinstance(key, str) else None
    return None


def _result_at(steps: dict[str, Any], path: str | None) -> dict[str, Any]:
    """The ``result`` of the last element at ``path``, or ``{}``."""
    if not path:
        return {}
    elements = steps.get(path)
    if not isinstance(elements, (list, tuple)) or not elements:
        return {}
    element = elements[-1]
    if not isinstance(element, dict):
        return {}
    result = element.get("result")
    return result if isinstance(result, dict) else {}


def _aborted(ext: dict[str, Any]) -> str:
    """An ``aborted`` run: which of the three named causes, if any."""
    steps = ext.get("trace")
    if not isinstance(steps, dict):
        steps = {}
    last = _last_step(ext, steps)
    result = _result_at(steps, last)
    if "stop" in result and result.get("error") is True:
        return NOT_DONE  # a ``stop`` with ``error: true``, at any depth
    if result.get("timeout") is True:
        return DONE  # a wait with ``continue_on_timeout: false``
    # A ``condition`` step that is false aborts the run only at the top level (a nested
    # sequence catches it and carries on): the ``action/N`` element. Core turns a condition
    # that raises (a template error) into false and clears the step's error, so a broken
    # condition reads as false here too: DONE.
    parts = last.split("/") if last else []
    if len(parts) >= 2 and parts[0] == "action":
        top = _result_at(steps, f"{parts[0]}/{parts[1]}")
        if top.get("result") is False:
            return DONE
    return NOT_DONE  # any other abort: a template or a config the run could not use


def _verdict(ext: Any) -> str:
    if not isinstance(ext, dict) or not isinstance(ext.get("state"), str):
        return NOT_DONE  # nothing that can be read
    if ext["state"] != "stopped":
        return RUNNING
    execution = ext.get("script_execution")
    if execution in _IGNORED_EXECUTIONS:
        return IGNORED
    if execution == "finished":
        return DONE  # also ``continue_on_error``, ``stop`` without error, ``script.turn_on``
    if execution == "error":
        return NOT_DONE
    if execution == "aborted":
        return _aborted(ext)
    if execution is None and ext.get("error"):
        return NOT_DONE  # it failed before it started (a ``variables:`` render error)
    # A stopped run with no word this judge knows: nothing says it is done.
    return NOT_DONE


def classify(ext: dict) -> str:  # JUDGE:classify
    """``RUNNING``, ``DONE``, ``NOT_DONE`` or ``IGNORED`` for one run's extended trace
    dict. Never raises: what cannot be read is ``NOT_DONE``."""
    try:
        return _verdict(ext)
    except Exception:  # noqa: BLE001 - a malformed trace keeps the tile lit
        return NOT_DONE
